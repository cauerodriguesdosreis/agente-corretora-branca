"""Repositório contra um PostgreSQL de verdade.

Roda só com DATABASE_URL_TEST (local: docker compose up -d; no CI: service
postgres). Sem ela, os testes são pulados. Os testes apagam as tabelas: nunca
aponte DATABASE_URL_TEST para o Neon.
"""

import asyncio
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import psycopg.rows

import psycopg
import pytest

from app import atendimento, repositorio, retomada
from app.controle import Comando
from app.eventos import Mensagem, ler_evento
from app.andamento import CAMPOS, ETAPAS, Andamento
from app.repositorio import (
    contato_anterior_do_lead,
    AVISO_SEM_CONTROLE,
    Manha,
    Registro,
    Resultado,
    Situacao,
    agente_enviou_desde,
    aplicar_comando,
    atualizar_lead,
    conectar,
    estado_da_conversa,
    marcar_retomada_da_manha,
    nome_do_lead,
    passar_para_corretora,
    registrar_envio,
    registrar_turno,
    salvar_mensagem,
    situacao,
    ultimas_mensagens,
)
from scripts.criar_tabelas import aplicar_schema

URL = os.environ.get("DATABASE_URL_TEST")
pytestmark = pytest.mark.skipif(not URL, reason="DATABASE_URL_TEST não configurada")

TABELAS = ("leads", "mensagens", "conversas")


@pytest.fixture(scope="module")
def banco():
    with conectar(URL) as conexao:
        # Recria do zero para testar sempre o schema.sql atual.
        # CASCADE leva junto a view metricas_conversas.
        conexao.execute("DROP TABLE IF EXISTS andamentos, respostas, turnos, mensagens, conversas, leads, controle_agente CASCADE")
        aplicar_schema(conexao)
        yield conexao


@pytest.fixture
def conexao(banco):
    banco.execute("TRUNCATE andamentos, respostas, turnos, mensagens, conversas, leads, controle_agente")
    aplicar_schema(banco)  # volta a linha do controle_agente, ligada
    return banco


def contar(conexao, tabela):
    return conexao.execute(f"SELECT count(*) FROM {tabela}").fetchone()[0]


def banco_vazio(conexao):
    return all(contar(conexao, tabela) == 0 for tabela in TABELAS)


def test_cpf_digitado_nao_fica_no_banco(conexao, exemplo):
    evento = exemplo("inbound_texto")
    evento["whatsappInboundMessage"]["text"]["body"] = "meu cpf é 529.982.247-25"

    salvar_mensagem(conexao, ler_evento(evento))

    assert conexao.execute("SELECT texto FROM mensagens").fetchall() == [("meu cpf é [CPF removido]",)]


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
    for variavel in ("ALERTA_NUMERO", "ALERTA_REMETENTE", "WHATSAPP_NUMERO_EMPRESA"):
        monkeypatch.delenv(variavel, raising=False)

    # Sem atendimento em background: aqui só importa o que a rota grava.
    from app import atendimento

    async def nao_atender(mensagem):
        pass

    monkeypatch.setattr(atendimento, "processar", nao_atender)
    # Nem a retomada da manhã, que depende da hora em que o teste roda.
    monkeypatch.setattr(atendimento, "falta_retomada_da_manha", lambda momento: False)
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


# --- funções do atendimento ----------------------------------------------------

TELEFONE = "CUSTOMER-PHONE-NUMBER"  # o número dos exemplos da YCloud


def test_situacao_sem_conversa(conexao):
    assert situacao(conexao, TELEFONE) == Situacao(estado=None, ultima_do_lead=None, agente_ligado=True)


def test_situacao_traz_estado_e_ultima_mensagem_do_lead(conexao, exemplo):
    msg = ler_evento(exemplo("inbound_texto"))
    salvar_mensagem(conexao, msg)
    salvar_mensagem(conexao, replace(msg, wamid="wamid.segunda"))
    registrar_envio(conexao, TELEFONE, "wamid.agente", "Oie!")  # do agente não conta

    # Mas conta como resposta depois da última do lead (respondida).
    assert situacao(conexao, TELEFONE) == Situacao(
        estado="agente", ultima_do_lead="wamid.segunda", agente_ligado=True, respondida=True
    )


def test_ultimas_mensagens_em_ordem_e_com_limite(conexao, exemplo):
    msg = ler_evento(exemplo("inbound_texto"))
    salvar_mensagem(conexao, replace(msg, wamid="w1", texto="um"))
    registrar_envio(conexao, TELEFONE, "w2", "dois")
    salvar_mensagem(conexao, replace(msg, wamid="w3", texto="tres"))

    assert ultimas_mensagens(conexao, TELEFONE, 2) == [
        Registro("agente", "text", "dois", "w2"),
        Registro("lead", "text", "tres", "w3"),
    ]


def motivo_gravado(conexao):
    return conexao.execute(
        "SELECT motivo_passagem, detalhe_passagem FROM conversas WHERE telefone = %s", (TELEFONE,)
    ).fetchone()


def test_passar_para_corretora(conexao, exemplo):
    salvar_mensagem(conexao, ler_evento(exemplo("inbound_texto")))

    assert passar_para_corretora(conexao, TELEFONE, "special_case") is True

    assert estado_da_conversa(conexao, TELEFONE) == "corretora"
    assert motivo_gravado(conexao) == ("special_case", None)


def test_passagem_grava_o_detalhe_da_visita(conexao, exemplo):
    salvar_mensagem(conexao, ler_evento(exemplo("inbound_texto")))
    detalhe = {"dia": "segunda-feira, 15/12", "horario": "11h", "local": "Interlagos"}

    passar_para_corretora(conexao, TELEFONE, "visita_escolhida", detalhe)

    assert motivo_gravado(conexao) == ("visita_escolhida", detalhe)


