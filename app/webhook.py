import asyncio
import hashlib
import hmac
import json
import os
import time
from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response

from app import atendimento, controle, janela, repositorio, ycloud
from app.controle import Comando
from app.elegibilidade import Configuracao, Decisao, decidir, ler_configuracao, mascarar, pode_responder
from app.eventos import TIPO_REACAO, Mensagem, ler_evento
from app.guardrails import SAO_PAULO, within_service_hours
from app.repositorio import Resultado

router = APIRouter()

TOLERANCIA_SEGUNDOS = 300  # 5 minutos


def assinatura_valida(cabecalho: str | None, corpo_cru: bytes, segredo: str) -> bool:
    if not cabecalho:
        return False
    try:
        partes = dict(item.split("=", 1) for item in cabecalho.split(","))
        t_texto = partes["t"]
        assinatura_recebida = partes["s"]
        t_numero = int(t_texto)
    except (ValueError, KeyError):
        return False

    if abs(time.time() - t_numero) > TOLERANCIA_SEGUNDOS:
        return False

    mensagem = t_texto.encode() + b"." + corpo_cru
    assinatura_esperada = hmac.new(segredo.encode(), mensagem, hashlib.sha256).hexdigest()
    return hmac.compare_digest(assinatura_esperada, assinatura_recebida)

def segredo_do_webhook() -> str:
    segredo = os.environ.get("YCLOUD_WEBHOOK_SECRET")
    if not segredo:
        raise RuntimeError("YCLOUD_WEBHOOK_SECRET não configurado")
    return segredo

@router.post("/webhook/ycloud")
async def receber_evento_ycloud(request: Request, background_tasks: BackgroundTasks):
    corpo_cru = await request.body()
    segredo = segredo_do_webhook()
    if not assinatura_valida(request.headers.get("YCloud-Signature"), corpo_cru, segredo):
        raise HTTPException(status_code=401, detail="assinatura inválida")

    resposta = await _tratar(corpo_cru, background_tasks)

    # Qualquer evento assinado serve de despertador para a retomada da
    # manhã (ADR 0007): no plano grátis não há relógio rodando sozinho. Por
    # último, porque as tarefas rodam em fila: a retomada leva uns 20 s por
    # conversa, e a resposta a este evento (ou a confirmação de um PARAR)
    # não pode esperar por ela.
    agora = _agora()
    if atendimento.falta_retomada_da_manha(agora):
        background_tasks.add_task(atendimento.retomar_de_manha, agora.date())
    return resposta


async def _tratar(corpo_cru: bytes, background_tasks: BackgroundTasks) -> Response:
    try:
        evento = json.loads(corpo_cru)
    except ValueError:
        raise HTTPException(status_code=400, detail="corpo não é JSON")

    mensagem = ler_evento(evento)
    if mensagem is None:
        # Tipo que não tratamos (status de entrega, histórico e sincronização
        # de contatos do app, etc.): 200 mesmo assim, senão a YCloud fica
        # reenviando um evento que nunca vamos usar.
        tipo = evento.get("type") if isinstance(evento, dict) else None
        print(f"Evento ignorado: {tipo}")
        return Response(status_code=200)

    # A configuração já foi validada na subida; ler de novo a cada evento
    # custa nada e deixa os testes trocarem o modo com monkeypatch.
    config = ler_configuracao()

    # Kill switch (ADR 0007), antes da trava de elegibilidade: vale em
    # qualquer modo e não grava lead, conversa nem mensagem.
    comando = controle.comando_autorizado(mensagem, config)
    if comando is not None:
        # Único evento que abre a janela aqui: a de mensagem de lead abre no
        # atendimento, que sabe se a conversa está com o agente. Confirmação
        # de entrega, eco e o resto do número principal não abrem.
        janela.abrir(janela.ATIVIDADE_SEGUNDOS)
        return await _comando(comando, mensagem, config, background_tasks)

    # Trava do número principal (ADR 0006), antes de qualquer gravação.
    decisao = decidir(mensagem, config)
    if decisao is Decisao.IGNORAR:
        return _nao_elegivel(evento["type"], mensagem)

    # O psycopg é usado no modo síncrono; to_thread tira a espera do banco do
    # loop do FastAPI, para um Neon lento não travar os outros eventos.
    # Erro no banco vira 500 de propósito: a YCloud reenvia, e o wamid único
    # garante que o reenvio não duplica nada.
    resultado = await asyncio.to_thread(
        repositorio.salvar, mensagem, exigir_conversa=decisao is Decisao.SO_COM_CONVERSA
    )
    if resultado is Resultado.SEM_CONVERSA:
        return _nao_elegivel(evento["type"], mensagem)

    # No log só o que identifica o evento: telefone e texto do lead não vão
    # para os logs do Render.
    situacao = "salva" if resultado is Resultado.SALVA else "repetida, ignorada"
    print(f"Mensagem {situacao}: {mensagem.autor} {mensagem.tipo} {mensagem.wamid}")

    # Só mensagem do lead gravada agora: um reenvio da YCloud (REPETIDA) já
    # teve o seu processamento, e o eco é a corretora falando. O modo decide
    # se esse número pode receber resposta (observacao grava sem responder).
    # O 200 sai antes: a IA leva segundos e a YCloud reenviaria o evento.
    if (
        resultado is Resultado.SALVA
        and mensagem.autor == "lead"
        and mensagem.tipo != TIPO_REACAO
        and pode_responder(mensagem.telefone, config)
    ):
        background_tasks.add_task(atendimento.processar, mensagem)
    return Response(status_code=200)


