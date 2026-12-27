"""Atendimento em background: decide se o agente responde a uma mensagem gravada e envia.

O webhook responde 200 na hora e agenda processar() depois de gravar a
mensagem do lead. Aqui ficam a espera para juntar mensagens seguidas, o
horário de atendimento, a passagem para a corretora e o envio.

Toda resposta é gravada inteira antes do primeiro balão (tabela respostas,
ADR 0009): se o processo morrer no meio, app/retomada.py manda o que falta.

Tudo que é externo (banco, IA, envio e relógio) pode ser trocado nos testes:
o banco por repositorio.executar, a IA, o envio e o alerta pelos parâmetros
llm, enviar e alertar, e o relógio pelo parâmetro agora.
"""

import asyncio
from dataclasses import replace
from functools import partial
from collections.abc import Awaitable, Callable, Sequence
from datetime import date, datetime, timedelta

from app import alerta, janela, metricas, repositorio, roteiro, ycloud
from app.agent import APRESENTACAO, TIPOS_ANEXO, Turno, descrever, precisa_de_abertura, respond
from app.elegibilidade import ler_configuracao, mascarar, pode_responder
from app.controle import Pendente, dentro_da_janela, parados
from app.eventos import Mensagem
from app.guardrails import SAO_PAULO, SERVICE_END, HandoffReason, within_service_hours
from app.llm import ClienteLLM, LimiteDoProvedor, ler_limite_historico
from app.prompts import BOAS_VINDAS
from app.repositorio import Registro, Resposta

# O lead costuma mandar várias mensagens seguidas ("Oi" / "vi o anúncio" /
# "quanto custa?"). Esperar um pouco deixa o agente responder tudo de uma vez,
# e não uma resposta para cada mensagem.
ESPERA_SEGUNDOS = 6
# Teto da leitura da conversa inteira: uma conversa de WhatsApp com um lead
# não chega perto disso, e o teto impede uma leitura sem fim.
MAX_MENSAGENS_DA_CONVERSA = 1000


# Retomada depois do LIGAR AGENTE: o lead esperou, então a resposta começa
# pedindo desculpa. Texto fixo, como a ponte.
DESCULPA = "Desculpa a demora pra te responder! 😊"
# Uma conversa de cada vez, com folga entre elas: dez retomadas juntas
# estourariam o limite de requisições por minuto do provedor da IA.
ESPACO_RETOMADA_SEGUNDOS = 10

# Resposta aberta sem progresso há mais que isto ficou órfã: um balão leva no
# máximo 15 s de envio e 10 s de conexão com o banco.
PARADA_SEGUNDOS = 60
# Reservas de uma mesma resposta. Envio que falha sempre não pode tentar para sempre.
MAX_RETOMADAS = 3
# O lead escreveu com a abertura ainda aberta: de quanto em quanto tempo olhar
# se ela terminou, e até quando (a parada vira órfã aos 60 s).
OLHAR_ABERTURA_SEGUNDOS = 2
MAX_ESPERA_DA_ABERTURA_SEGUNDOS = 120

# Mensagens que este processo está atendendo agora: a IA pode levar minutos, e
# a retomada não deve tomar por morto quem só está demorando.
em_andamento: set[str] = set()

# Status do lead na passagem (decidido aqui, nunca pela IA): nome sujo não
# consegue crédito agora, então fica em nutrição até limpar o nome; o resto
# está pronto para a corretora.
ESCALADO = "escalado"
NUTRICAO = "nutricao"
MOTIVOS_DE_NUTRICAO = {HandoffReason.NAME_RESTRICTION.value: "restricao_nome"}

Enviar = Callable[[str, str], Awaitable[str]]
Alertar = Callable[[str, str, dict | None], Awaitable[None]]