def test_segunda_passagem_nao_troca_o_motivo(conexao, exemplo):
    salvar_mensagem(conexao, ler_evento(exemplo("inbound_texto")))
    passar_para_corretora(conexao, TELEFONE, "special_case")

    assert passar_para_corretora(conexao, TELEFONE, "irritado") is False

    assert motivo_gravado(conexao) == ("special_case", None)


def test_schema_aplica_de_novo_sem_erro(conexao):
    # As colunas novas vêm por ALTER TABLE ... IF NOT EXISTS: rodar o
    # script num banco que já as tem (o Neon depois do deploy) não falha.
    aplicar_schema(conexao)


def test_envio_do_agente_nao_muda_o_estado_e_nao_duplica(conexao, exemplo):
    salvar_mensagem(conexao, ler_evento(exemplo("inbound_texto")))

    registrar_envio(conexao, TELEFONE, "wamid.agente", "Oie!")
    registrar_envio(conexao, TELEFONE, "wamid.agente", "Oie!")

    assert contar(conexao, "mensagens") == 2
    assert estado_da_conversa(conexao, TELEFONE) == "agente"


def test_nome_do_lead(conexao, exemplo):
    msg = ler_evento(exemplo("inbound_texto"))
    salvar_mensagem(conexao, msg)

    assert nome_do_lead(conexao, msg.telefone) == msg.nome
    assert nome_do_lead(conexao, "+5511900000000") is None


def test_contato_anterior_do_lead(conexao, exemplo):
    msg = ler_evento(exemplo("inbound_texto"))
    salvar_mensagem(conexao, msg)
    assert contato_anterior_do_lead(conexao, msg.telefone) == (None, None)

    atualizar_lead(conexao, msg.telefone, {"contato_anterior": True})
    assert contato_anterior_do_lead(conexao, msg.telefone) == (True, None)
    # O motivo contado depois atualiza e mantém o resto.
    atualizar_lead(conexao, msg.telefone, {"motivo_contato_anterior": "reprovou por renda"})
    assert contato_anterior_do_lead(conexao, msg.telefone) == (True, "reprovou por renda")
    assert contato_anterior_do_lead(conexao, "+5511900000000") == (None, None)


def test_agente_enviou_desde(conexao, exemplo):
    salvar_mensagem(conexao, ler_evento(exemplo("inbound_texto")))
    registrar_envio(conexao, TELEFONE, "wamid.agente", "Boas-vindas")
    agora = datetime.now(timezone.utc)

    assert agente_enviou_desde(conexao, TELEFONE, "Boas-vindas", agora - timedelta(hours=1)) is True
    assert agente_enviou_desde(conexao, TELEFONE, "Boas-vindas", agora + timedelta(minutes=1)) is False
    assert agente_enviou_desde(conexao, TELEFONE, "Outro texto", agora - timedelta(hours=1)) is False


def test_reacao_nao_conta_como_ultima_do_lead_nem_entra_no_historico(conexao, exemplo):
    msg = ler_evento(exemplo("inbound_texto"))
    salvar_mensagem(conexao, replace(msg, wamid="w1", texto="Quanto custa?"))
    salvar_mensagem(conexao, replace(msg, wamid="w2", tipo="reaction", texto=None))

    assert situacao(conexao, TELEFONE).ultima_do_lead == "w1"
    assert [r.wamid for r in ultimas_mensagens(conexao, TELEFONE, 10)] == ["w1"]



# --- kill switch (ADR 0007) ------------------------------------------------------

ALERTA = "+5511933334444"


def controle(conexao):
    return conexao.execute(
        "SELECT agente_ligado, atualizado_por, ultimo_comando_wamid FROM controle_agente"
    ).fetchall()


def test_schema_cria_o_controle_ligado(conexao):
    assert controle(conexao) == [(True, None, None)]
    assert situacao(conexao, TELEFONE).agente_ligado is True


def test_schema_de_novo_nao_religa_o_agente(conexao):
    aplicar_comando(conexao, Comando.PARAR, ALERTA, "w.parar")

    aplicar_schema(conexao)

    assert controle(conexao) == [(False, ALERTA, "w.parar")]


def test_controle_so_tem_uma_linha(conexao):
    import psycopg

    with pytest.raises(psycopg.errors.CheckViolation):
        conexao.execute("INSERT INTO controle_agente (id, agente_ligado) VALUES (2, true)")


def test_parar_e_ligar(conexao):
    parado = aplicar_comando(conexao, Comando.PARAR, ALERTA, "w1")
    assert parado.ligado is False
    assert situacao(conexao, TELEFONE).agente_ligado is False

    ligado = aplicar_comando(conexao, Comando.LIGAR, ALERTA, "w2")
    assert ligado.ligado is True
    assert ligado.desde >= parado.desde
    assert situacao(conexao, TELEFONE).agente_ligado is True


def test_mesmo_wamid_nao_aplica_de_novo(conexao):
    assert aplicar_comando(conexao, Comando.PARAR, ALERTA, "w1") is not None
    conexao.execute("UPDATE controle_agente SET agente_ligado = true")  # mudou por outro caminho

    assert aplicar_comando(conexao, Comando.PARAR, ALERTA, "w1") is None
    assert controle(conexao)[0][0] is True


def test_parar_de_novo_mantem_o_desde(conexao):
    primeiro = aplicar_comando(conexao, Comando.PARAR, ALERTA, "w1")
    segundo = aplicar_comando(conexao, Comando.PARAR, "+5511999998888", "w2")

    assert segundo.desde == primeiro.desde
    assert controle(conexao) == [(False, ALERTA, "w2")]


def test_status_nao_muda_o_estado(conexao):
    antes = aplicar_comando(conexao, Comando.PARAR, ALERTA, "w1")
    status = aplicar_comando(conexao, Comando.STATUS, ALERTA, "w2")

    assert (status.ligado, status.desde, status.pendentes) == (False, antes.desde, ())


