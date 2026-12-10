"""Repositório contra um PostgreSQL de verdade.

Roda só com DATABASE_URL_TEST (local: docker compose up -d; no CI: service
postgres). Sem ela, os testes são pulados. Os testes apagam as tabelas: nunca
aponte DATABASE_URL_TEST para o Neon.
"""

import os
from dataclasses import replace

import pytest

from app.eventos import ler_evento
from app.repositorio import conectar, estado_da_conversa, salvar_mensagem
from scripts.criar_tabelas import aplicar_schema

URL = os.environ.get("DATABASE_URL_TEST")
pytestmark = pytest.mark.skipif(not URL, reason="DATABASE_URL_TEST não configurada")


@pytest.fixture(scope="module")
def banco():
    with conectar(URL) as conexao:
        # Recria do zero para testar sempre o schema.sql atual.
        conexao.execute("DROP TABLE IF EXISTS mensagens, conversas, leads")
        aplicar_schema(conexao)
        yield conexao


@pytest.fixture
def conexao(banco):
    banco.execute("TRUNCATE mensagens, conversas, leads")
    return banco


def contar(conexao, tabela):
    return conexao.execute(f"SELECT count(*) FROM {tabela}").fetchone()[0]


def test_wamid_repetido_nao_duplica(conexao, exemplo):
    msg = ler_evento(exemplo("inbound_texto"))

    assert salvar_mensagem(conexao, msg) is True
    assert salvar_mensagem(conexao, msg) is False
    assert contar(conexao, "mensagens") == 1
    assert contar(conexao, "leads") == 1


def test_eco_muda_a_conversa_para_corretora(conexao, exemplo):
    do_lead = ler_evento(exemplo("inbound_texto"))
    eco = ler_evento(exemplo("eco_imagem"))  # mesmo lead: CUSTOMER-PHONE-NUMBER

    salvar_mensagem(conexao, do_lead)
    assert estado_da_conversa(conexao, do_lead.telefone) == "agente"

    salvar_mensagem(conexao, eco)
    assert estado_da_conversa(conexao, do_lead.telefone) == "corretora"


def test_lead_escrever_de_novo_nao_reativa_o_agente(conexao, exemplo):
    salvar_mensagem(conexao, ler_evento(exemplo("eco_imagem")))
    nova = replace(ler_evento(exemplo("inbound_texto")), wamid="wamid.outra")

    salvar_mensagem(conexao, nova)
    assert estado_da_conversa(conexao, nova.telefone) == "corretora"


def test_eco_repetido_nao_silencia_o_agente_reativado(conexao, exemplo):
    eco = ler_evento(exemplo("eco_imagem"))
    salvar_mensagem(conexao, eco)
    # Simula a reativação do agente (ainda não existe função para isso).
    conexao.execute("UPDATE conversas SET estado = 'agente'")

    assert salvar_mensagem(conexao, eco) is False  # reenvio da YCloud
    assert estado_da_conversa(conexao, eco.telefone) == "agente"


def test_eco_de_lead_novo_e_depois_resposta_completa_o_lead(conexao, exemplo):
    salvar_mensagem(conexao, ler_evento(exemplo("eco_imagem")))
    salvar_mensagem(conexao, ler_evento(exemplo("inbound_anuncio")))

    nome, origem = conexao.execute("SELECT nome, origem_anuncio FROM leads").fetchone()
    assert nome == "Joe"
    assert origem["source_id"] == "MEDIA-ID"
    assert estado_da_conversa(conexao, "CUSTOMER-PHONE-NUMBER") == "corretora"


def test_rota_responde_200_e_nao_duplica(conexao, exemplo, monkeypatch):
    import json

    from fastapi.testclient import TestClient

    from app.main import app
    from tests.test_webhook import SEGREDO, assinar

    monkeypatch.setenv("YCLOUD_WEBHOOK_SECRET", SEGREDO)
    monkeypatch.setenv("DATABASE_URL", URL)
    corpo = json.dumps(exemplo("inbound_texto")).encode()
    cliente = TestClient(app)
    for _ in range(2):
        resposta = cliente.post(
            "/webhook/ycloud",
            content=corpo,
            headers={"Content-Type": "application/json", "YCloud-Signature": assinar(corpo)},
        )
        assert resposta.status_code == 200
    assert contar(conexao, "mensagens") == 1