async def processar(
    mensagem: Mensagem,
    *,
    espera: float | None = None,
    llm: ClienteLLM | None = None,
    enviar: Enviar | None = None,
    agora: Callable[[], datetime] | None = None,
    alertar: Alertar | None = None,
    retomada: bool = False,
    desculpa: bool | None = None,
) -> None:
    """Responde às mensagens do lead ainda sem resposta.

    retomada: veio do LIGAR AGENTE (ou da retomada da manhã), e não de uma
    mensagem nova; aí uma conversa que já teve resposta não responde de novo.
    desculpa: põe a DESCULPA antes da resposta; padrão, igual a retomada.
    """
    desculpa = retomada if desculpa is None else desculpa
    telefone = mensagem.telefone
    numero = mascarar(telefone)
    # Só existe depois que o turno chega à IA (ou à passagem de entrada):
    # desistência antes disso não é turno e não vai para as métricas.
    consumo: metricas.Consumo | None = None
    resultado = metricas.ERRO
    em_andamento.add(mensagem.wamid)
    try:
        await asyncio.sleep(ESPERA_SEGUNDOS if espera is None else espera)

        if not await _ainda_e_a_vez(mensagem, numero, retomada):
            return
        # A conversa é do agente: se este processo falhar daqui em diante, a
        # retomada precisa da janela para achar a mensagem (ADR 0009).
        janela.abrir(janela.ATIVIDADE_SEGUNDOS)

        momento = (agora or _agora)()
        if not within_service_hours(momento):
            await _boas_vindas(mensagem, momento, enviar, numero)
            return

        # Abertura que ainda não terminou: o resto dela vai antes desta
        # resposta. A espera pode ser longa, então confere a vez de novo.
        if await _terminar_abertura(mensagem, enviar, numero) and not await _ainda_e_a_vez(mensagem, numero, retomada):
            return

        limite = ler_limite_historico()
        # A conversa inteira (até o teto), e não só o que vai para a IA: se a
        # explicação já saiu e onde começa a contagem de valor dependem do
        # começo da conversa, que numa conversa longa fica fora do corte.
        registros = await _banco(repositorio.ultimas_mensagens, telefone, MAX_MENSAGENS_DA_CONVERSA)
        historico, novas = separar_novas(registros, mensagem.wamid, limite)
        if not novas:
            return
        historico_completo, _ = separar_novas(registros, mensagem.wamid, MAX_MENSAGENS_DA_CONVERSA)

        # O nome do perfil só serve à abertura: fora dela, nem vai ao banco.
        abertura = precisa_de_abertura(historico_completo)
        perfil = await _perfil(telefone, numero) if abertura else None

        # respond é síncrono (SDK da OpenAI); to_thread não trava o loop
        # enquanto a IA pensa, e leva junto o contexto com o consumo.
        consumo = metricas.Consumo()
        try:
            with metricas.medir(consumo):
                turno = await asyncio.to_thread(
                    partial(respond, perfil=perfil, momento=momento, historico_completo=historico_completo),
                    [descrever(r.tipo, r.texto) for r in novas],
                    historico,
                    llm,
                    any(r.tipo in TIPOS_ANEXO for r in novas),
                    limite,
                )
        except LimiteDoProvedor as erro:
            resultado = metricas.LIMITE_DO_PROVEDOR
            # Limite do plano do provedor: o lead fica sem resposta (nada de
            # texto inventado) e a conversa continua com o agente, para a
            # próxima mensagem tentar de novo.
            print(
                f"Atendimento: IA recusou por limite do provedor motivo={erro.motivo} "
                f"status={erro.status} mensagens_enviadas={erro.mensagens} "
                f"historico={len(historico)} novas={len(novas)} {numero}"
            )
            return

        # Antes de qualquer desistência: o que o lead contou vale mesmo se a
        # resposta não sair (mensagem mais nova, corretora assumiu).
        await _salvar_lead(telefone, numero, turno.lead)

        if turno.handoff is not None:
            # Desligado durante a IA: nem passa. A conversa fica com o agente
            # e a última mensagem é do lead, então entra na conta do LIGAR
            # AGENTE e a corretora sabe que precisa responder.
            if not await _ligado(telefone, numero):
                resultado = metricas.DESCARTADO
                return
            if desculpa:
                turno = replace(turno, baloes=com_desculpa(turno.baloes))
            # Passa antes de mandar a ponte: se o envio falhar, o agente já
            # está em silêncio e a corretora assume mesmo assim.
            resposta = await _abrir(mensagem, repositorio.PASSAGEM, turno.baloes, turno.handoff.value, turno.detalhe)
            if resposta is None:
                resultado = metricas.DESCARTADO
                print(f"Passagem para a corretora: ela já tinha assumido, nada enviado {numero}")
                return
            # Daqui em diante a passagem aconteceu, saia a ponte ou não.
            resultado = metricas.PASSOU
            regra = f" regra={turno.rule}" if turno.rule else ""
            print(f"Passagem para a corretora: {turno.handoff.value}{regra} {numero}")
            await salvar_status(telefone, numero, turno.handoff.value)
            await concluir_passagem(resposta, enviar, alertar, numero)
            return

        if not turno.baloes:
            print(f"Atendimento: a IA devolveu resposta vazia {numero}")
            return

        # A IA leva alguns segundos: confere de novo antes de enviar. Se o
        # lead escreveu nesse meio-tempo, o processamento da mensagem nova
        # responde tudo; se a corretora assumiu, o agente não fala por cima.
        if not await _ainda_e_a_vez(mensagem, numero, retomada):
            resultado = metricas.DESCARTADO
            return

        baloes = com_desculpa(turno.baloes) if desculpa else turno.baloes
        resposta = await _abrir(mensagem, repositorio.ABERTURA if abertura else repositorio.RESPOSTA, baloes)
        if resposta is None:
            resultado = metricas.DESCARTADO
            print(f"Atendimento: outro processo já respondeu a esta mensagem, nada enviado {numero}")
            return
        if await enviar_resposta(resposta, enviar, numero):
            resultado = metricas.RESPONDEU
            print(f"Agente respondeu: {len(baloes)} balão(ões){' (retomada)' if retomada else ''} {numero}")
            await fechar(resposta, repositorio.CONCLUIDA)
        else:
            resultado = metricas.DESCARTADO
            await fechar(resposta, repositorio.CANCELADA)
    except asyncio.CancelledError:
        # O processo está sendo encerrado: não é um turno que falhou, e sem
        # registro a retomada sabe que esta mensagem ficou para trás.
        consumo = None
        raise
    except Exception as erro:
        # Background não tem a quem devolver o erro: fica no log, sem a
        # mensagem da exceção, que pode trazer texto da conversa. A janela
        # abre porque a falha pode ter sido na própria checagem acima.
        janela.abrir(janela.ATIVIDADE_SEGUNDOS)
        print(f"Falha no atendimento: {_resumo_do_erro(erro)} {numero}")
    finally:
        em_andamento.discard(mensagem.wamid)
        if consumo is not None:
            await _registrar_turno(telefone, numero, consumo, resultado, mensagem.wamid)