def test_ligar_lista_so_as_conversas_que_ficaram_sem_resposta(conexao, exemplo):
    msg = ler_evento(exemplo("inbound_texto"))
    base = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)

    def lead(telefone, wamid, minutos):
        salvar_mensagem(conexao, replace(msg, telefone=telefone, wamid=wamid, recebida_em=base + timedelta(minutes=minutos)))

    lead("+5511900000001", "a1", 5)  # escreveu antes de desligar e ninguém respondeu: entra
    aplicar_comando(conexao, Comando.PARAR, ALERTA, "w.parar")
    lead("+5511900000002", "b1", 10)  # duas mensagens: entra com 2 e a mais nova
    lead("+5511900000002", "b2", 12)
    salvar_mensagem(conexao, replace(msg, telefone="+5511900000002", wamid="b.reacao", tipo="reaction", texto=None))
    lead("+5511900000003", "c1", 1)  # o agente respondeu, e depois o lead escreveu de novo: só a nova
    registrar_envio(conexao, "+5511900000003", "c.agente", "Oi!")
    lead("+5511900000003", "c2", 20)
    lead("+5511900000004", "d1", 15)  # a corretora respondeu pelo app (eco): sai
    salvar_mensagem(conexao, replace(ler_evento(exemplo("eco_texto")), telefone="+5511900000004", wamid="d.eco"))
    lead("+5511900000005", "e1", 15)  # passada para a corretora: sai
    passar_para_corretora(conexao, "+5511900000005", "special_case")
    lead("+5511900000006", "f1", 15)  # o agente respondeu por último: sai
    registrar_envio(conexao, "+5511900000006", "f.agente", "Oi!")

    ligado = aplicar_comando(conexao, Comando.LIGAR, ALERTA, "w.ligar")

    assert [(p.telefone, p.quantidade, p.ultima_wamid) for p in ligado.pendentes] == [
        ("+5511900000001", 1, "a1"),
        ("+5511900000002", 2, "b2"),
        ("+5511900000003", 1, "c2"),
    ]
    segundo = ligado.pendentes[1]
    assert (segundo.desde, segundo.ultima_em) == (base + timedelta(minutes=10), base + timedelta(minutes=12))
    assert ligado.pendentes[0].nome == msg.nome


def test_ligar_ja_ligado_tambem_lista_pendentes(conexao, exemplo):
    salvar_mensagem(conexao, ler_evento(exemplo("inbound_texto")))

    # Quem separa as paradas há mais de 5 min é o webhook (controle.parados).
    ligado = aplicar_comando(conexao, Comando.LIGAR, ALERTA, "w1")
    assert (ligado.ligado, ligado.mudou, len(ligado.pendentes)) == (True, False, 1)
    assert aplicar_comando(conexao, Comando.PARAR, ALERTA, "w2").mudou is True


def test_status_lista_pendentes_e_parar_nao(conexao, exemplo):
    salvar_mensagem(conexao, ler_evento(exemplo("inbound_texto")))

    assert aplicar_comando(conexao, Comando.PARAR, ALERTA, "w1").pendentes == ()
    assert len(aplicar_comando(conexao, Comando.STATUS, ALERTA, "w2").pendentes) == 1


def test_sem_a_linha_o_agente_conta_como_desligado(conexao, capsys):
    conexao.execute("DELETE FROM controle_agente")

    assert situacao(conexao, TELEFONE).agente_ligado is False
    assert AVISO_SEM_CONTROLE in capsys.readouterr().out


def test_comando_sem_a_linha_cria_desligada_e_aplica(conexao, capsys):
    conexao.execute("DELETE FROM controle_agente")

    status = aplicar_comando(conexao, Comando.STATUS, ALERTA, "w1")
    assert status.ligado is False
    assert AVISO_SEM_CONTROLE in capsys.readouterr().out

    assert aplicar_comando(conexao, Comando.LIGAR, ALERTA, "w2").ligado is True


# --- ficha do lead (registrar_lead) --------------------------------------------------


def ficha(conexao, telefone):
    return conexao.execute(
        "SELECT estagio, composicao_renda, vinculo, renda_bruta, regiao_atual, regiao_interesse, "
        "status, motivo_nutricao FROM leads WHERE telefone = %s",
        (telefone,),
    ).fetchone()


def test_lead_novo_comeca_ativo_e_sem_ficha(conexao, exemplo):
    msg = ler_evento(exemplo("inbound_texto"))
    salvar_mensagem(conexao, msg)

    assert ficha(conexao, msg.telefone) == (None, None, None, None, None, None, "ativo", None)


def test_upsert_parcial_so_mexe_nos_campos_enviados(conexao, exemplo):
    msg = ler_evento(exemplo("inbound_texto"))
    salvar_mensagem(conexao, msg)

    assert atualizar_lead(conexao, msg.telefone, {"vinculo": "clt", "renda_bruta": 3500.0}) == ["vinculo", "renda_bruta"]
    atualizar_lead(conexao, msg.telefone, {"regiao_atual": "Grajaú", "renda_bruta": 3800.0})

    estagio, composicao, vinculo, renda, atual, interesse, status, motivo = ficha(conexao, msg.telefone)
    assert (estagio, composicao, vinculo, atual, interesse) == (None, None, "clt", "Grajaú", None)
    assert float(renda) == 3800.0
    assert (status, motivo) == ("ativo", None)
    # O resto do lead fica como estava.
    assert nome_do_lead(conexao, msg.telefone) == msg.nome


def test_status_e_motivo_de_nutricao_vao_juntos(conexao, exemplo):
    msg = ler_evento(exemplo("inbound_texto"))
    salvar_mensagem(conexao, msg)
    atualizar_lead(conexao, msg.telefone, {"vinculo": "clt"})

    atualizar_lead(conexao, msg.telefone, status="nutricao", motivo_nutricao="restricao_nome")
    assert ficha(conexao, msg.telefone)[2:] == ("clt", None, None, None, "nutricao", "restricao_nome")

    # Sair da nutrição limpa o motivo antigo.
    atualizar_lead(conexao, msg.telefone, status="escalado")
    assert ficha(conexao, msg.telefone)[6:] == ("escalado", None)


