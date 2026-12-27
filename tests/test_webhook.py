"""Automated version of scripts/simular_ycloud.py.

Checks the YCloud signature (HMAC-SHA256 over "<timestamp>.<raw body>")
without starting the server by hand, and the eligibility lock of the main
number (ADR 0006) with an in-memory stand-in for the database.
"""

import asyncio
import hashlib
import hmac
import json
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app import atendimento, repositorio, webhook
from app.guardrails import SAO_PAULO
from app.main import app
from app.repositorio import Resultado
from app.webhook import TOLERANCIA_SEGUNDOS, assinatura_valida

SEGREDO = "segredo-de-teste"
CORPO = b'{"teste": true}'


def assinar(corpo: bytes, segredo: str = SEGREDO, t: int | None = None) -> str:
    t_texto = str(int(time.time()) if t is None else t)
    s = hmac.new(segredo.encode(), t_texto.encode() + b"." + corpo, hashlib.sha256).hexdigest()
    return f"t={t_texto},s={s}"


# --- assinatura_valida -------------------------------------------------------


def test_assinatura_correta_e_aceita():
    assert assinatura_valida(assinar(CORPO), CORPO, SEGREDO) is True


def test_segredo_errado_e_recusado():
    assert assinatura_valida(assinar(CORPO, segredo="outro"), CORPO, SEGREDO) is False


def test_corpo_alterado_e_recusado():
    assert assinatura_valida(assinar(CORPO), b'{"teste": false}', SEGREDO) is False


def test_evento_antigo_e_recusado():
    antigo = int(time.time()) - TOLERANCIA_SEGUNDOS - 1
    assert assinatura_valida(assinar(CORPO, t=antigo), CORPO, SEGREDO) is False


@pytest.mark.parametrize("cabecalho", [None, "", "abc", "t=123", "s=abc", "t=agora,s=abc"])
def test_cabecalho_ausente_ou_malformado_e_recusado(cabecalho):
    assert assinatura_valida(cabecalho, CORPO, SEGREDO) is False


# --- rota POST /webhook/ycloud -------------------------------------------------


def postar(cliente, evento: dict):
    corpo = json.dumps(evento).encode()
    return cliente.post(
        "/webhook/ycloud",
        content=corpo,
        headers={"Content-Type": "application/json", "YCloud-Signature": assinar(corpo)},
    )


@pytest.fixture
def agendados(monkeypatch):
    """Mensagens que o webhook mandou processar em background.

    Troca atendimento.processar por um registro: o fluxo do atendimento tem
    os próprios testes (tests/test_atendimento.py), e aqui só importa o que a
    rota agenda.
    """
    lista = []

    async def registrar(mensagem):
        lista.append(mensagem)

    monkeypatch.setattr(atendimento, "processar", registrar)
    return lista


# Relógio da rota: sem ele, a retomada da manhã e os textos do kill switch
# mudariam conforme a hora em que os testes rodam.
AGORA = datetime(2026, 12, 17, 10, 0, tzinfo=SAO_PAULO)


@pytest.fixture
def manhas(monkeypatch):
    """Dias que o webhook mandou retomar (atendimento.retomar_de_manha trocado por um registro)."""
    lista = []

    async def registrar(hoje):
        lista.append(hoje)

    monkeypatch.setattr(atendimento, "_manha_resolvida", None)
    monkeypatch.setattr(atendimento, "retomar_de_manha", registrar)
    return lista


@pytest.fixture
def cliente(monkeypatch, agendados, manhas):
    monkeypatch.setattr(webhook, "_agora", lambda: AGORA)
    monkeypatch.setenv("YCLOUD_WEBHOOK_SECRET", SEGREDO)
    # Começa sempre do padrão, mesmo se o terminal de quem roda tiver as variáveis.
    monkeypatch.delenv("AGENTE_MODO", raising=False)
    monkeypatch.delenv("NUMEROS_LIBERADOS", raising=False)
    for variavel in ("ALERTA_NUMERO", "ALERTA_REMETENTE", "WHATSAPP_NUMERO_EMPRESA"):
        monkeypatch.delenv(variavel, raising=False)
    return TestClient(app)


def test_rota_aceita_evento_assinado(cliente):
    resposta = cliente.post(
        "/webhook/ycloud",
        content=CORPO,
        headers={"Content-Type": "application/json", "YCloud-Signature": assinar(CORPO)},
    )
    assert resposta.status_code == 200


