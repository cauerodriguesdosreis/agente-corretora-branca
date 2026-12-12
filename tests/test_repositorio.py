"""Repositório contra um PostgreSQL de verdade.

Roda só com DATABASE_URL_TEST (local: docker compose up -d; no CI: service
postgres). Sem ela, os testes são pulados. Os testes apagam as tabelas: nunca
aponte DATABASE_URL_TEST para o Neon.
"""

import os
from dataclasses import replace

import pytest

from app.eventos import ler_evento
from app.repositorio import Resultado, conectar, estado_da_conversa, salvar_mensagem
from scripts.criar_tabelas import aplicar_schema

URL = os.environ.get("DATABASE_URL_TEST")
pytestmark = pytest.mark.skipif(not URL, reason="DATABASE_URL_TEST não configurada")

TABELAS = ("leads", "mensagens", "conversas")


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


def banco_vazio(conexao):
    return all(contar(conexao, tabela) == 0 for tabela in TABELAS)


def test_wamid_repetido_nao_duplica(conexao, exemplo):
    msg = ler_evento(exemplo("inbound_texto"))

    assert salvar_mensagem(conexao, msg) is Resultado.SALVA
    assert salvar_mensagem(conexao, msg) is Resultado.REPETIDA
    assert contar(conexao, "mensagens") == 1
    assert contar(conexao, "leads") == 1


def test_eco_muda_a_conversa_para_corretora(conexao, exemplo):
    do_lead = ler_evento(exemplo("inbound_texto"))
    eco = ler_evento(exemplo("eco_imagem"))  # mesmo lead: CUSTOMER-PHONE-NUMBER

    salvar_mensagem(conexao, do_lead)
    assert estado_da_conversa(conexao, do_lead.telefone) == "agente"

    assert salvar_mensagem(conexao, eco) is Resultado.SALVA
    assert estado_da_conversa(conexao, do_lead.telefone) == "corretora"


def test_lead_escrever_de_novo_nao_reativa_o_agente(conexao, exemplo):
    do_lead = ler_evento(exemplo("inbound_texto"))
    salvar_mensagem(conexao, do_lead)
    salvar_mensagem(conexao, ler_evento(exemplo("eco_imagem")))

    salvar_mensagem(conexao, replace(do_lead, wamid="wamid.outra"))
    assert estado_da_conversa(conexao, do_lead.telefone) == "corretora"


def test_eco_repetido_nao_silencia_o_agente_reativado(conexao, exemplo):
    salvar_mensagem(conexao, ler_evento(exemplo("inbound_texto")))
    eco = ler_evento(exemplo("eco_imagem"))
    salvar_mensagem(conexao, eco)
    # Simula a reativação do agente (ainda não existe função para isso).
    conexao.execute("UPDATE conversas SET estado = 'agente'")

    assert salvar_mensagem(conexao, eco) is Resultado.REPETIDA  # reenvio da YCloud
    assert estado_da_conversa(conexao, eco.telefone) == "agente"


def test_eco_de_numero_desconhecido_nao_cria_nada(conexao, exemplo):
    # Sem pedir exigir_conversa: o repositório barra o eco sozinho (segunda
    # barreira, além da trava de elegibilidade).
    eco = ler_evento(exemplo("eco_imagem"))

    assert salvar_mensagem(conexao, eco) is Resultado.SEM_CONVERSA
    assert banco_vazio(conexao)


def test_exigir_conversa_sem_conversa_nao_grava_nada(conexao, exemplo):
    # Produção, número sem anúncio e fora da lista (Decisao.SO_COM_CONVERSA).
    msg = ler_evento(exemplo("inbound_texto"))

    assert salvar_mensagem(conexao, msg, exigir_conversa=True) is Resultado.SEM_CONVERSA
    assert banco_vazio(conexao)


def test_exigir_conversa_com_conversa_salva(conexao, exemplo):
    primeira = ler_evento(exemplo("inbound_anuncio"))
    salvar_mensagem(conexao, primeira)

    seguinte = replace(ler_evento(exemplo("inbound_texto")), wamid="wamid.seguinte")
    assert salvar_mensagem(conexao, seguinte, exigir_conversa=True) is Resultado.SALVA
    assert contar(conexao, "mensagens") == 2


def test_lead_existente_so_tem_campos_vazios_completados(conexao, exemplo):
    sem_nome = replace(ler_evento(exemplo("inbound_texto")), nome=None)
    salvar_mensagem(conexao, sem_nome)
    # Os dois exemplos da YCloud têm o mesmo wamid; troca para ser mensagem nova.
    salvar_mensagem(conexao, replace(ler_evento(exemplo("inbound_anuncio")), wamid="wamid.anuncio"))

    nome, origem = conexao.execute("SELECT nome, origem_anuncio FROM leads").fetchone()
    assert nome == "Joe"
    assert origem["source_id"] == "MEDIA-ID"


# --- rota com o banco de verdade ------------------------------------------------


@pytest.fixture
def postar(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.test_webhook import SEGREDO
    from tests.test_webhook import postar as postar_assinado

    monkeypatch.setenv("YCLOUD_WEBHOOK_SECRET", SEGREDO)
    monkeypatch.setenv("DATABASE_URL", URL)
    monkeypatch.delenv("AGENTE_MODO", raising=False)
    monkeypatch.delenv("NUMEROS_LIBERADOS", raising=False)
    cliente = TestClient(app)

    def enviar(evento):
        resposta = postar_assinado(cliente, evento)
        assert resposta.status_code == 200
        return resposta

    return enviar


def test_rota_responde_200_e_nao_duplica(conexao, exemplo, postar, monkeypatch):
    monkeypatch.setenv("AGENTE_MODO", "producao")
    for _ in range(2):
        postar(exemplo("inbound_anuncio"))
    assert contar(conexao, "mensagens") == 1


def test_rota_nao_elegivel_nao_grava_nada(conexao, evento, postar, monkeypatch):
    monkeypatch.setenv("NUMEROS_LIBERADOS", "+5521988887777")
    postar(evento("inbound_texto", "+5511999998888"))
    assert banco_vazio(conexao)


def test_rota_producao_recusa_sem_anuncio_e_sem_conversa(conexao, exemplo, postar, monkeypatch):
    monkeypatch.setenv("AGENTE_MODO", "producao")
    postar(exemplo("inbound_texto"))
    assert banco_vazio(conexao)


def test_rota_eco_de_numero_desconhecido_nao_cria_nada(conexao, exemplo, postar, monkeypatch):
    monkeypatch.setenv("AGENTE_MODO", "producao")
    postar(exemplo("eco_texto"))
    assert banco_vazio(conexao)


def test_rota_producao_segue_a_conversa_depois_do_anuncio(conexao, exemplo, postar, monkeypatch):
    # Só a primeira mensagem traz o anúncio; as seguintes passam por já haver conversa.
    monkeypatch.setenv("AGENTE_MODO", "producao")
    postar(exemplo("inbound_anuncio"))
    seguinte = exemplo("inbound_texto")
    seguinte["whatsappInboundMessage"]["wamid"] = "wamid.seguinte"
    postar(seguinte)
    postar(exemplo("eco_imagem"))  # a corretora responde pelo app

    assert contar(conexao, "mensagens") == 3
    assert estado_da_conversa(conexao, "CUSTOMER-PHONE-NUMBER") == "corretora"
