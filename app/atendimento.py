"""Atendimento em background: decide se o agente responde a uma mensagem gravada e envia.

O webhook responde 200 na hora e agenda processar() depois de gravar a
mensagem do lead. Aqui ficam a espera para juntar mensagens seguidas, o
horário de atendimento, a passagem para a corretora e o envio.

Tudo que é externo (banco, IA, envio e relógio) pode ser trocado nos testes:
o banco por repositorio.executar, a IA e o envio pelos parâmetros llm e
enviar, e o relógio pelo parâmetro agora.
"""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta

from app import repositorio, ycloud
from app.agent import TIPOS_ANEXO, descrever, respond
from app.elegibilidade import mascarar
from app.eventos import Mensagem
from app.guardrails import SAO_PAULO, SERVICE_END, within_service_hours
from app.llm import ClienteLLM, LimiteDoProvedor, ler_limite_historico
from app.repositorio import Registro

# O lead costuma mandar várias mensagens seguidas ("Oi" / "vi o anúncio" /
# "quanto custa?"). Esperar um pouco deixa o agente responder tudo de uma vez,
# e não uma resposta para cada mensagem.
ESPERA_SEGUNDOS = 6

BOAS_VINDAS = (
    "Oie! Aqui é o Cauê, assistente virtual da Corretora Branca 😊 Recebi sua mensagem! "
    "Nosso atendimento é das 6h às 21h. Amanhã cedinho a gente continua, tá bom?"
)

Enviar = Callable[[str, str], Awaitable[str]]


async def processar(
    mensagem: Mensagem,
    *,
    espera: float | None = None,
    llm: ClienteLLM | None = None,
    enviar: Enviar | None = None,
    agora: Callable[[], datetime] | None = None,
) -> None:
    telefone = mensagem.telefone
    numero = mascarar(telefone)
    try:
        await asyncio.sleep(ESPERA_SEGUNDOS if espera is None else espera)

        if not await _ainda_e_a_vez(mensagem, numero):
            return

        momento = (agora or _agora)()
        if not within_service_hours(momento):
            await _boas_vindas(telefone, momento, enviar, numero)
            return

        limite = ler_limite_historico()
        # Lê além do histórico para caber também as mensagens novas do lead.
        registros = await _banco(repositorio.ultimas_mensagens, telefone, limite * 2)
        historico, novas = separar_novas(registros, mensagem.wamid, limite)
        if not novas:
            return

        # respond é síncrono (SDK da OpenAI); to_thread não trava o loop
        # enquanto a IA pensa.
        try:
            turno = await asyncio.to_thread(
                respond,
                [descrever(r.tipo, r.texto) for r in novas],
                historico,
                llm,
                any(r.tipo in TIPOS_ANEXO for r in novas),
                limite,
            )
        except LimiteDoProvedor as erro:
            # Limite do plano do provedor: o lead fica sem resposta (nada de
            # texto inventado) e a conversa continua com o agente, para a
            # próxima mensagem tentar de novo.
            print(
                f"Atendimento: IA recusou por limite do provedor motivo={erro.motivo} "
                f"status={erro.status} mensagens_enviadas={erro.mensagens} "
                f"historico={len(historico)} novas={len(novas)} {numero}"
            )
            return

        if turno.handoff is not None:
            # Passa antes de mandar a ponte: se o envio falhar, o agente já
            # está em silêncio e a corretora assume mesmo assim. Motivo sem
            # ponte (ADR 0005, ainda não escritas) passa sem mandar nada.
            passou = await _banco(repositorio.passar_para_corretora, telefone, turno.handoff.value, None)
            if not passou:
                print(f"Passagem para a corretora: ela já tinha assumido, nada enviado {numero}")
                return
            regra = f" regra={turno.rule}" if turno.rule else ""
            print(f"Passagem para a corretora: {turno.handoff.value}{regra} {numero}")
            if turno.baloes:
                await _enviar_baloes(telefone, turno.baloes, enviar)
                print(f"Mensagem-ponte enviada: {turno.handoff.value} {numero}")
            return

        if not turno.baloes:
            print(f"Atendimento: a IA devolveu resposta vazia {numero}")
            return

        # A IA leva alguns segundos: confere de novo antes de enviar. Se o
        # lead escreveu nesse meio-tempo, o processamento da mensagem nova
        # responde tudo; se a corretora assumiu, o agente não fala por cima.
        if not await _ainda_e_a_vez(mensagem, numero):
            return

        await _enviar_baloes(telefone, turno.baloes, enviar)
        print(f"Agente respondeu: {len(turno.baloes)} balão(ões) {numero}")
    except Exception as erro:
        # Background não tem a quem devolver o erro: fica no log, sem a
        # mensagem da exceção, que pode trazer texto da conversa.
        print(f"Falha no atendimento: {_resumo_do_erro(erro)} {numero}")