async def retomar(pendentes: Sequence[Pendente], *, espaco: float | None = None, **parametros) -> None:
    """Depois do LIGAR AGENTE, responde quem ficou sem resposta, um de cada vez.

    Cada conversa passa pelo mesmo caminho de uma mensagem nova (processar),
    com a última mensagem do lead: se ele escreveu de novo, se a corretora
    respondeu pelo app ou se o agente foi desligado no meio, aquela conversa
    para sozinha. Fora do horário, vale a boas-vindas, como sempre.

    A DESCULPA vai só para quem não recebeu nada: quem recebeu a boas-vindas
    de noite ouviu que a conversa continuava de manhã, e é o que acontece.
    """
    for posicao, pendente in enumerate(pendentes):
        if posicao:
            await asyncio.sleep(ESPACO_RETOMADA_SEGUNDOS if espaco is None else espaco)
        mensagem = Mensagem(
            wamid=pendente.ultima_wamid,
            telefone=pendente.telefone,
            autor="lead",
            tipo="text",
            texto=None,
            nome=None,
            origem_anuncio=None,
            recebida_em=pendente.ultima_em,
        )
        await processar(mensagem, retomada=True, desculpa=not pendente.boas_vindas, **parametros)


# Dia em que a retomada da manhã já está resolvida (feita por este processo,
# por outro evento ou por um LIGAR). Só evita ir ao banco a cada evento: quem
# garante uma vez por dia é o UPDATE de repositorio.marcar_retomada_da_manha.
_manha_resolvida: date | None = None