def test_sem_campo_nem_status_nao_mexe_no_banco(conexao):
    assert atualizar_lead(conexao, "+5511000000000", {}) == []
    assert atualizar_lead(conexao, "+5511000000000", {"vinculo": None}) == []
    assert contar(conexao, "leads") == 0


@pytest.mark.parametrize(
    "campos",
    [
        {"vinculo": "bolsista"},
        {"estagio": "quase"},
        {"composicao_renda": "tres"},
        {"renda_bruta": -1},
        {"renda_bruta": 1_000_000},
    ],
)
def test_valor_fora_da_lista_e_recusado_pelo_banco(conexao, exemplo, campos):
    msg = ler_evento(exemplo("inbound_texto"))
    salvar_mensagem(conexao, msg)

    with pytest.raises(psycopg.errors.CheckViolation):
        with conexao.transaction():
            atualizar_lead(conexao, msg.telefone, campos)
    assert ficha(conexao, msg.telefone)[:6] == (None,) * 6


@pytest.mark.parametrize("campos", [{"cpf": "12345678900"}, {"telefone": "+5511999990000"}, {"status": "escalado"}])
def test_campo_fora_da_ficha_nunca_vira_coluna(conexao, campos):
    with pytest.raises(ValueError, match="fora da ficha"):
        atualizar_lead(conexao, "+5511000000000", campos)


def test_status_fora_da_lista_e_recusado(conexao):
    with pytest.raises(ValueError, match="status deve ser"):
        atualizar_lead(conexao, "+5511000000000", status="vip")


# --- métricas: tabela turnos e view metricas_conversas --------------------------------

from app.guardrails import SAO_PAULO  # noqa: E402
from app.metricas import Consumo  # noqa: E402

LEAD_METRICAS = "+5511999990002"


def conversa_com(conexao, *mensagens, telefone=LEAD_METRICAS):
    """Lead, conversa e mensagens (autor, quando em São Paulo, tipo opcional) direto no banco."""
    conexao.execute("INSERT INTO leads (telefone) VALUES (%s)", (telefone,))
    conexao.execute("INSERT INTO conversas (telefone, estado) VALUES (%s, 'agente')", (telefone,))
    for i, (autor, quando, *tipo) in enumerate(mensagens):
        conexao.execute(
            "INSERT INTO mensagens (wamid, telefone, autor, tipo, recebida_em) VALUES (%s, %s, %s, %s, %s)",
            (f"wamid.{telefone}.{i}", telefone, autor, tipo[0] if tipo else "text", quando),
        )


def sp(dia, hora, minuto=0):
    return datetime(2026, 12, dia, hora, minuto, tzinfo=SAO_PAULO)


def metricas_de(conexao, telefone=LEAD_METRICAS):
    with conexao.cursor(row_factory=psycopg.rows.dict_row) as cursor:
        return cursor.execute("SELECT * FROM metricas_conversas WHERE telefone = %s", (telefone,)).fetchone()


def test_turnos_somam_na_view_por_conversa(conexao):
    conversa_com(conexao, ("lead", sp(14, 10)), ("agente", sp(14, 10, 1)))
    registrar_turno(conexao, LEAD_METRICAS, Consumo("modelo-x", 2, 3000, 100, 600, ["consultar_regioes"]), "respondeu", 0.00051)
    registrar_turno(conexao, LEAD_METRICAS, Consumo("modelo-x", 1, 1000, 0, 200), "limite_do_provedor", 0.00015)
    # Turno sem IA (passagem de entrada) não puxa a latência média para baixo.
    registrar_turno(conexao, LEAD_METRICAS, Consumo(), "passou", None)
    passar_para_corretora(conexao, LEAD_METRICAS, "special_case")

    linha = metricas_de(conexao)
    assert (linha["turnos"], linha["chamadas_ia"], linha["tokens_entrada"], linha["tokens_saida"]) == (3, 3, 4000, 100)
    assert float(linha["custo_estimado"]) == pytest.approx(0.00066)
    assert linha["latencia_media_ms"] == 400
    assert linha["motivo_passagem"] == "special_case"

    ferramentas, data = conexao.execute(
        "SELECT ferramentas, criado_em FROM turnos WHERE resultado = 'respondeu'"
    ).fetchone()
    assert ferramentas == ["consultar_regioes"] and data is not None


def test_sem_precos_o_custo_da_conversa_e_nulo(conexao):
    conversa_com(conexao, ("lead", sp(14, 10)))
    registrar_turno(conexao, LEAD_METRICAS, Consumo("modelo-x", 1, 1000, 50, 300), "respondeu", None)

    assert metricas_de(conexao)["custo_estimado"] is None


def test_resultado_fora_da_lista_e_recusado(conexao):
    conversa_com(conexao, ("lead", sp(14, 10)))
    with pytest.raises(psycopg.errors.CheckViolation), conexao.transaction():
        registrar_turno(conexao, LEAD_METRICAS, Consumo(), "talvez", None)


def test_conversa_sem_turno_aparece_zerada(conexao):
    conversa_com(conexao, ("lead", sp(14, 10)))

    linha = metricas_de(conexao)
    assert (linha["turnos"], linha["tokens_entrada"], linha["latencia_media_ms"]) == (0, 0, None)
    # Ainda sem resposta: nulo, e não zero.
    assert linha["primeira_resposta"] is None and linha["segundos_ate_primeira_resposta"] is None


def test_primeira_resposta_dentro_do_horario(conexao):
    conversa_com(conexao, ("lead", sp(14, 10)), ("lead", sp(14, 10, 1)), ("agente", sp(14, 10, 2)), ("agente", sp(14, 11)))

    assert metricas_de(conexao)["segundos_ate_primeira_resposta"] == 120