def test_evento_comum_nao_abre_a_janela_da_retomada(cliente, banco, agendados, evento, monkeypatch):
    # Confirmação de entrega, eco e mensagem não elegível: o movimento do
    # número principal não pode manter o Neon acordado (ADR 0009). A mensagem
    # do lead abre no atendimento, que sabe se a conversa está com o agente.
    from app import janela

    monkeypatch.setattr(janela, "_aberta_ate", float("-inf"))
    monkeypatch.setenv("AGENTE_MODO", "producao")
    banco.conversas.add(LEAD)

    assert cliente.get("/health").status_code == 200
    postar(cliente, {"type": "whatsapp.message.updated"})
    postar(cliente, evento("eco_texto", LEAD))
    postar(cliente, evento("inbound_texto", OUTRO))
    postar(cliente, evento("inbound_texto", LEAD))

    assert [m.telefone for m in agendados] == [LEAD]
    assert not janela.aberta()


def test_rota_recusa_evento_sem_assinatura(cliente):
    resposta = cliente.post("/webhook/ycloud", content=CORPO)
    assert resposta.status_code == 401

def test_servidor_nao_sobe_sem_segredo(monkeypatch):
    monkeypatch.delenv("YCLOUD_WEBHOOK_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="YCLOUD_WEBHOOK_SECRET"):
        with TestClient(app):
            pass


AMBIENTE_COMPLETO = {
    "YCLOUD_WEBHOOK_SECRET": SEGREDO,
    "DATABASE_URL": "postgresql://nao-conecta-na-subida",
    "LLM_BASE_URL": "https://provedor.exemplo/v1",
    "LLM_API_KEY": "chave",
    "LLM_MODEL": "modelo",
    "YCLOUD_API_KEY": "chave",
    "WHATSAPP_NUMERO_EMPRESA": "+5511900001111",
}


def test_servidor_liga_e_desliga_a_retomada(monkeypatch):
    from app import retomada

    vida = []

    async def vigiar():
        vida.append("ligou")
        try:
            await asyncio.sleep(3600)
        finally:
            vida.append("desligou")

    monkeypatch.setattr(retomada, "vigiar", vigiar)
    for nome, valor in AMBIENTE_COMPLETO.items():
        monkeypatch.setenv(nome, valor)
    with TestClient(app) as cliente:
        cliente.get("/health")
        assert vida == ["ligou"]
    assert vida == ["ligou", "desligou"]


def test_servidor_sobe_com_todas_as_variaveis(monkeypatch):
    for nome, valor in AMBIENTE_COMPLETO.items():
        monkeypatch.setenv(nome, valor)
    with TestClient(app) as cliente:
        assert cliente.get("/health").status_code == 200


@pytest.mark.parametrize(
    "variavel, valor",
    [
        ("LLM_BASE_URL", ""),
        ("LLM_API_KEY", ""),
        ("LLM_MODEL", ""),
        ("LLM_MAX_HISTORY_MESSAGES", "zero"),
        ("YCLOUD_API_KEY", ""),
        ("WHATSAPP_NUMERO_EMPRESA", ""),
        ("WHATSAPP_NUMERO_EMPRESA", "11900001111"),
        ("ALERTA_NUMERO", "11988887777"),
        ("ALERTA_REMETENTE", "chip"),
    ],
)
def test_servidor_nao_sobe_sem_ia_ou_envio(monkeypatch, variavel, valor):
    for nome, v in AMBIENTE_COMPLETO.items():
        monkeypatch.setenv(nome, v)
    monkeypatch.setenv(variavel, valor)
    with pytest.raises(RuntimeError, match=variavel):
        with TestClient(app):
            pass


@pytest.mark.parametrize("valor", [None, ""])
def test_servidor_em_producao_nao_sobe_sem_alerta_numero(monkeypatch, valor):
    # O nome errado no Render calava os alertas sem erro nenhum.
    for nome, v in AMBIENTE_COMPLETO.items():
        monkeypatch.setenv(nome, v)
    monkeypatch.setenv("AGENTE_MODO", "producao")
    if valor is None:
        monkeypatch.delenv("ALERTA_NUMERO", raising=False)
    else:
        monkeypatch.setenv("ALERTA_NUMERO", valor)
    with pytest.raises(RuntimeError, match="ALERTA_NUMERO"):
        with TestClient(app):
            pass


def test_servidor_nao_sobe_sem_banco(monkeypatch):
    monkeypatch.setenv("YCLOUD_WEBHOOK_SECRET", SEGREDO)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        with TestClient(app):
            pass


def test_rota_recusa_corpo_que_nao_e_json(cliente):
    corpo = b"nao e json"
    resposta = cliente.post("/webhook/ycloud", content=corpo, headers={"YCloud-Signature": assinar(corpo)})
    assert resposta.status_code == 400


@pytest.mark.parametrize(
    "variavel, valor",
    [("AGENTE_MODO", "produção"), ("NUMEROS_LIBERADOS", "11999998888")],
)
def test_servidor_nao_sobe_com_elegibilidade_invalida(monkeypatch, variavel, valor):
    monkeypatch.setenv("YCLOUD_WEBHOOK_SECRET", SEGREDO)
    monkeypatch.setenv("DATABASE_URL", "postgresql://nao-conecta-na-subida")
    monkeypatch.setenv(variavel, valor)
    with pytest.raises(RuntimeError, match=variavel):
        with TestClient(app):
            pass


# --- trava de elegibilidade (número principal, ADR 0006) ---------------------

LEAD = "+5511999998888"
OUTRO = "+5521988887777"
TEXTO_PESSOAL = "Oi amor, chego às 19h"


class BancoFalso:
    """Faz o papel de repositorio.salvar em memória.

    Responde a exigir_conversa como o SQL; a regra do próprio SQL é testada
    contra o PostgreSQL em tests/test_repositorio.py.
    """

    def __init__(self, conversas=()):
        self.conversas = set(conversas)
        self.chamadas = []
        self.salvas = []

    def salvar(self, mensagem, exigir_conversa=False):
        self.chamadas.append((mensagem, exigir_conversa))
        if exigir_conversa and mensagem.telefone not in self.conversas:
            return Resultado.SEM_CONVERSA
        if any(m.wamid == mensagem.wamid for m in self.salvas):
            return Resultado.REPETIDA
        self.salvas.append(mensagem)
        self.conversas.add(mensagem.telefone)
        return Resultado.SALVA


@pytest.fixture
def banco(monkeypatch):
    falso = BancoFalso()
    monkeypatch.setattr(repositorio, "salvar", falso.salvar)
    return falso


def test_modo_teste_bloqueia_numero_fora_da_lista(cliente, banco, evento, monkeypatch):
    monkeypatch.setenv("AGENTE_MODO", "teste")
    monkeypatch.setenv("NUMEROS_LIBERADOS", OUTRO)

    assert postar(cliente, evento("inbound_texto", LEAD)).status_code == 200
    assert banco.chamadas == []  # nem abre conexão com o banco


def test_modo_teste_processa_numero_liberado(cliente, banco, evento, monkeypatch):
    monkeypatch.setenv("NUMEROS_LIBERADOS", f"{OUTRO},{LEAD}")

    assert postar(cliente, evento("inbound_texto", LEAD)).status_code == 200
    assert [m.telefone for m in banco.salvas] == [LEAD]


def test_cpf_digitado_nao_chega_ao_banco_nem_ao_log(cliente, banco, agendados, evento, monkeypatch, capsys):
    monkeypatch.setenv("NUMEROS_LIBERADOS", LEAD)
    corpo = evento("inbound_texto", LEAD)
    corpo["whatsappInboundMessage"]["text"]["body"] = "meu cpf é 52998224725"

    assert postar(cliente, corpo).status_code == 200

    assert [m.texto for m in banco.salvas] == ["meu cpf é [CPF removido]"]
    assert "52998224725" not in repr(agendados) + capsys.readouterr().out


def test_sem_agente_modo_vale_o_modo_teste(cliente, banco, evento):
    # Lead de anúncio, que passaria em produção: sem a variável, não passa.
    assert postar(cliente, evento("inbound_anuncio", LEAD)).status_code == 200
    assert banco.chamadas == []


def test_producao_aceita_lead_de_anuncio(cliente, banco, evento, monkeypatch):
    monkeypatch.setenv("AGENTE_MODO", "producao")

    assert postar(cliente, evento("inbound_anuncio", LEAD)).status_code == 200
    mensagem, exigir_conversa = banco.chamadas[0]
    assert exigir_conversa is False
    assert banco.salvas == [mensagem]


def test_producao_recusa_numero_sem_anuncio_e_sem_conversa(cliente, banco, evento, monkeypatch):
    monkeypatch.setenv("AGENTE_MODO", "producao")

    assert postar(cliente, evento("inbound_texto", LEAD)).status_code == 200
    assert banco.chamadas[0][1] is True  # pediu para gravar só se houver conversa
    assert banco.salvas == []


def test_producao_aceita_numero_que_ja_tem_conversa(cliente, banco, evento, monkeypatch):
    monkeypatch.setenv("AGENTE_MODO", "producao")
    banco.conversas.add(LEAD)

    assert postar(cliente, evento("inbound_texto", LEAD)).status_code == 200
    assert [m.telefone for m in banco.salvas] == [LEAD]


@pytest.mark.parametrize("modo", ["teste", "producao"])
def test_eco_de_numero_desconhecido_nao_cria_nada(cliente, banco, evento, monkeypatch, modo):
    # Liberado de propósito: nem assim o eco cria lead.
    monkeypatch.setenv("AGENTE_MODO", modo)
    monkeypatch.setenv("NUMEROS_LIBERADOS", LEAD)

    assert postar(cliente, evento("eco_texto", LEAD)).status_code == 200
    assert banco.chamadas[0][1] is True
    assert banco.salvas == []


def test_eco_de_conversa_existente_e_salvo(cliente, banco, evento, monkeypatch):
    monkeypatch.setenv("AGENTE_MODO", "producao")
    banco.conversas.add(LEAD)

    assert postar(cliente, evento("eco_texto", LEAD)).status_code == 200
    assert [m.autor for m in banco.salvas] == ["corretora"]


@pytest.mark.parametrize("modo", ["teste", "producao"])
def test_log_do_nao_elegivel_nao_tem_texto_nem_numero_completo(cliente, banco, evento, monkeypatch, capsys, modo):
    # Teste: barrado antes do banco. Produção: barrado por não ter conversa.
    monkeypatch.setenv("AGENTE_MODO", modo)
    ev = evento("inbound_texto", LEAD, texto=TEXTO_PESSOAL)

    assert postar(cliente, ev).status_code == 200
    log = capsys.readouterr().out
    assert log.strip() == "Evento não elegível: whatsapp.inbound_message.received +55119****8888"
    assert LEAD not in log
    assert "chego" not in log
    assert ev["whatsappInboundMessage"]["wamid"] not in log
    assert banco.salvas == []


def historico_do_app():
    # Sintético, no formato do evento de histórico da YCloud (whatsapp.smb.history):
    # traz conversas antigas do app, com número e texto.
    return {
        "id": "evt_historico",
        "type": "whatsapp.smb.history",
        "apiVersion": "v2",
        "phase": 0,
        "progress": 50,
        "whatsappMessage": {"wamid": "wamid.antiga", "from": LEAD, "type": "text", "text": {"body": TEXTO_PESSOAL}},
    }


@pytest.mark.parametrize("modo", ["teste", "producao"])
def test_historico_do_app_e_ignorado_sem_salvar(cliente, banco, monkeypatch, capsys, modo):
    monkeypatch.setenv("AGENTE_MODO", modo)
    monkeypatch.setenv("NUMEROS_LIBERADOS", LEAD)

    assert postar(cliente, historico_do_app()).status_code == 200
    assert banco.chamadas == []
    assert capsys.readouterr().out.strip() == "Evento ignorado: whatsapp.smb.history"


@pytest.mark.parametrize("tipo", ["whatsapp.smb.contacts", "whatsapp.smb.app_state_sync", "contact.created"])
def test_tipo_fora_da_lista_e_ignorado_sem_salvar(cliente, banco, monkeypatch, tipo):
    # A YCloud não documenta o nome do evento de sincronização de contatos;
    # qualquer tipo que não seja mensagem do lead ou eco fica de fora.
    monkeypatch.setenv("AGENTE_MODO", "producao")
    evento = {**historico_do_app(), "type": tipo}

    assert postar(cliente, evento).status_code == 200
    assert banco.chamadas == []


# --- quem recebe resposta (atendimento em background) --------------------------


@pytest.mark.parametrize(
    "modo, liberados, nome, agenda",
    [
        ("teste", LEAD, "inbound_texto", True),
        ("observacao", LEAD, "inbound_texto", True),
        ("observacao", OUTRO, "inbound_anuncio", False),  # grava, mas não responde
        ("producao", OUTRO, "inbound_anuncio", True),
    ],
)
def test_webhook_agenda_resposta_conforme_o_modo(
    cliente, banco, agendados, evento, monkeypatch, modo, liberados, nome, agenda
):
    monkeypatch.setenv("AGENTE_MODO", modo)
    monkeypatch.setenv("NUMEROS_LIBERADOS", liberados)

    assert postar(cliente, evento(nome, LEAD)).status_code == 200
    assert [m.telefone for m in banco.salvas] == [LEAD]
    assert [m.telefone for m in agendados] == ([LEAD] if agenda else [])


def test_reenvio_da_ycloud_nao_agenda_de_novo(cliente, banco, agendados, evento, monkeypatch):
    monkeypatch.setenv("NUMEROS_LIBERADOS", LEAD)
    ev = evento("inbound_texto", LEAD)

    postar(cliente, ev)
    postar(cliente, ev)

    assert len(banco.salvas) == 1
    assert len(agendados) == 1


def test_eco_da_corretora_nao_agenda_resposta(cliente, banco, agendados, evento, monkeypatch):
    monkeypatch.setenv("AGENTE_MODO", "producao")
    banco.conversas.add(LEAD)

    assert postar(cliente, evento("eco_texto", LEAD)).status_code == 200
    assert len(banco.salvas) == 1
    assert agendados == []


def test_reacao_do_lead_e_gravada_sem_agendar_resposta(cliente, banco, agendados, evento, monkeypatch):
    monkeypatch.setenv("NUMEROS_LIBERADOS", LEAD)
    ev = evento("inbound_texto", LEAD)
    dados = ev["whatsappInboundMessage"]
    dados.pop("text")
    dados["type"] = "reaction"
    dados["reaction"] = {"message_id": "wamid.do_agente", "emoji": "👍"}

    assert postar(cliente, ev).status_code == 200
    assert [m.tipo for m in banco.salvas] == ["reaction"]
    assert agendados == []


# --- kill switch (ADR 0007) ------------------------------------------------------

from datetime import date, timedelta, timezone

from app import ycloud
from app.controle import Comando, Pendente
from app.repositorio import Controle

ALERTA = "+5511933334444"
EMPRESA = "+5511900001111"
DESLIGOU_EM = datetime(2026, 12, 16, 17, 5, tzinfo=timezone.utc)


class ControleFalso:
    """Faz o papel de repositorio.comandar, como o SQL (testado em test_repositorio.py)."""

    def __init__(self):
        self.ligado = True
        self.desde = DESLIGOU_EM
        self.ultimo = None
        self.chamadas = []
        self.pendentes = ()
        self.dias = []

    def comandar(self, comando, telefone, wamid, hoje=None):
        self.dias.append(hoje)
        self.chamadas.append((comando, telefone, wamid))
        if wamid == self.ultimo:
            return None
        self.ultimo = wamid
        novo = {Comando.PARAR: False, Comando.LIGAR: True}.get(comando, self.ligado)
        pendentes = self.pendentes if comando in (Comando.STATUS, Comando.LIGAR) else ()
        mudou, self.ligado = novo != self.ligado, novo
        return Controle(self.ligado, self.desde, pendentes, mudou)


class EnvioFalso:
    def __init__(self, falhar=False):
        self.enviados = []
        self.falhar = falhar

    async def __call__(self, para, texto, remetente=None):
        if self.falhar:
            raise RuntimeError(f"falhou para {para}")
        self.enviados.append((para, texto, remetente))
        return "wamid.confirmacao"


@pytest.fixture
def controle_falso(monkeypatch):
    falso = ControleFalso()
    monkeypatch.setattr(repositorio, "comandar", falso.comandar)
    return falso


@pytest.fixture
def confirmacoes(monkeypatch):
    falso = EnvioFalso()
    monkeypatch.setattr(ycloud, "enviar_texto", falso)
    return falso


@pytest.fixture
def com_alerta(cliente, monkeypatch):
    monkeypatch.setenv("ALERTA_NUMERO", ALERTA)
    monkeypatch.setenv("NUMEROS_LIBERADOS", LEAD)
    return cliente


@pytest.mark.parametrize("modo", ["teste", "observacao", "producao"])
def test_parar_do_alerta_desliga_e_confirma_sem_gravar(
    com_alerta, banco, agendados, controle_falso, confirmacoes, evento, monkeypatch, modo
):
    monkeypatch.setenv("AGENTE_MODO", modo)
    ev = evento("inbound_texto", ALERTA, texto="parar agente!")
    ev["whatsappInboundMessage"]["to"] = EMPRESA

    assert postar(com_alerta, ev).status_code == 200

    assert controle_falso.chamadas == [(Comando.PARAR, ALERTA, ev["whatsappInboundMessage"]["wamid"])]
    assert controle_falso.ligado is False
    assert banco.chamadas == []  # nem lead, nem conversa, nem mensagem
    assert agendados == []  # nem IA
    assert confirmacoes.enviados == [
        (ALERTA, "Agente desligado ✅ Ele não responde mais ninguém até você mandar LIGAR AGENTE.", EMPRESA)
    ]


def test_confirmacao_sai_do_numero_que_recebeu_o_comando(com_alerta, banco, controle_falso, confirmacoes, evento):
    chip = "+5511900002222"
    ev = evento("inbound_texto", ALERTA, texto="STATUS AGENTE")
    ev["whatsappInboundMessage"]["to"] = chip

    postar(com_alerta, ev)

    assert confirmacoes.enviados == [(ALERTA, "O agente está ligado.", chip)]


def test_numero_liberado_tambem_comanda(com_alerta, banco, controle_falso, confirmacoes, evento):
    postar(com_alerta, evento("inbound_texto", LEAD, texto="PARAR AGENTE"))

    assert controle_falso.ligado is False
    assert banco.chamadas == []


@pytest.fixture
def retomadas(monkeypatch):
    lista = []

    async def registrar(pendentes):
        lista.append([p.telefone for p in pendentes])

    monkeypatch.setattr(atendimento, "retomar", registrar)
    return lista


def _pendente(telefone, horas_atras):
    quando = AGORA - timedelta(hours=horas_atras)
    return Pendente(telefone, "Maria", quando, quando, f"wamid.{telefone}", 1)


def test_ligar_lista_e_retoma_so_o_que_esta_na_janela_e_o_agente_responderia(
    com_alerta, banco, controle_falso, confirmacoes, retomadas, evento, monkeypatch
):
    # Modo teste: só LEAD é liberado; OUTRO é da corretora desde sempre.
    monkeypatch.setenv("AGENTE_MODO", "teste")
    controle_falso.ligado = False
    controle_falso.pendentes = (_pendente(LEAD, 1), _pendente(OUTRO, 1))

    postar(com_alerta, evento("inbound_texto", ALERTA, texto="Ligar agente"))

    (_, texto, _), = confirmacoes.enviados
    assert "Ele já vai responder quem ficou esperando (1 cliente)" in texto
    assert LEAD.lstrip("+") in texto and OUTRO.lstrip("+") not in texto
    assert retomadas == [[LEAD]]


def _pendente_ha(telefone, minutos_atras):
    quando = AGORA - timedelta(minutes=minutos_atras)
    return Pendente(telefone, "Maria", quando, quando, f"wamid.{telefone}", 1)


def test_ligar_ja_ligado_retoma_so_as_paradas_ha_mais_de_5_minutos(
    com_alerta, banco, controle_falso, confirmacoes, retomadas, evento, monkeypatch
):
    monkeypatch.setenv("AGENTE_MODO", "producao")
    controle_falso.ligado = True
    # A de 1 min ainda está com o próprio processamento (espera de 6 s, IA).
    controle_falso.pendentes = (_pendente_ha(LEAD, 40), _pendente_ha(OUTRO, 1))

    postar(com_alerta, evento("inbound_texto", ALERTA, texto="LIGAR AGENTE"))

    texto = confirmacoes.enviados[0][1]
    assert texto.startswith("O agente já estava ligado ✅")
    assert LEAD.lstrip("+") in texto and OUTRO.lstrip("+") not in texto
    assert retomadas == [[LEAD]]


def test_ligar_nao_retoma_quem_passou_de_24h(com_alerta, banco, controle_falso, confirmacoes, retomadas, evento):
    controle_falso.ligado = False
    controle_falso.pendentes = (_pendente(LEAD, 30),)

    postar(com_alerta, evento("inbound_texto", ALERTA, texto="LIGAR AGENTE"))

    assert "Responda você" in confirmacoes.enviados[0][1]
    assert retomadas == []


def test_status_nao_retoma_nada(com_alerta, banco, controle_falso, confirmacoes, retomadas, evento):
    controle_falso.ligado = False
    controle_falso.pendentes = (_pendente(LEAD, 1),)

    postar(com_alerta, evento("inbound_texto", ALERTA, texto="status agente"))

    texto = confirmacoes.enviados[0][1]
    assert texto.startswith("O agente está desligado desde 16/12 às 14h05.")
    assert "Esperando resposta (1 cliente)" in texto
    assert retomadas == []


def test_reenvio_do_comando_nao_muda_nada_nem_confirma_de_novo(
    com_alerta, banco, controle_falso, confirmacoes, evento, capsys
):
    ev = evento("inbound_texto", ALERTA, texto="PARAR AGENTE")

    postar(com_alerta, ev)
    postar(com_alerta, ev)

    assert len(confirmacoes.enviados) == 1
    assert "Comando repetido, ignorado: parar +55119****4444" in capsys.readouterr().out


def test_comando_abre_a_janela_da_retomada(com_alerta, controle_falso, confirmacoes, evento, monkeypatch):
    from app import janela

    monkeypatch.setattr(janela, "_aberta_ate", float("-inf"))
    postar(com_alerta, evento("inbound_texto", ALERTA, texto="LIGAR AGENTE"))

    assert janela.aberta()


def test_comando_de_numero_nao_autorizado_vira_mensagem_comum(
    com_alerta, banco, agendados, controle_falso, confirmacoes, evento, monkeypatch
):
    monkeypatch.setenv("AGENTE_MODO", "producao")
    banco.conversas.add(OUTRO)

    postar(com_alerta, evento("inbound_texto", OUTRO, texto="PARAR AGENTE"))

    assert controle_falso.chamadas == []
    assert confirmacoes.enviados == []
    assert [(m.telefone, m.texto) for m in banco.salvas] == [(OUTRO, "PARAR AGENTE")]
    assert [m.telefone for m in agendados] == [OUTRO]


def test_frase_com_o_comando_no_meio_nao_e_comando(com_alerta, banco, agendados, controle_falso, confirmacoes, evento):
    postar(com_alerta, evento("inbound_texto", LEAD, texto="não quero parar agente"))

    assert controle_falso.chamadas == []
    assert [m.texto for m in banco.salvas] == ["não quero parar agente"]
    assert [m.telefone for m in agendados] == [LEAD]


def test_eco_com_o_comando_nao_muda_nada(com_alerta, banco, agendados, controle_falso, confirmacoes, evento, monkeypatch):
    # A corretora escreveu "PARAR AGENTE" para um lead pelo app: é conversa.
    monkeypatch.setenv("AGENTE_MODO", "producao")
    banco.conversas.add(LEAD)

    postar(com_alerta, evento("eco_texto", LEAD, texto="PARAR AGENTE"))

    assert controle_falso.chamadas == []
    assert confirmacoes.enviados == []
    assert [m.autor for m in banco.salvas] == ["corretora"]
    assert agendados == []


def test_log_do_comando_sem_texto_nem_numero_completo(com_alerta, banco, controle_falso, evento, monkeypatch, capsys):
    monkeypatch.setattr(ycloud, "enviar_texto", EnvioFalso(falhar=True))

    postar(com_alerta, evento("inbound_texto", ALERTA, texto="PARAR AGENTE"))

    log = capsys.readouterr().out
    assert "Comando aplicado: parar +55119****4444" in log
    assert "Falha na confirmação do comando: parar RuntimeError +55119****4444" in log
    assert ALERTA not in log
    assert "AGENTE" not in log
    assert "desligado" not in log


@pytest.mark.parametrize("modo", ["teste", "observacao", "producao"])
def test_mensagem_comum_do_alerta_e_ignorada(com_alerta, banco, agendados, controle_falso, evento, monkeypatch, capsys, modo):
    monkeypatch.setenv("AGENTE_MODO", modo)

    postar(com_alerta, evento("inbound_anuncio", ALERTA))

    assert banco.chamadas == []
    assert controle_falso.chamadas == []
    assert capsys.readouterr().out.strip() == "Evento não elegível: whatsapp.inbound_message.received +55119****4444"


@pytest.mark.parametrize("variavel", ["WHATSAPP_NUMERO_EMPRESA", "ALERTA_REMETENTE"])
def test_mensagem_de_numero_da_empresa_e_ignorada(cliente, banco, agendados, evento, monkeypatch, variavel):
    monkeypatch.setenv("AGENTE_MODO", "producao")
    monkeypatch.setenv(variavel, EMPRESA)
    monkeypatch.setenv("NUMEROS_LIBERADOS", EMPRESA)

    postar(cliente, evento("inbound_anuncio", EMPRESA))

    assert banco.chamadas == []
    assert agendados == []


# --- retomada da manhã (ADR 0007) ------------------------------------------------


def as_horas(monkeypatch, hora, minuto=0):
    monkeypatch.setattr(webhook, "_agora", lambda: AGORA.replace(hour=hora, minute=minuto))


@pytest.mark.parametrize("nome", ["inbound_anuncio", "eco_texto"])
def test_qualquer_evento_assinado_no_horario_agenda_a_retomada(cliente, banco, manhas, evento, nome):
    # Modo teste e número fora da lista: o evento é ignorado, mas acorda a retomada.
    postar(cliente, evento(nome, OUTRO))

    assert banco.chamadas == []
    assert manhas == [date(2026, 12, 17)]


def test_evento_de_tipo_ignorado_tambem_agenda_a_retomada(cliente, manhas):
    postar(cliente, {"type": "whatsapp.message.updated"})

    assert manhas == [date(2026, 12, 17)]


@pytest.mark.parametrize("hora, minuto, agenda", [(5, 59, False), (6, 0, True), (20, 59, True), (21, 0, False)])
def test_retomada_so_e_agendada_das_6h_as_21h(cliente, manhas, monkeypatch, hora, minuto, agenda):
    as_horas(monkeypatch, hora, minuto)

    postar(cliente, {"teste": True})

    assert bool(manhas) is agenda


def test_evento_sem_assinatura_nao_agenda_a_retomada(cliente, manhas):
    assert cliente.post("/webhook/ycloud", content=CORPO).status_code == 401
    assert manhas == []


def test_dia_ja_resolvido_nao_agenda_de_novo_e_o_seguinte_sim(cliente, manhas, monkeypatch):
    monkeypatch.setattr(atendimento, "_manha_resolvida", AGORA.date())
    postar(cliente, {"teste": True})
    assert manhas == []

    monkeypatch.setattr(webhook, "_agora", lambda: AGORA + timedelta(days=1))
    postar(cliente, {"teste": True})
    assert manhas == [date(2026, 12, 18)]


def test_resposta_ao_lead_vem_antes_da_retomada(cliente, banco, evento, monkeypatch):
    # As tarefas rodam em fila: a retomada na frente atrasaria o lead em minutos.
    ordem = []

    async def processar(mensagem):
        ordem.append("resposta")

    async def retomar(hoje):
        ordem.append("retomada")

    monkeypatch.setattr(atendimento, "processar", processar)
    monkeypatch.setattr(atendimento, "retomar_de_manha", retomar)
    monkeypatch.setenv("NUMEROS_LIBERADOS", LEAD)

    postar(cliente, evento("inbound_texto", LEAD))

    assert ordem == ["resposta", "retomada"]


def test_comando_leva_o_dia_so_no_horario(com_alerta, controle_falso, confirmacoes, evento, monkeypatch):
    postar(com_alerta, evento("inbound_texto", ALERTA, texto="LIGAR AGENTE"))
    as_horas(monkeypatch, 22)
    postar(com_alerta, evento("inbound_texto", LEAD, texto="LIGAR AGENTE"))

    # De noite o LIGAR só manda a boas-vindas: a retomada da manhã ainda é precisa.
    assert controle_falso.dias == [date(2026, 12, 17), None]