def falta_retomada_da_manha(momento: datetime) -> bool:
    """No horário de atendimento, e a retomada de hoje ainda não foi resolvida neste processo."""
    return within_service_hours(momento) and _manha_resolvida != momento.astimezone(SAO_PAULO).date()


async def retomar_de_manha(hoje: date, *, agora: Callable[[], datetime] | None = None, **parametros) -> None:
    """Responde quem escreveu à noite, uma vez por dia, no primeiro evento depois das 6h.

    Só com o agente ligado: desligado, o dia não é marcado e quem retoma é o
    LIGAR AGENTE. Fica de fora quem o modo não deixa responder, quem passou
    das 23 h e quem escreveu há menos de 5 min no horário (o processamento
    da própria mensagem responde). A desculpa segue a regra do retomar.
    """
    global _manha_resolvida
    try:
        resultado, pendentes = await _banco(repositorio.marcar_retomada_da_manha, hoje)
        if resultado is repositorio.Manha.DESLIGADO:
            print("Retomada da manhã: agente desligado, fica para o LIGAR AGENTE")
            return
        _manha_resolvida = hoje
        if resultado is repositorio.Manha.JA_FEITA:
            return
        momento = (agora or _agora)()
        config = ler_configuracao()
        retomar_agora = [
            p
            for p in pendentes
            if pode_responder(p.telefone, config)
            and dentro_da_janela(p, momento)
            and not _respondida_pelo_proprio_processamento(p, momento)
        ]
        print(f"Retomada da manhã: {len(retomar_agora)} conversa(s)")
    except Exception as erro:
        print(f"Falha na retomada da manhã: {_resumo_do_erro(erro)}")
        return
    await retomar(retomar_agora, agora=agora, **parametros)


def _respondida_pelo_proprio_processamento(pendente: Pendente, momento: datetime) -> bool:
    # Escreveu há menos de 5 min e o processamento dela (depois da espera)
    # caiu no horário: ela responde. Às 5h58 o processamento só mandou a
    # boas-vindas, então essa conversa é retomada.
    processada_em = pendente.ultima_em + timedelta(seconds=ESPERA_SEGUNDOS)
    return not parados([pendente], momento) and within_service_hours(processada_em)