def test_tempo_ate_a_primeira_resposta_conta_so_das_6h_as_21h(conexao):
    # 20h50 até 21h (600 s) mais 6h até 6h05 (300 s); a noite não conta. A
    # boas-vindas das 22h é automática e não é a 1ª resposta.
    conversa_com(conexao, ("lead", sp(14, 20, 50)), ("agente", sp(14, 22)), ("agente", sp(15, 6, 5)))

    linha = metricas_de(conexao)
    assert linha["primeira_resposta"] == sp(15, 6, 5)
    assert linha["segundos_ate_primeira_resposta"] == 900


def test_lead_da_madrugada_respondido_as_6h_conta_zero(conexao):
    conversa_com(conexao, ("lead", sp(14, 2)), ("agente", sp(14, 6)))

    assert metricas_de(conexao)["segundos_ate_primeira_resposta"] == 0


def test_resposta_da_corretora_de_noite_conta_e_reacao_nao(conexao):
    conversa_com(
        conexao,
        ("lead", sp(14, 20, 58)),
        ("corretora", sp(14, 21, 30), "reaction"),
        ("corretora", sp(14, 22)),
        ("agente", sp(15, 7)),
    )

    linha = metricas_de(conexao)
    assert linha["primeira_resposta"] == sp(14, 22)
    assert linha["segundos_ate_primeira_resposta"] == 120


def test_varios_dias_somam_so_as_janelas(conexao):
    # Sexta 20h até segunda 7h: 1 h + 15 h (sábado) + 15 h (domingo) + 1 h.
    conversa_com(conexao, ("lead", sp(11, 20)), ("agente", sp(14, 7)))

    assert metricas_de(conexao)["segundos_ate_primeira_resposta"] == 32 * 3600


# --- boas-vindas não é resposta (ADR 0007) ---------------------------------------------


def test_mensagem_da_noite_com_boas_vindas_continua_sem_resposta(conexao, exemplo):
    from app.prompts import BOAS_VINDAS

    msg = ler_evento(exemplo("inbound_texto"))
    noite = datetime(2026, 12, 17, 1, 30, tzinfo=timezone.utc)  # 22h30 em São Paulo
    salvar_mensagem(conexao, replace(msg, telefone="+5511900000001", wamid="a1", recebida_em=noite))
    registrar_envio(conexao, "+5511900000001", "a.bv", BOAS_VINDAS)
    salvar_mensagem(conexao, replace(msg, telefone="+5511900000001", wamid="a2", recebida_em=noite + timedelta(hours=1)))
    # Desligado, sem boas-vindas: entra, e sem a marca.
    salvar_mensagem(conexao, replace(msg, telefone="+5511900000002", wamid="b1", recebida_em=noite))

    status = aplicar_comando(conexao, Comando.STATUS, ALERTA, "w.status")

    assert [(p.telefone, p.desde, p.quantidade, p.ultima_wamid, p.boas_vindas) for p in status.pendentes] == [
        ("+5511900000001", noite, 2, "a2", True),
        ("+5511900000002", noite, 1, "b1", False),
    ]
    # Para o atendimento, a boas-vindas também não é resposta.
    assert situacao(conexao, "+5511900000001").respondida is False


def test_resposta_da_corretora_tira_da_lista_mesmo_depois_da_boas_vindas(conexao, exemplo):
    from app.prompts import BOAS_VINDAS

    msg = ler_evento(exemplo("inbound_texto"))
    salvar_mensagem(conexao, replace(msg, telefone="+5511900000001", wamid="a1"))
    registrar_envio(conexao, "+5511900000001", "a.bv", BOAS_VINDAS)
    salvar_mensagem(conexao, replace(ler_evento(exemplo("eco_texto")), telefone="+5511900000001", wamid="a.eco"))

    assert aplicar_comando(conexao, Comando.STATUS, ALERTA, "w.status").pendentes == ()


def test_resposta_de_verdade_depois_da_boas_vindas_tira_da_lista(conexao, exemplo):
    from app.prompts import BOAS_VINDAS

    msg = ler_evento(exemplo("inbound_texto"))
    salvar_mensagem(conexao, replace(msg, telefone="+5511900000001", wamid="a1"))
    registrar_envio(conexao, "+5511900000001", "a.bv", BOAS_VINDAS)
    registrar_envio(conexao, "+5511900000001", "a.resposta", "Bom dia! Tem sim 😊")

    assert aplicar_comando(conexao, Comando.STATUS, ALERTA, "w.status").pendentes == ()
    assert situacao(conexao, "+5511900000001").respondida is True


# --- retomada da manhã (ADR 0007) ------------------------------------------------------

HOJE = date(2026, 12, 17)


def test_retomada_da_manha_marca_uma_vez_por_dia_e_devolve_as_pendentes(conexao, exemplo):
    salvar_mensagem(conexao, replace(ler_evento(exemplo("inbound_texto")), telefone="+5511900000001", wamid="a1"))

    resultado, pendentes = marcar_retomada_da_manha(conexao, HOJE)
    assert (resultado, [p.ultima_wamid for p in pendentes]) == (Manha.MARCADA, ["a1"])
    assert marcar_retomada_da_manha(conexao, HOJE) == (Manha.JA_FEITA, ())
    # Um evento atrasado não volta o dia; o dia seguinte marca de novo.
    assert marcar_retomada_da_manha(conexao, HOJE - timedelta(days=1)) == (Manha.JA_FEITA, ())
    assert marcar_retomada_da_manha(conexao, HOJE + timedelta(days=1))[0] is Manha.MARCADA


