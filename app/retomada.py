"""Retomada de resposta interrompida (ADR 0009).

Um deploy ou reinício no Render encerra o processo no meio do envio. Uma
tarefa da subida (app/main.py) olha o banco a cada 30 s, só com a janela
aberta (app/janela.py: depois da subida, de mensagem que o agente atende, de um
comando ou de um envio), e:

- termina a resposta aberta sem progresso há mais de 60 s, mandando só os
  balões que faltam e, na passagem, o alerta que não saiu;
- processa de novo, uma vez só, a última mensagem do lead que ficou sem
  resposta e sem registro de turno há mais de 2 min (o processo morreu antes
  do primeiro balão).

Só na subida não basta: o processo novo sobe antes de o antigo morrer. Quem
garante que um processo só pega cada retomada é o banco (reservar_resposta e
reservar_mensagem).
"""

import asyncio
from collections.abc import Callable
from datetime import datetime
from enum import Enum

from app import atendimento, janela, repositorio
from app.atendimento import Alertar, Enviar
from app.controle import JANELA_DA_RETOMADA
from app.elegibilidade import Configuracao, ler_configuracao, mascarar, pode_responder
from app.eventos import Mensagem
from app.guardrails import within_service_hours
from app.llm import ClienteLLM
from app.repositorio import Resposta, RespostaAberta, SemProcessamento

INTERVALO_SEGUNDOS = 30
SEM_PROCESSAMENTO_MINUTOS = 2


class Baloes(str, Enum):
    """O que fazer com os balões que faltam."""

    ENVIAR = "enviar"
    # Agente desligado, fora do horário ou número fora do modo: fica aberta.
    ESPERAR = "esperar"
    # Não fazem mais sentido: a resposta é fechada sem eles.
    CANCELAR = "cancelar"


async def vigiar(intervalo: float = INTERVALO_SEGUNDOS) -> None:
    """Roda até o servidor parar. Falha de uma volta nunca impede a próxima.

    Janela fechada, nenhuma consulta: é o que deixa o Neon suspender.
    """
    janela.abrir(janela.SUBIDA_SEGUNDOS)
    while True:
        # Espera antes: na subida, nada está parado há mais de 60 s por este processo.
        await asyncio.sleep(intervalo)
        if not janela.aberta():
            continue
        try:
            await varrer()
        except Exception as erro:
            print(f"Falha na retomada de respostas: {atendimento._resumo_do_erro(erro)}")