async def _comando(
    comando: Comando, mensagem: Mensagem, config: Configuracao, background_tasks: BackgroundTasks
) -> Response:
    numero = mascarar(mensagem.telefone)
    # Erro no banco vira 500, como na gravação: a YCloud reenvia, e o wamid
    # guardado no controle impede que o reenvio aplique duas vezes.
    agora = _agora()
    # No horário, LIGAR marca a retomada da manhã como feita: ele já retoma.
    hoje = agora.date() if within_service_hours(agora) else None
    estado = await asyncio.to_thread(repositorio.comandar, comando, mensagem.telefone, mensagem.wamid, hoje)
    if estado is None:
        print(f"Comando repetido, ignorado: {comando.value} {numero}")
        return Response(status_code=200)
    print(f"Comando aplicado: {comando.value} {numero}")
    # Só as conversas que o agente responderia: em teste e observacao, quem
    # não está liberado é da corretora desde sempre, e não "ficou sem resposta".
    pendentes = [p for p in estado.pendentes if pode_responder(p.telefone, config)]
    # LIGAR que não mudou nada: o agente já estava ligado, e só as conversas
    # paradas há mais de 5 min são falha; as outras o atendimento já responde.
    ja_ligado = comando is Comando.LIGAR and not estado.mudou
    if ja_ligado:
        pendentes = controle.parados(pendentes, agora)
    texto = controle.confirmacao(comando, estado.ligado, estado.desde, pendentes, agora, ja_ligado)
    # Depois do 200, como o atendimento: o envio leva segundos. A confirmação
    # vem antes da retomada, para ela saber que o agente vai responder.
    background_tasks.add_task(_confirmar, mensagem, texto, comando)
    if comando is Comando.LIGAR:
        retomar = [p for p in pendentes if controle.dentro_da_janela(p, agora)]
        if retomar:
            print(f"Retomada agendada: {len(retomar)} conversa(s)")
            background_tasks.add_task(atendimento.retomar, retomar)
    return Response(status_code=200)


async def _confirmar(mensagem: Mensagem, texto: str, comando: Comando) -> None:
    # Sai do número que recebeu o comando, para a resposta cair na mesma
    # conversa. Não é gravada: quem mandou não é lead.
    try:
        await ycloud.enviar_texto(mensagem.telefone, texto, remetente=mensagem.numero_empresa)
    except Exception as erro:
        print(f"Falha na confirmação do comando: {comando.value} {type(erro).__name__} {mascarar(mensagem.telefone)}")


def _agora() -> datetime:
    # Função, e não datetime.now direto: os testes trocam o relógio.
    return datetime.now(SAO_PAULO)


def _nao_elegivel(tipo_evento: str, mensagem: Mensagem) -> Response:
    # Conversa pessoal ou de cliente antigo: nada dela fica no serviço. O log
    # leva só o tipo do evento e o número mascarado, para dar para conferir a
    # trava no Render; sem texto, sem wamid e sem o número inteiro.
    print(f"Evento não elegível: {tipo_evento} {mascarar(mensagem.telefone)}")
    # 200, e não 4xx: com erro a YCloud reenviaria o evento várias vezes.
    return Response(status_code=200)