def test_duas_retomadas_ao_mesmo_tempo_so_uma_marca(conexao):
    from concurrent.futures import ThreadPoolExecutor

    def marcar(_):
        with conectar(URL) as outra:
            return marcar_retomada_da_manha(outra, HOJE)[0]

    with ThreadPoolExecutor(4) as fila:
        resultados = list(fila.map(marcar, range(4)))

    assert sorted(resultados) == sorted([Manha.MARCADA] + [Manha.JA_FEITA] * 3)


def test_retomada_da_manha_desligada_nao_marca_o_dia(conexao):
    aplicar_comando(conexao, Comando.PARAR, ALERTA, "w1")
    assert marcar_retomada_da_manha(conexao, HOJE) == (Manha.DESLIGADO, ())

    aplicar_comando(conexao, Comando.LIGAR, ALERTA, "w2")  # sem o dia: fora do horário
    assert marcar_retomada_da_manha(conexao, HOJE)[0] is Manha.MARCADA


def test_retomada_da_manha_sem_a_linha_conta_como_desligada(conexao):
    conexao.execute("DELETE FROM controle_agente")
    assert marcar_retomada_da_manha(conexao, HOJE) == (Manha.DESLIGADO, ())


def test_ligar_no_horario_marca_a_manha_e_parar_e_status_nao(conexao):
    aplicar_comando(conexao, Comando.PARAR, ALERTA, "w1", HOJE)
    aplicar_comando(conexao, Comando.STATUS, ALERTA, "w2", HOJE)
    assert conexao.execute("SELECT retomada_da_manha FROM controle_agente").fetchone() == (None,)

    aplicar_comando(conexao, Comando.LIGAR, ALERTA, "w3", HOJE)
    assert marcar_retomada_da_manha(conexao, HOJE) == (Manha.JA_FEITA, ())


# --- respostas gravadas antes do envio (ADR 0009) ----------------------------------------


@pytest.fixture
def com_lead(conexao, exemplo):
    salvar_mensagem(conexao, replace(ler_evento(exemplo("inbound_texto")), wamid="lead.1", recebida_em=None))
    return conexao


def do_lead(conexao, exemplo, wamid, **campos):
    salvar_mensagem(conexao, replace(ler_evento(exemplo("inbound_texto")), wamid=wamid, recebida_em=None, **campos))


def envelhecer(conexao, segundos):
    """Como se tudo tivesse sido gravado `segundos` antes."""
    for tabela, coluna in (("respostas", "atualizada_em"), ("mensagens", "gravada_em"), ("mensagens", "recebida_em"),
                           ("controle_agente", "atualizado_em"), ("turnos", "criado_em")):
        conexao.execute(f"UPDATE {tabela} SET {coluna} = {coluna} - make_interval(secs => %s)", (segundos,))


def ao_mesmo_tempo(funcao):
    """Dois processos: duas conexões, soltas juntas por uma barreira."""
    barreira = threading.Barrier(2)

    def rodar(_):
        with conectar(URL) as outra:
            barreira.wait()
            return funcao(outra)

    with ThreadPoolExecutor(2) as processos:
        return list(processos.map(rodar, range(2)))


def test_resposta_aberta_enviada_e_fechada(com_lead):
    aberta = repositorio.abrir_resposta(com_lead, TELEFONE, "lead.1", "abertura", ["um", "dois"])
    assert repositorio.renovar_resposta(com_lead, aberta.id, 0) is True
    registrar_envio(com_lead, TELEFONE, "ag.1", "um", aberta.id, 0)
    envelhecer(com_lead, 61)

    (parada,) = repositorio.respostas_abertas(com_lead)
    assert parada.resposta == replace(aberta, enviados=1)
    assert 61 <= parada.parada_ha < 120
    assert (parada.estado, parada.agente_ligado, parada.mensagem_mais_nova, parada.corretora_falou) == ("agente", True, False, False)
    assert repositorio.abertura_aberta(com_lead, TELEFONE, "lead.1") is None
    achada, parada_ha = repositorio.abertura_aberta(com_lead, TELEFONE, "outra")
    assert achada.enviados == 1 and parada_ha >= 61

    assert repositorio.fechar_resposta(com_lead, aberta.id, 0, "concluida") is True
    assert repositorio.respostas_abertas(com_lead) == []
    assert repositorio.renovar_resposta(com_lead, aberta.id, 0) is None


def test_uma_resposta_por_mensagem_e_a_boas_vindas_a_parte(com_lead):
    abrir = lambda tipo: repositorio.abrir_resposta(com_lead, TELEFONE, "lead.1", tipo, ["oi"])
    primeira = abrir("resposta")

    assert abrir("abertura") is None
    assert abrir("passagem") is None and estado_da_conversa(com_lead, TELEFONE) == "agente"
    assert abrir("boas_vindas") is not None

    repositorio.fechar_resposta(com_lead, primeira.id, 0, "cancelada")
    assert abrir("resposta") is not None


def test_passagem_e_resposta_na_mesma_transacao(com_lead):
    detalhe = {"dia": "segunda-feira, 14/12"}
    aberta = repositorio.abrir_resposta(com_lead, TELEFONE, "lead.1", "passagem", ["ponte"], "visita_escolhida", detalhe)

    assert (aberta.motivo, aberta.detalhe) == ("visita_escolhida", detalhe)
    assert motivo_gravado(com_lead) == ("visita_escolhida", detalhe)
    repositorio.marcar_alerta(com_lead, aberta.id)
    envelhecer(com_lead, 61)
    (parada,) = repositorio.respostas_abertas(com_lead)
    assert parada.resposta.alerta_enviado and parada.estado == "corretora" and parada.resposta.detalhe == detalhe


def test_passagem_com_a_corretora_ja_no_comando_nao_grava_resposta(com_lead):
    passar_para_corretora(com_lead, TELEFONE, "irritado")

    assert repositorio.abrir_resposta(com_lead, TELEFONE, "lead.1", "passagem", ["ponte"], "mei") is None
    assert contar(com_lead, "respostas") == 0


