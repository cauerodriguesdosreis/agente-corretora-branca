"""Planilhas do Google como fonte dos dados das ferramentas, sem rede (ADR 0008)."""

import json

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app import fonte_dados, planilhas
from app.ferramentas import consultar_documentos, consultar_horarios_plantao
from app.main import app
from tests.test_webhook import AMBIENTE_COMPLETO


def tabela_do_csv(nome):
    """A tabela que o Google devolveria para o CSV de hoje: lista de linhas, tudo texto."""
    import csv

    with (fonte_dados.PASTA_DADOS / nome).open(encoding="utf-8", newline="") as arquivo:
        return [linha for linha in csv.reader(arquivo)]


def planilha_valida():
    return {nome: tabela_do_csv(nome) for nome in fonte_dados.COLUNAS}


class GoogleFalso:
    """Faz o papel de planilhas.baixar: devolve o que o teste mandou e conta as idas."""

    def __init__(self, tabelas=None, falhas=None):
        self.tabelas = planilha_valida() if tabelas is None else tabelas
        self.falhas = falhas or {}
        self.idas = 0

    def __call__(self, config):
        self.idas += 1
        return dict(self.tabelas), dict(self.falhas)


@pytest.fixture
def relogio(monkeypatch):
    momento = [1000.0]
    monkeypatch.setattr(fonte_dados, "_agora", lambda: momento[0])
    return momento


@pytest.fixture
def google(monkeypatch, relogio):
    monkeypatch.setenv("PLANILHAS_ATIVAS", "true")
    monkeypatch.setattr(planilhas, "ler_credencial", lambda: "credencial")
    falso = GoogleFalso()
    monkeypatch.setattr(planilhas, "baixar", falso)
    fonte_dados.limpar_cache()
    yield falso
    fonte_dados.limpar_cache()


def documentos(tabela_extra):
    """A aba Documentos de hoje com linhas a mais."""
    return tabela_do_csv("documentos.csv") + tabela_extra


# --- validação -----------------------------------------------------------------


def test_planilha_valida_vira_a_fonte(google):
    google.tabelas["documentos.csv"] = documentos([["CLT", "Documento novo da planilha", "sim", ""]])

    assert consultar_documentos("CLT")["lista"].endswith("Documento novo da planilha")
    assert google.idas == 1


def test_coluna_a_mais_e_ignorada(google):
    agenda = tabela_do_csv("agenda_plantao.csv")
    google.tabelas["agenda_plantao.csv"] = [linha + ["texto interno da corretora"] for linha in agenda]
    google.tabelas["agenda_plantao.csv"][0][-1] = "observacao"

    linhas = fonte_dados.carregar_dados()["agenda_plantao.csv"]

    assert "observacao" not in linhas[0]
    assert "texto interno" not in json.dumps(consultar_horarios_plantao("manha"))


def test_celulas_vazias_do_fim_da_linha_e_linha_em_branco(google):
    # O Google corta as células vazias do fim e manda linhas em branco como [].
    google.tabelas["documentos.csv"] = documentos([[], ["Autonomo", "Documento sem observação"]])

    assert consultar_documentos("Autonomo")["lista"].endswith("Documento sem observação")


def test_coluna_faltando_invalida_so_aquele_conjunto(google, capsys):
    google.tabelas["regioes.csv"] = [["regiao", "zona_sp"], ["Bairro da planilha", "Zona Sul"]]
    google.tabelas["documentos.csv"] = documentos([["CLT", "Documento novo da planilha", "sim", ""]])

    dados = fonte_dados.carregar_dados()

    assert dados["regioes.csv"] == fonte_dados.carregar_csvs()["regioes.csv"]
    assert dados["documentos.csv"][-1]["documento"] == "Documento novo da planilha"
    assert "regioes.csv não atualizado (regioes.csv sem a(s) coluna(s): dormitorios_disponiveis" in capsys.readouterr().out