def com_desculpa(baloes: Sequence[str]) -> list[str]:
    """Põe a desculpa pela demora no começo; no primeiro contato, depois da apresentação.

    Na abertura do roteiro, entra antes da pergunta que a fecha ("Podemos
    conversar por aqui?"), depois de o agente dizer quem é.
    """
    baloes = list(baloes)
    fechamentos = roteiro.ultimo_balao_da_abertura()
    if baloes[:1] == [APRESENTACAO]:
        posicao = 1
    else:
        posicao = next((i for i, b in enumerate(baloes) if b in fechamentos), 0)
    return [*baloes[:posicao], DESCULPA, *baloes[posicao:]]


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
    mensagens anteriores. As novas são as do lead depois da que esses balões
    respondem (Registro.origem); sem a origem, só ela. Sem este caso, ela
    ficaria sem resposta. O mesmo vale para o resto de uma abertura cortada,
    que sai depois de o lead ter escrito de novo.

    Boas-vindas de fora do horário não é resposta: o lead que escreveu à
    noite tem as mensagens de antes e de depois dela respondidas de manhã.
    Ela vai para o histórico, antes das novas, para a IA saber que o agente
    já se apresentou (e o primeiro contato não repetir a apresentação).

    O histórico leva só as `limite` mensagens que sobram (padrão:
    LLM_MAX_HISTORY_MESSAGES).
    """
    limite = limite or ler_limite_historico()
    posicao = next((i for i in range(len(registros) - 1, -1, -1) if registros[i].wamid == wamid), len(registros) - 1)
    inicio = _primeira_sem_resposta(registros, posicao)
    novas = [r for r in registros[inicio : posicao + 1] if r.autor == "lead"]
    historico = [r for i, r in enumerate(registros) if not (inicio <= i <= posicao and r.autor == "lead")]
    return historico[-limite:], novas


def _primeira_sem_resposta(registros: Sequence[Registro], posicao: int) -> int:
    """Onde começam as mensagens do lead ainda sem resposta, até a de `posicao`.

    Um balão com origem responde até ela, mesmo gravado depois de outra
    mensagem; sem origem (corretora, ou de antes da tabela respostas), até
    onde ele está.
    """
    falas = [(i, r) for i, r in enumerate(registros) if r.autor != "lead" and not e_boas_vindas(r)]
    if any(i > posicao and r.origem is None for i, r in falas):
        return posicao
    onde = {r.wamid: i for i, r in enumerate(registros)}
    respondidas = [onde.get(r.origem, -1) if r.origem else i for i, r in falas]
    return max((i for i in respondidas if i < posicao), default=-1) + 1


def e_boas_vindas(registro: Registro) -> bool:
    return registro.autor == "agente" and registro.texto == BOAS_VINDAS


def inicio_fora_do_horario(momento: datetime) -> datetime:
    """Início do período fora do horário em que `momento` está (as 21h de hoje ou de ontem).

    A boas-vindas vale uma vez por período, e não por data: quem escreve às
    22h e de novo às 5h está na mesma noite e não recebe duas.
    """
    local = momento.astimezone(SAO_PAULO)
    dia = local.date() if local.time() >= SERVICE_END else local.date() - timedelta(days=1)
    return datetime.combine(dia, SERVICE_END, tzinfo=SAO_PAULO)


async def _registrar_turno(telefone: str, numero: str, consumo: metricas.Consumo, resultado: str, wamid: str) -> None:
    """Uma linha por turno no log e na tabela turnos; falha aqui nunca chega ao lead.

    O log sai antes do banco, para o turno ficar registrado mesmo com o
    banco fora. Nele, o número mascarado; no banco, o completo, como nas
    outras tabelas.
    """
    try:
        custo = consumo.custo(metricas.ler_precos())
        print(
            f"Turno: resultado={resultado} modelo={consumo.modelo or '-'} chamadas_ia={consumo.chamadas} "
            f"tokens_entrada={consumo.tokens_entrada} tokens_saida={consumo.tokens_saida} "
            f"latencia_ms={consumo.latencia_ms} ferramentas={','.join(consumo.ferramentas) or '-'} "
            f"custo={'-' if custo is None else f'{custo:.6f}'} {numero}"
        )
        await _banco(repositorio.registrar_turno, telefone, consumo, resultado, custo, wamid)
    except Exception as erro:
        print(f"Falha ao registrar o turno: {_resumo_do_erro(erro)} {numero}")


async def _salvar_lead(
    telefone: str,
    numero: str,
    campos: dict | None = None,
    status: str | None = None,
    motivo_nutricao: str | None = None,
) -> None:
    """Grava a ficha do lead sem nunca impedir a resposta: falha vai só para o log.

    No log, só os nomes dos campos: renda e região são dados do lead.
    """
    if not campos and status is None:
        return
    try:
        gravados = await _banco(repositorio.atualizar_lead, telefone, campos, status, motivo_nutricao)
    except Exception as erro:
        print(f"Falha ao gravar a ficha do lead: {_resumo_do_erro(erro)} {numero}")
        return
    print(f"Ficha do lead: campos={','.join(gravados)} {numero}")


async def salvar_status(telefone: str, numero: str, motivo: str) -> None:
    """Status do lead na passagem, pelo motivo dela."""
    motivo_nutricao = MOTIVOS_DE_NUTRICAO.get(motivo)
    await _salvar_lead(
        telefone, numero, status=NUTRICAO if motivo_nutricao else ESCALADO, motivo_nutricao=motivo_nutricao
    )


async def _perfil(telefone: str, numero: str) -> str | None:
    """Nome do perfil do WhatsApp; falha ao ler não impede a abertura, que vai sem nome."""
    try:
        return await _banco(repositorio.nome_do_lead, telefone)
    except Exception as erro:
        print(f"Abertura: nome do lead não lido ({_resumo_do_erro(erro)}), vai sem nome {numero}")
        return None


async def _ainda_e_a_vez(mensagem: Mensagem, numero: str, retomada: bool = False) -> bool:
    situacao = await _banco(repositorio.situacao, mensagem.telefone)
    if not situacao.agente_ligado:
        _log_desligado(numero)
        return False
    if situacao.ultima_do_lead != mensagem.wamid:
        print(f"Atendimento: chegou mensagem mais nova, a mais nova responde {numero}")
        return False
    if situacao.estado != "agente":
        print(f"Atendimento: conversa com a corretora, agente em silêncio {numero}")
        return False
    # Só na retomada: numa mensagem nova, resposta gravada depois dela é a
    # corrida de separar_novas, e a mensagem ainda precisa de resposta.
    if retomada and situacao.respondida:
        print(f"Atendimento: retomada de conversa que já teve resposta, nada enviado {numero}")
        return False
    return True


async def _ligado(telefone: str, numero: str) -> bool:
    """Só o kill switch, sem as outras checagens de _ainda_e_a_vez.

    Antes da passagem: mensagem nova do lead não a impede. Entre os balões
    quem confere é renovar_resposta, também só o kill switch: a conversa já
    pode estar com a corretora (a passagem vem antes da ponte), e isso não
    para o que já começou a sair.
    """
    if (await _banco(repositorio.situacao, telefone)).agente_ligado:
        return True
    _log_desligado(numero)
    return False


def _log_desligado(numero: str) -> None:
    print(f"Atendimento: agente desligado, nada enviado {numero}")


async def concluir_passagem(
    resposta: Resposta,
    enviar: Enviar | None,
    alertar: Alertar | None,
    numero: str,
    *,
    baloes: bool = True,
    fechar_como: str | None = repositorio.CONCLUIDA,
) -> None:
    """Ponte para o lead e depois alerta para a corretora, um sem depender do outro.

    Falha na ponte ainda deixa o alerta sair (a corretora precisa saber mais
    ainda); falha no alerta só vai para o log, sem texto nem número completo.
    Nos dois casos a resposta fica aberta e a retomada tenta só o que faltou.

    baloes=False: só o alerta. fechar_como: None deixa aberta (a ponte ainda
    espera o horário ou o LIGAR AGENTE).
    """
    ponte_resolvida = not baloes
    # Desligado no meio da ponte, o alerta sai mesmo assim: a conversa já
    # está com a corretora e não entra na conta do LIGAR AGENTE, então o
    # alerta é o único jeito de ela saber.
    if baloes:
        try:
            if await enviar_resposta(resposta, enviar, numero):
                print(f"Mensagem-ponte enviada: {resposta.motivo} {numero}")
            else:
                fechar_como = repositorio.CANCELADA
            ponte_resolvida = True
        except Exception as erro:
            print(f"Falha na mensagem-ponte: {_resumo_do_erro(erro)} {numero}")
    if not resposta.alerta_enviado:
        try:
            if await _banco(repositorio.renovar_resposta, resposta.id, resposta.retomadas) is None:
                print(f"Alerta: outro processo assumiu a passagem, nada enviado {numero}")
                return
            await (alertar or alerta.alertar_corretora)(resposta.telefone, resposta.motivo, resposta.detalhe)
            await _banco(repositorio.marcar_alerta, resposta.id)
        except Exception as erro:
            print(f"Falha no alerta: {_resumo_do_erro(erro)} {numero}")
            return
    if ponte_resolvida and fechar_como:
        await fechar(resposta, fechar_como)


async def _boas_vindas(mensagem: Mensagem, momento: datetime, enviar: Enviar | None, numero: str) -> None:
    desde = inicio_fora_do_horario(momento)
    if await _banco(repositorio.agente_enviou_desde, mensagem.telefone, BOAS_VINDAS, desde):
        print(f"Fora do horário: boas-vindas já enviada nesta noite {numero}")
        return
    resposta = await _abrir(mensagem, repositorio.BOAS_VINDAS_DA_NOITE, [BOAS_VINDAS])
    if resposta is None:
        print(f"Fora do horário: outro processo já manda a boas-vindas {numero}")
        return
    if await enviar_resposta(resposta, enviar, numero):
        print(f"Fora do horário: boas-vindas enviada {numero}")
        await fechar(resposta, repositorio.CONCLUIDA)
    else:
        await fechar(resposta, repositorio.CANCELADA)


async def _terminar_abertura(mensagem: Mensagem, enviar: Enviar | None, numero: str) -> bool:
    """O lead escreveu com a abertura dele ainda aberta: ela termina antes da resposta nova.

    Andando (este processo ou outro está mandando), espera. Parada, manda o
    que falta; sem nenhum balão enviado, cancela, e a mensagem nova recebe a
    abertura inteira. True se houve o que esperar ou mandar.
    """
    esperou = 0.0
    achou = False
    while esperou < MAX_ESPERA_DA_ABERTURA_SEGUNDOS:
        aberta = await _banco(repositorio.abertura_aberta, mensagem.telefone, mensagem.wamid)
        if aberta is None:
            return achou
        achou = True
        resposta, parada_ha = aberta
        if parada_ha > PARADA_SEGUNDOS:
            if not resposta.enviados or resposta.retomadas >= MAX_RETOMADAS:
                await fechar(resposta, repositorio.CANCELADA)
                return True
            reservada = await reservar(resposta)
            if reservada is not None:
                print(f"Abertura cortada: {len(resposta.baloes) - resposta.enviados} balão(ões) antes da resposta {numero}")
                enviou = await enviar_resposta(reservada, enviar, numero)
                await fechar(reservada, repositorio.CONCLUIDA if enviou else repositorio.CANCELADA)
                return True
        await asyncio.sleep(OLHAR_ABERTURA_SEGUNDOS)
        esperou += OLHAR_ABERTURA_SEGUNDOS
    return achou


async def _abrir(
    mensagem: Mensagem, tipo: str, baloes: Sequence[str], motivo: str | None = None, detalhe: dict | None = None
) -> Resposta | None:
    return await _banco(
        repositorio.abrir_resposta, mensagem.telefone, mensagem.wamid, tipo, list(baloes), motivo, detalhe
    )


async def reservar(resposta: Resposta) -> Resposta | None:
    """Assume uma resposta parada; None se outro processo foi mais rápido."""
    if not await _banco(repositorio.reservar_resposta, resposta.id, resposta.retomadas, PARADA_SEGUNDOS):
        return None
    return replace(resposta, retomadas=resposta.retomadas + 1)


async def fechar(resposta: Resposta, situacao: str) -> None:
    await _banco(repositorio.fechar_resposta, resposta.id, resposta.retomadas, situacao)


async def enviar_resposta(resposta: Resposta, enviar: Enviar | None, numero: str) -> bool:
    """Envia na ordem os balões que faltam; False se o agente foi desligado
    ou se outro processo assumiu a resposta antes de algum balão.

    Se o processo morrer entre enviar e gravar, a retomada repete esse balão:
    a YCloud não diz o que já saiu, e repetir é melhor do que faltar.
    """
    enviar = enviar or ycloud.enviar_texto
    for posicao in range(resposta.enviados, len(resposta.baloes)):
        # Antes de cada um: PARAR AGENTE vale já no balão seguinte.
        ligado = await _banco(repositorio.renovar_resposta, resposta.id, resposta.retomadas)
        if ligado is None:
            print(f"Atendimento: outro processo assumiu a resposta, nada mais enviado {numero}")
            return False
        if not ligado:
            _log_desligado(numero)
            return False
        # Um balão de cada vez e na ordem: grava logo depois de enviar, para
        # o banco refletir o que o lead viu mesmo se um envio do meio falhar.
        balao = resposta.baloes[posicao]
        wamid = await enviar(resposta.telefone, balao)
        await _banco(repositorio.registrar_envio, resposta.telefone, wamid, balao, resposta.id, posicao)
    return True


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