def test_dois_processos_ao_mesmo_tempo_so_um_reserva_a_resposta(com_lead):
    aberta = repositorio.abrir_resposta(com_lead, TELEFONE, "lead.1", "abertura", ["um", "dois"])
    assert repositorio.reservar_resposta(com_lead, aberta.id, 0, 60) is False  # ainda andando
    envelhecer(com_lead, 61)

    ganhou = ao_mesmo_tempo(lambda c: repositorio.reservar_resposta(c, aberta.id, 0, 60))

    assert sorted(ganhou) == [False, True]
    # O dono antigo não manda nem fecha mais nada.
    assert repositorio.renovar_resposta(com_lead, aberta.id, 0) is None
    assert repositorio.fechar_resposta(com_lead, aberta.id, 0, "cancelada") is False
    assert repositorio.renovar_resposta(com_lead, aberta.id, 1) is True


def test_dois_processos_ao_mesmo_tempo_so_um_abre_e_so_um_reprocessa(com_lead):
    abertas = ao_mesmo_tempo(lambda c: repositorio.abrir_resposta(c, TELEFONE, "lead.1", "resposta", ["oi"]))
    assert sum(a is not None for a in abertas) == 1

    assert sorted(ao_mesmo_tempo(lambda c: repositorio.reservar_mensagem(c, "lead.1"))) == [False, True]


def sem_processamento(conexao):
    return [m.wamid for m in repositorio.mensagens_sem_processamento(conexao, 2, 23)]


def test_mensagem_sem_processamento_e_achada_depois_de_2_minutos(com_lead):
    assert sem_processamento(com_lead) == []
    envelhecer(com_lead, 121)
    assert sem_processamento(com_lead) == ["lead.1"]


@pytest.mark.parametrize(
    "rastro",
    ["turno", "turno_antigo", "resposta", "boas_vindas", "agente", "reprocessada", "corretora", "desligado", "religado", "23h", "reacao"],
)
def test_mensagem_com_rastro_ou_fora_das_travas_fica_de_fora(com_lead, rastro):
    if rastro == "turno":
        registrar_turno(com_lead, TELEFONE, Consumo(), "limite_do_provedor", None, "lead.1")
    elif rastro == "turno_antigo":
        registrar_turno(com_lead, TELEFONE, Consumo(), "limite_do_provedor", None)
    elif rastro in ("resposta", "boas_vindas"):
        repositorio.abrir_resposta(com_lead, TELEFONE, "lead.1", rastro, ["oi"])
    elif rastro == "agente":
        registrar_envio(com_lead, TELEFONE, "ag.1", "Oi")
    elif rastro == "reprocessada":
        repositorio.reservar_mensagem(com_lead, "lead.1")
    elif rastro == "corretora":
        passar_para_corretora(com_lead, TELEFONE, "irritado")
    elif rastro == "reacao":
        com_lead.execute("UPDATE mensagens SET tipo = 'reaction'")
    envelhecer(com_lead, 23 * 3600 if rastro == "23h" else 121)
    if rastro == "desligado":
        com_lead.execute("UPDATE controle_agente SET agente_ligado = false")
    elif rastro == "religado":
        com_lead.execute("UPDATE controle_agente SET atualizado_em = now()")

    assert sem_processamento(com_lead) == []


def test_turno_de_outra_mensagem_nao_conta(com_lead, exemplo):
    do_lead(com_lead, exemplo, "lead.2")
    registrar_turno(com_lead, TELEFONE, Consumo(), "descartado", None, "lead.1")
    envelhecer(com_lead, 121)

    assert sem_processamento(com_lead) == ["lead.2"]


def test_resto_da_abertura_nao_responde_a_mensagem_mais_nova(com_lead, exemplo):
    aberta = repositorio.abrir_resposta(com_lead, TELEFONE, "lead.1", "abertura", ["um", "dois"])
    registrar_envio(com_lead, TELEFONE, "ag.1", "um", aberta.id, 0)
    do_lead(com_lead, exemplo, "lead.2")
    registrar_envio(com_lead, TELEFONE, "ag.2", "dois", aberta.id, 1)

    assert situacao(com_lead, TELEFONE).respondida is False
    assert [r.origem for r in ultimas_mensagens(com_lead, TELEFONE, 9)] == [None, "lead.1", None, "lead.1"]
    assert [p.ultima_wamid for p in repositorio.conversas_sem_resposta(com_lead)] == ["lead.2"]
    envelhecer(com_lead, 121)
    assert sem_processamento(com_lead) == ["lead.2"]


def test_schema_atualiza_um_banco_de_antes_das_respostas(com_lead):
    com_lead.execute("DROP TABLE respostas CASCADE")
    com_lead.execute(
        "ALTER TABLE mensagens DROP COLUMN resposta_id, DROP COLUMN gravada_em, DROP COLUMN reprocessada_em"
    )
    com_lead.execute("ALTER TABLE turnos DROP COLUMN mensagem_wamid")

    aplicar_schema(com_lead)
    aplicar_schema(com_lead)

    assert contar(com_lead, "mensagens") == 1
    assert repositorio.abrir_resposta(com_lead, TELEFONE, "lead.1", "resposta", ["oi"]) is not None


# --- andamento da conversa ------------------------------------------------------------------

CHEIO = Andamento(
    etapa="v_plantao",
    etapa_anterior="caminho",
    explicacao_enviada=True,
    quer="visita",
    periodo="manha",
    dia=date(2027, 1, 4),
    dia_pedido=True,
    horarios_oferecidos=("9h", "11h"),
    horario="9h",
    plantoes_oferecidos=("Guarapiranga", "Guido Caloi"),
    plantao="Guarapiranga",
    plantoes_recusados=("Interlagos",),
    preferencia="17h",
    recusou_analise=True,
    recusou_visita=True,
    convidou_visita=True,
    perguntas_valor=1,
    audios=1,
    sem_avanco=1,
    adiamentos=2,
    desistencias=1,
    perguntas_abertas=("pergunta_valor",),
    duvidas=("aceita cachorro?",),
)