@pytest.mark.parametrize(
    "nome, linha",
    [
        ("documentos.csv", ["Aposentado", "Holerite secreto", "sim", ""]),
        ("agenda_plantao.csv", ["Terca", "9h às 12h", "", "", "Interlagos", "sim"]),
    ],
)
def test_valor_fora_da_lista_invalida_o_conjunto_sem_ir_ao_log(google, capsys, nome, linha):
    google.tabelas[nome] = tabela_do_csv(nome) + [linha]

    assert fonte_dados.carregar_dados()[nome] == fonte_dados.carregar_csvs()[nome]
    log = capsys.readouterr().out
    assert f"{nome} não atualizado" in log
    assert linha[0] not in log and linha[1] not in log


def test_plantao_sem_endereco_volta_agenda_e_enderecos(google, capsys):
    agenda = tabela_do_csv("agenda_plantao.csv")
    agenda[1][4] = "Guarapiranga e Plantão Novo"
    google.tabelas["agenda_plantao.csv"] = agenda
    google.tabelas["enderecos_plantao.csv"] = tabela_do_csv("enderecos_plantao.csv") + [["Outro", "Rua A, 1"]]

    dados = fonte_dados.carregar_dados()

    csvs = fonte_dados.carregar_csvs()
    assert dados["agenda_plantao.csv"] == csvs["agenda_plantao.csv"]
    assert dados["enderecos_plantao.csv"] == csvs["enderecos_plantao.csv"]
    log = capsys.readouterr().out
    assert "plantão da agenda sem endereço" in log
    assert "Plantão Novo" not in log


# --- cache e falhas ---------------------------------------------------------------


def test_cache_de_10_minutos(google, relogio):
    fonte_dados.carregar_dados()
    relogio[0] += 599
    fonte_dados.carregar_dados()
    assert google.idas == 1

    relogio[0] += 1
    fonte_dados.carregar_dados()
    assert google.idas == 2


def test_google_fora_do_ar_sem_cache_usa_os_csvs(google, capsys):
    google.tabelas = {}
    google.falhas = dict.fromkeys(fonte_dados.COLUNAS, "ConnectTimeout")

    assert fonte_dados.carregar_dados() == fonte_dados.carregar_csvs()
    assert "regioes.csv não atualizado (ConnectTimeout)" in capsys.readouterr().out


def test_google_fora_do_ar_com_cache_usa_a_ultima_versao_boa(google, relogio):
    google.tabelas["documentos.csv"] = documentos([["CLT", "Documento novo da planilha", "sim", ""]])
    boa = fonte_dados.carregar_dados()

    google.tabelas = {}
    google.falhas = dict.fromkeys(fonte_dados.COLUNAS, "ConnectTimeout")
    relogio[0] += 600

    assert fonte_dados.carregar_dados() == boa
    # Tenta de novo em 1 minuto, e não a cada resposta nem só daqui a 10.
    relogio[0] += 59
    fonte_dados.carregar_dados()
    assert google.idas == 2
    relogio[0] += 1
    fonte_dados.carregar_dados()
    assert google.idas == 3


def test_erro_inesperado_na_leitura_nao_cala_o_agente(google, monkeypatch, capsys):
    def quebra(config):
        raise KeyError("conteúdo da planilha")

    monkeypatch.setattr(planilhas, "baixar", quebra)

    assert fonte_dados.carregar_dados() == fonte_dados.carregar_csvs()
    log = capsys.readouterr().out
    assert "leitura falhou (KeyError)" in log
    assert "conteúdo" not in log


def test_planilhas_desligadas_nunca_vao_ao_google(google, monkeypatch):
    monkeypatch.setenv("PLANILHAS_ATIVAS", "false")

    assert fonte_dados.carregar_dados() == fonte_dados.carregar_csvs()
    assert google.idas == 0