def separar_novas(
    registros: Sequence[Registro], wamid: str, limite: int | None = None
) -> tuple[list[Registro], list[Registro]]:
    """Separa as mensagens do lead ainda sem resposta do histórico.

    Caso comum: a mensagem que disparou o processamento (wamid) é a última
    gravada, e as novas são as do lead depois da última do agente ou da
    corretora.

    Corrida: o lead escreveu enquanto o processamento anterior enviava os
    balões, e eles foram gravados depois da mensagem dele. Aí as linhas
    depois do wamid são só do agente (quem chama já conferiu que ela é a
    última do lead e que a conversa está com o agente), e respondiam às
    mensagens anteriores. A nova é só ela; sem este caso, ela ficaria sem
    resposta.

    O histórico leva só as `limite` mensagens que sobram (padrão:
    LLM_MAX_HISTORY_MESSAGES).
    """
    limite = limite or ler_limite_historico()
    posicao = next((i for i in range(len(registros) - 1, -1, -1) if registros[i].wamid == wamid), None)
    if posicao is not None and posicao < len(registros) - 1:
        resto = list(registros[:posicao]) + list(registros[posicao + 1 :])
        return resto[-limite:], [registros[posicao]]

    corte = len(registros)
    while corte > 0 and registros[corte - 1].autor == "lead":
        corte -= 1
    return list(registros[:corte])[-limite:], list(registros[corte:])


def inicio_fora_do_horario(momento: datetime) -> datetime:
    """Início do período fora do horário em que `momento` está (as 21h de hoje ou de ontem).

    A boas-vindas vale uma vez por período, e não por data: quem escreve às
    22h e de novo às 5h está na mesma noite e não recebe duas.
    """
    local = momento.astimezone(SAO_PAULO)
    dia = local.date() if local.time() >= SERVICE_END else local.date() - timedelta(days=1)
    return datetime.combine(dia, SERVICE_END, tzinfo=SAO_PAULO)


async def _ainda_e_a_vez(mensagem: Mensagem, numero: str) -> bool:
    situacao = await _banco(repositorio.situacao, mensagem.telefone)
    if situacao.ultima_do_lead != mensagem.wamid:
        print(f"Atendimento: chegou mensagem mais nova, a mais nova responde {numero}")
        return False
    if situacao.estado != "agente":
        print(f"Atendimento: conversa com a corretora, agente em silêncio {numero}")
        return False
    return True


async def _boas_vindas(telefone: str, momento: datetime, enviar: Enviar | None, numero: str) -> None:
    desde = inicio_fora_do_horario(momento)
    if await _banco(repositorio.agente_enviou_desde, telefone, BOAS_VINDAS, desde):
        print(f"Fora do horário: boas-vindas já enviada nesta noite {numero}")
        return
    await _enviar_baloes(telefone, [BOAS_VINDAS], enviar)
    print(f"Fora do horário: boas-vindas enviada {numero}")


async def _enviar_baloes(telefone: str, baloes: Sequence[str], enviar: Enviar | None) -> None:
    enviar = enviar or ycloud.enviar_texto
    for balao in baloes:
        # Um balão de cada vez e na ordem: grava logo depois de enviar, para
        # o banco refletir o que o lead viu mesmo se um envio do meio falhar.
        wamid = await enviar(telefone, balao)
        await _banco(repositorio.registrar_envio, telefone, wamid, balao)


async def _banco(funcao, *args):
    # psycopg síncrono: to_thread, como no webhook.
    return await asyncio.to_thread(repositorio.executar, funcao, *args)


def _agora() -> datetime:
    return datetime.now(SAO_PAULO)


def _resumo_do_erro(erro: Exception) -> str:
    # httpx (YCloud) guarda o status em erro.response; o SDK da OpenAI, em
    # erro.status_code.
    status = getattr(erro, "status_code", None) or getattr(getattr(erro, "response", None), "status_code", None)
    return f"{type(erro).__name__}" + (f" status={status}" if status else "")