def test_conversa_sem_andamento_esta_no_inicio(com_lead):
    assert repositorio.ler_andamento(com_lead, TELEFONE) == Andamento()


def test_andamento_so_vale_com_o_primeiro_balao_enviado(com_lead):
    # Todos os campos preenchidos: coluna esquecida no SQL aparece aqui.
    assert all(getattr(CHEIO, campo) != getattr(Andamento(), campo) for campo in CAMPOS)
    aberta = repositorio.abrir_resposta(com_lead, TELEFONE, "lead.1", "resposta", ["um", "dois"], andamento=CHEIO)
    assert repositorio.ler_andamento(com_lead, TELEFONE) == Andamento()

    registrar_envio(com_lead, TELEFONE, "ag.1", "um", aberta.id, 0)

    assert repositorio.ler_andamento(com_lead, TELEFONE) == CHEIO


def test_segundo_balao_nao_desfaz_um_andamento_mais_novo(com_lead, exemplo):
    aberta = repositorio.abrir_resposta(com_lead, TELEFONE, "lead.1", "abertura", ["um", "dois"], andamento=CHEIO)
    registrar_envio(com_lead, TELEFONE, "ag.1", "um", aberta.id, 0)
    do_lead(com_lead, exemplo, "lead.2")
    nova = repositorio.abrir_resposta(
        com_lead, TELEFONE, "lead.2", "resposta", ["três"], andamento=Andamento(etapa="renda")
    )
    registrar_envio(com_lead, TELEFONE, "ag.2", "três", nova.id, 0)

    registrar_envio(com_lead, TELEFONE, "ag.3", "dois", aberta.id, 1)

    assert repositorio.ler_andamento(com_lead, TELEFONE).etapa == "renda"


def test_resposta_cancelada_sem_balao_nao_muda_o_andamento(com_lead):
    aberta = repositorio.abrir_resposta(com_lead, TELEFONE, "lead.1", "resposta", ["um"], andamento=CHEIO)
    repositorio.fechar_resposta(com_lead, aberta.id, 0, repositorio.CANCELADA)

    assert repositorio.ler_andamento(com_lead, TELEFONE) == Andamento()


def test_passagem_faz_o_andamento_valer_na_hora(com_lead):
    repositorio.abrir_resposta(com_lead, TELEFONE, "lead.1", "passagem", ["ponte"], "mei", None, CHEIO)

    assert repositorio.ler_andamento(com_lead, TELEFONE) == CHEIO


@pytest.mark.parametrize("etapa", ETAPAS)
def test_banco_aceita_toda_etapa_do_codigo(com_lead, etapa):
    repositorio.abrir_resposta(com_lead, TELEFONE, "lead.1", "passagem", ["p"], "mei", None, Andamento(etapa=etapa))
    assert repositorio.ler_andamento(com_lead, TELEFONE).etapa == etapa


def test_ficha_guarda_o_vinculo_de_quem_compra_junto(com_lead):
    assert atualizar_lead(com_lead, TELEFONE, {"vinculo_outra_pessoa": "autonomo"}) == ["vinculo_outra_pessoa"]


def test_schema_atualiza_um_banco_de_antes_do_andamento(com_lead):
    com_lead.execute("DROP TABLE andamentos")
    com_lead.execute("ALTER TABLE respostas DROP COLUMN andamento")
    com_lead.execute("ALTER TABLE leads DROP COLUMN vinculo_outra_pessoa")
    com_lead.execute("ALTER TABLE turnos DROP COLUMN sinais")
    com_lead.execute("ALTER TABLE mensagens DROP COLUMN ia_pendente_desde")

    aplicar_schema(com_lead)
    aplicar_schema(com_lead)

    aberta = repositorio.abrir_resposta(com_lead, TELEFONE, "lead.1", "resposta", ["um"], andamento=CHEIO)
    registrar_envio(com_lead, TELEFONE, "ag.1", "um", aberta.id, 0)
    assert repositorio.ler_andamento(com_lead, TELEFONE) == CHEIO


def test_abertura_cortada_por_um_deploy_termina_no_processo_novo(com_lead, monkeypatch):
    """O teste real: 2 dos 4 balões saíram, e dois processos novos varrem ao mesmo tempo."""
    dia = datetime(2026, 12, 28, 10, tzinfo=timezone(timedelta(hours=-3)))
    monkeypatch.setenv("DATABASE_URL", URL)
    monkeypatch.setenv("AGENTE_MODO", "teste")
    monkeypatch.setenv("NUMEROS_LIBERADOS", "+5511999998888")
    monkeypatch.setattr(retomada, "pode_responder", lambda telefone, config: True)
    monkeypatch.setattr(retomada, "within_service_hours", lambda momento: True)
    enviados = []

    async def enviar(para, texto):
        if len(enviados) == 2 and not enviar.novo:
            raise asyncio.CancelledError
        enviados.append(texto)
        await asyncio.sleep(0.02)
        return f"ag.{len(enviados)}"

    enviar.novo = False
    mensagem = Mensagem("lead.1", TELEFONE, "lead", "text", "Oi", None, None, None)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(atendimento.processar(mensagem, espera=0, enviar=enviar, agora=lambda: dia))
    assert len(enviados) == 2 and contar(com_lead, "turnos") == 0

    envelhecer(com_lead, 61)
    enviar.novo = True

    async def dois_processos():
        agora = lambda: datetime.now(timezone.utc)
        await asyncio.gather(*(retomada.varrer(enviar=enviar, agora=agora) for _ in range(2)))

    asyncio.run(dois_processos())

    baloes, situacao_final, vezes = com_lead.execute("SELECT baloes, situacao, retomadas FROM respostas").fetchone()
    assert enviados == baloes and len(baloes) == 4
    assert (situacao_final, vezes) == ("concluida", 1)