def test_sem_planilhas_ativas_vale_false(monkeypatch):
    monkeypatch.delenv("PLANILHAS_ATIVAS", raising=False)
    assert planilhas.ler_configuracao() is None


# --- credencial e subida ---------------------------------------------------------


@pytest.fixture(scope="module")
def credencial_json():
    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = chave.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    return json.dumps(
        {
            "type": "service_account",
            "project_id": "projeto-ficticio",
            "private_key_id": "id-ficticio",
            "private_key": pem,
            "client_email": "agente@projeto-ficticio.iam.gserviceaccount.com",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    )


def test_credencial_valida_so_leitura_e_fora_do_repr(credencial_json):
    config = planilhas.ler_configuracao({"PLANILHAS_ATIVAS": "true", "GOOGLE_SERVICE_ACCOUNT_JSON": credencial_json})

    assert config.credencial.scopes == ["https://www.googleapis.com/auth/spreadsheets.readonly"]
    assert "PRIVATE KEY" not in repr(config)
    assert list(config.planilhas) == [padrao for padrao, _ in planilhas.PLANILHAS.values()]


def test_ids_vem_das_variaveis(credencial_json):
    config = planilhas.ler_configuracao(
        {"PLANILHAS_ATIVAS": "TRUE", "GOOGLE_SERVICE_ACCOUNT_JSON": credencial_json, "PLANILHA_DOCUMENTOS_ID": "outra"}
    )
    assert config.planilhas["outra"] == {"documentos.csv": "Documentos"}


@pytest.fixture
def subida(monkeypatch):
    for nome, valor in AMBIENTE_COMPLETO.items():
        monkeypatch.setenv(nome, valor)
    fonte_dados.limpar_cache()
    yield monkeypatch
    fonte_dados.limpar_cache()


@pytest.mark.parametrize(
    "variavel, valores",
    [
        ("GOOGLE_SERVICE_ACCOUNT_JSON", {"PLANILHAS_ATIVAS": "true"}),
        ("GOOGLE_SERVICE_ACCOUNT_JSON", {"PLANILHAS_ATIVAS": "true", "GOOGLE_SERVICE_ACCOUNT_JSON": "{não é json"}),
        ("GOOGLE_SERVICE_ACCOUNT_JSON", {"PLANILHAS_ATIVAS": "true", "GOOGLE_SERVICE_ACCOUNT_JSON": '{"type": "x"}'}),
        ("PLANILHAS_ATIVAS", {"PLANILHAS_ATIVAS": "sim"}),
    ],
)
def test_servidor_nao_sobe_com_planilhas_mal_configuradas(subida, capsys, variavel, valores):
    subida.delenv("GOOGLE_SERVICE_ACCOUNT_JSON", raising=False)
    for nome, valor in valores.items():
        subida.setenv(nome, valor)
    with pytest.raises(RuntimeError, match=variavel):
        with TestClient(app):
            pass
    assert "não é json" not in capsys.readouterr().out


def test_servidor_sobe_com_planilhas_desligadas_e_credencial_ruim(subida):
    subida.setenv("PLANILHAS_ATIVAS", "false")
    subida.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", "{não é json")
    with TestClient(app) as cliente:
        assert cliente.get("/health").status_code == 200


def test_google_fora_do_ar_na_subida_nao_derruba(subida, credencial_json):
    subida.setenv("PLANILHAS_ATIVAS", "true")
    subida.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", credencial_json)
    subida.setattr(planilhas, "baixar", GoogleFalso({}, dict.fromkeys(fonte_dados.COLUNAS, "ConnectError")))
    with TestClient(app) as cliente:
        assert cliente.get("/health").status_code == 200
    assert fonte_dados.carregar_dados() == fonte_dados.carregar_csvs()


# --- planilhas.baixar, com o HTTP trocado ----------------------------------------


class CredencialFalsa:
    def __init__(self, erro=None):
        self.erro = erro
        self.token = None

    def refresh(self, pedido):
        if self.erro:
            raise self.erro
        self.token = "token-falso"


def configuracao(credencial=None):
    return planilhas.ConfiguracaoPlanilhas(
        credencial=credencial or CredencialFalsa(),
        planilhas={padrao: abas for padrao, abas in planilhas.PLANILHAS.values()},
    )


def cliente(responder):
    pedidos = []

    def tratar(pedido):
        pedidos.append(pedido)
        return responder(pedido)

    http = httpx.Client(transport=httpx.MockTransport(tratar))
    http.pedidos = pedidos
    return http


def resposta_com(pedido):
    faixas = [{"range": r, "values": [["cabecalho"], [r]]} for r in pedido.url.params.get_list("ranges")]
    return httpx.Response(200, json={"valueRanges": faixas})


def test_baixar_le_as_abas_com_o_token_e_so_leitura():
    http = cliente(resposta_com)

    tabelas, falhas = planilhas.baixar(configuracao(), http)

    assert falhas == {}
    assert tabelas["agenda_plantao.csv"] == [["cabecalho"], ["'Agenda'"]]
    assert tabelas["enderecos_plantao.csv"] == [["cabecalho"], ["'Endereços'"]]
    assert len(http.pedidos) == 3  # uma ida por planilha
    assert all(p.method == "GET" and p.headers["Authorization"] == "Bearer token-falso" for p in http.pedidos)


def test_baixar_aba_vazia_vira_tabela_vazia():
    http = cliente(lambda p: httpx.Response(200, json={"valueRanges": [{"range": r} for r in p.url.params.get_list("ranges")]}))
    tabelas, _ = planilhas.baixar(configuracao(), http)
    assert tabelas["regioes.csv"] == []


def test_baixar_erro_http_falha_so_aquela_planilha():
    def responder(pedido):
        if "1MtwKKyjh3" in str(pedido.url):
            return httpx.Response(403, json={"error": {"message": "sem permissão para a planilha"}})
        return resposta_com(pedido)

    tabelas, falhas = planilhas.baixar(configuracao(), cliente(responder))

    assert falhas == {"documentos.csv": "HTTP 403"}
    assert set(tabelas) == {"regioes.csv", "agenda_plantao.csv", "enderecos_plantao.csv"}


def test_baixar_fora_do_ar_nao_insiste_nas_outras():
    def responder(pedido):
        raise httpx.ConnectTimeout("sem rede")

    http = cliente(responder)
    tabelas, falhas = planilhas.baixar(configuracao(), http)

    assert tabelas == {}
    assert set(falhas.values()) == {"ConnectTimeout"} and len(falhas) == 4
    assert len(http.pedidos) == 1


def test_baixar_sem_token_nao_chama_a_api():
    from google.auth.exceptions import RefreshError

    http = cliente(resposta_com)
    _, falhas = planilhas.baixar(configuracao(CredencialFalsa(RefreshError("invalid_grant: chave"))), http)

    assert set(falhas.values()) == {"sem acesso ao Google: RefreshError"}
    assert http.pedidos == []


# --- scripts/comparar_planilhas.py ------------------------------------------------


def test_comparar_mostra_so_o_que_difere():
    from scripts.comparar_planilhas import comparar

    csv = fonte_dados.carregar_csvs()["documentos.csv"]
    planilha = [dict(linha) for linha in csv]
    planilha[1]["documento"] = "Carteira de Trabalho"
    planilha.append({"tipo_renda": "CLT", "documento": "Novo", "obrigatorio": "", "observacao": ""})

    assert comparar("documentos.csv", csv, csv) == []
    assert comparar("documentos.csv", csv, planilha) == [
        "documentos.csv: só no CSV, linha 3: CLT | Carteira de Trabalho Digital | sim | ",
        "documentos.csv: só na planilha, linha 3: CLT | Carteira de Trabalho | sim | ",
        "documentos.csv: só na planilha, linha 17: CLT | Novo |  | ",
    ]