async def varrer(
    *,
    llm: ClienteLLM | None = None,
    enviar: Enviar | None = None,
    alertar: Alertar | None = None,
    agora: Callable[[], datetime] | None = None,
) -> None:
    relogio = agora or atendimento._agora
    config = ler_configuracao()
    for aberta in await atendimento._banco(repositorio.respostas_abertas):
        numero = mascarar(aberta.resposta.telefone)
        baloes = decidir(aberta, config, relogio())
        # Adiada (desligado, noite, fora do modo) não segura a janela: o que a
        # libera (LIGAR AGENTE, a próxima mensagem atendida) abre outra.
        if baloes is Baloes.ENVIAR or _falta_alerta(aberta.resposta):
            janela.abrir(janela.PENDENCIA_SEGUNDOS)
        if aberta.parada_ha <= atendimento.PARADA_SEGUNDOS:
            continue  # ainda andando
        try:
            await _terminar(aberta, baloes, enviar, alertar, numero)
        except Exception as erro:
            # A resposta continua aberta: a próxima volta tenta de novo, até MAX_RETOMADAS.
            print(f"Falha na retomada da resposta: {atendimento._resumo_do_erro(erro)} {numero}")

    horas = int(JANELA_DA_RETOMADA.total_seconds() // 3600)
    esquecidas = await atendimento._banco(repositorio.mensagens_sem_processamento, SEM_PROCESSAMENTO_MINUTOS, horas)
    for esquecida in esquecidas:
        if _reprocessa(esquecida, config, relogio()):
            await _reprocessar(esquecida, llm, enviar, alertar, relogio)


def decidir(parada: RespostaAberta, config: Configuracao, momento: datetime) -> Baloes:
    """As travas da retomada, só para os balões: o alerta da passagem não espera por elas."""
    resposta = parada.resposta
    noite = not within_service_hours(momento)
    if resposta.enviados >= len(resposta.baloes):
        return Baloes.ENVIAR  # nada falta: só fechar
    if momento - parada.ultima_do_lead_em >= JANELA_DA_RETOMADA:
        return Baloes.CANCELAR
    if resposta.tipo == repositorio.PASSAGEM:
        # A conversa está com a corretora por causa desta passagem. Só se ela
        # já escreveu ao lead a ponte sobra. Mensagem nova do lead não
        # cancela: o agente não vai responder a ela, e a ponte é o retorno.
        if parada.corretora_falou:
            return Baloes.CANCELAR
    elif parada.estado != "agente":
        return Baloes.CANCELAR
    elif parada.mensagem_mais_nova and (resposta.tipo != repositorio.ABERTURA or not resposta.enviados):
        # A mensagem nova recebe a própria resposta. Abertura cortada termina
        # mesmo assim, senão o agente seguiria sem ter se apresentado.
        return Baloes.CANCELAR
    if resposta.tipo == repositorio.BOAS_VINDAS_DA_NOITE:
        if not noite:
            return Baloes.CANCELAR  # de manhã vai a resposta de verdade
    elif noite:
        return Baloes.ESPERAR
    if not parada.agente_ligado or not pode_responder(resposta.telefone, config):
        return Baloes.ESPERAR
    return Baloes.ENVIAR


def _falta_alerta(resposta: Resposta) -> bool:
    return resposta.tipo == repositorio.PASSAGEM and not resposta.alerta_enviado


async def _terminar(
    parada: RespostaAberta, baloes: Baloes, enviar: Enviar | None, alertar: Alertar | None, numero: str
) -> None:
    resposta = parada.resposta
    falta_alerta = _falta_alerta(resposta)
    if baloes is Baloes.ESPERAR and not falta_alerta:
        return
    if resposta.retomadas >= atendimento.MAX_RETOMADAS:
        print(f"Retomada: {resposta.retomadas} tentativas sem terminar, desiste {resposta.tipo} {numero}")
        await atendimento.fechar(resposta, repositorio.CANCELADA)
        return
    if baloes is Baloes.CANCELAR and not falta_alerta:
        print(f"Retomada: resposta interrompida não vale mais, fechada {resposta.tipo} {numero}")
        await atendimento.fechar(resposta, repositorio.CANCELADA)
        return

    resposta = await atendimento.reservar(resposta)
    if resposta is None:
        return  # outro processo pegou, ou o dono voltou a andar
    faltam = len(resposta.baloes) - resposta.enviados if baloes is Baloes.ENVIAR else 0
    print(f"Retomada: {resposta.tipo} interrompida, faltam {faltam} balão(ões){' e o alerta' if falta_alerta else ''} {numero}")

    if resposta.tipo == repositorio.PASSAGEM:
        if falta_alerta:
            # O status vem logo antes da ponte: pode não ter sido gravado.
            await atendimento.salvar_status(resposta.telefone, numero, resposta.motivo)
        fechar_como = {
            Baloes.ENVIAR: repositorio.CONCLUIDA,
            Baloes.CANCELAR: repositorio.CANCELADA,
            Baloes.ESPERAR: None,
        }[baloes]
        await atendimento.concluir_passagem(
            resposta, enviar, alertar, numero, baloes=baloes is Baloes.ENVIAR, fechar_como=fechar_como
        )
        return
    enviou = await atendimento.enviar_resposta(resposta, enviar, numero)
    await atendimento.fechar(resposta, repositorio.CONCLUIDA if enviou else repositorio.CANCELADA)


def _reprocessa(esquecida: SemProcessamento, config: Configuracao, momento: datetime) -> bool:
    if esquecida.wamid in atendimento.em_andamento or not pode_responder(esquecida.telefone, config):
        return False
    # Mensagem da noite, já de dia: é da retomada da manhã.
    return within_service_hours(esquecida.gravada_em) or not within_service_hours(momento)


async def _reprocessar(
    esquecida: SemProcessamento,
    llm: ClienteLLM | None,
    enviar: Enviar | None,
    alertar: Alertar | None,
    relogio: Callable[[], datetime],
) -> None:
    if not await atendimento._banco(repositorio.reservar_mensagem, esquecida.wamid):
        return
    print(f"Retomada: mensagem sem processamento, atende de novo {mascarar(esquecida.telefone)}")
    mensagem = Mensagem(
        wamid=esquecida.wamid,
        telefone=esquecida.telefone,
        autor="lead",
        tipo="text",
        texto=None,
        nome=None,
        origem_anuncio=None,
        recebida_em=esquecida.recebida_em,
    )
    # retomada=True: conversa que ganhou resposta nesse meio-tempo não recebe outra.
    await atendimento.processar(
        mensagem, espera=0, llm=llm, enviar=enviar, alertar=alertar, agora=relogio, retomada=True, desculpa=False
    )
