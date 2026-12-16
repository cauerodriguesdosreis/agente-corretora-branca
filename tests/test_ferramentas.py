"""Ferramentas da IA: o que cada consulta devolve e o que nunca devolve."""

import json
import shutil

import pytest

from app import ferramentas
from app.ferramentas import (
    FERRAMENTAS,
    consultar_documentos,
    consultar_horarios_plantao,
    consultar_regioes,
    executar,
)


@pytest.fixture
def pasta_dados(tmp_path, monkeypatch):
    """Cópia dos CSVs numa pasta temporária, para os testes de validação mexerem nela."""
    for nome in ferramentas.COLUNAS:
        shutil.copy(ferramentas.PASTA_DADOS / nome, tmp_path / nome)
    monkeypatch.setattr(ferramentas, "PASTA_DADOS", tmp_path)
    ferramentas.carregar_dados.cache_clear()
    yield tmp_path
    ferramentas.carregar_dados.cache_clear()


# --- consultar_regioes ------------------------------------------------------


def test_regioes_lista_as_cinco_ativas():
    nomes = [r["regiao"] for r in consultar_regioes()["regioes"]]
    assert nomes == ["Campo Limpo", "Avenida Guido Caloi", "Interlagos", "Santo Amaro", "Av. Giovanni Gronchi"]


def test_regioes_ambos_vira_em_algumas_unidades():
    interlagos = next(r for r in consultar_regioes()["regioes"] if r["regiao"] == "Interlagos")
    assert interlagos == {
        "regiao": "Interlagos",
        "zona_sp": "Zona Sul",
        "dormitorios_disponiveis": "1 e 2",
        "varanda": "em algumas unidades",
        "vaga_de_garagem": "em algumas unidades",
    }


def test_regioes_filtra_por_zona_sem_ligar_para_acento_e_caixa():
    assert len(consultar_regioes("zona sul")["regioes"]) == 5
    assert consultar_regioes("Zona Norte") == {"regioes": []}


def test_observacao_interna_nunca_sai():
    resultado = executar("consultar_regioes", "{}")
    assert "observacao_interna" not in resultado
    # Nem o conteúdo da anotação, por outro nome.
    for trecho in ("Jurubatuba", "Horto", "metrô", "shopping"):
        assert trecho not in resultado


def test_regiao_sem_lancamento_ativo_nao_aparece(pasta_dados):
    arquivo = pasta_dados / "regioes.csv"
    arquivo.write_text(
        arquivo.read_text(encoding="utf-8").replace("Interlagos,Zona Sul,1 e 2,sim", "Interlagos,Zona Sul,1 e 2,não"),
        encoding="utf-8",
    )
    nomes = [r["regiao"] for r in consultar_regioes()["regioes"]]
    assert "Interlagos" not in nomes
    assert len(nomes) == 4


# --- consultar_documentos ---------------------------------------------------


def test_documentos_clt():
    resultado = consultar_documentos("CLT")
    assert resultado["tipo_renda"] == "CLT"
    assert [d["documento"] for d in resultado["documentos"]] == [
        "RG/CPF ou CNH",
        "Carteira de Trabalho Digital",
        "Dois últimos holerites",
        "Extrato do FGTS",
        "Comprovante de endereço",
        "E-mail",
    ]
    fgts = resultado["documentos"][3]
    assert fgts == {"documento": "Extrato do FGTS", "obrigatorio": False, "observacao": "Se possuir"}


def test_documentos_autonomo_aceita_acento():
    resultado = consultar_documentos("autônomo")
    assert resultado["tipo_renda"] == "Autonomo"
    assert len(resultado["documentos"]) == 4
    assert all(d["obrigatorio"] for d in resultado["documentos"])


def test_documentos_tipo_invalido_vira_erro():
    assert "erro" in json.loads(executar("consultar_documentos", '{"tipo_renda": "Aposentado"}'))
    assert "erro" in json.loads(executar("consultar_documentos", "{}"))


# --- consultar_horarios_plantao ---------------------------------------------


def test_horarios_semana_toda():
    plantao = consultar_horarios_plantao()["plantao"]
    assert [p["dia_semana"] for p in plantao] == list(ferramentas.DIAS_SEMANA)
    assert plantao[0]["manha"] == "9h às 12h"
    assert plantao[0]["noite"] == "19h às 20h"
    assert plantao[0]["local_plantao"] == "Guarapiranga, Guido Caloi, Campo Limpo e Interlagos"


@pytest.mark.parametrize("dia", ["Sábado", "sabado", "SÁBADO"])
def test_horarios_de_um_dia(dia):
    (sabado,) = consultar_horarios_plantao(dia)["plantao"]
    assert sabado["manha"] == "9h às 12h"
    assert sabado["tarde"] == "Apenas combinando diretamente com a corretora"


def test_horarios_aceita_feira():
    (segunda,) = consultar_horarios_plantao("segunda-feira")["plantao"]
    assert segunda["dia_semana"] == "Segunda"


def test_horarios_so_ativos(pasta_dados):
    arquivo = pasta_dados / "agenda_plantao.csv"
    linhas = arquivo.read_text(encoding="utf-8").splitlines()
    linhas = [l.removesuffix(",sim") + ",não" if l.startswith("Domingo") else l for l in linhas]
    arquivo.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    dias = [p["dia_semana"] for p in consultar_horarios_plantao()["plantao"]]
    assert "Domingo" not in dias
    assert consultar_horarios_plantao("Domingo") == {"plantao": []}


# --- executar ---------------------------------------------------------------


def test_executar_devolve_json():
    assert json.loads(executar("consultar_documentos", '{"tipo_renda": "CLT"}'))["tipo_renda"] == "CLT"


@pytest.mark.parametrize("argumentos", [None, "", "null", "{}"])
def test_executar_sem_argumentos(argumentos):
    assert len(json.loads(executar("consultar_regioes", argumentos))["regioes"]) == 5


@pytest.mark.parametrize(
    "nome, argumentos",
    [
        ("apagar_tudo", "{}"),
        ("consultar_regioes", "{nao é json"),
        ("consultar_regioes", "[1, 2]"),
        ("consultar_regioes", '{"cidade": "Osasco"}'),
        ("consultar_regioes", '{"zona_sp": 5}'),
        ("consultar_horarios_plantao", '{"dia_semana": "feriado"}'),
    ],
)
def test_executar_nunca_levanta_excecao(nome, argumentos):
    assert set(json.loads(executar(nome, argumentos))) == {"erro"}


def test_schemas_batem_com_as_funcoes():
    nomes = [f["function"]["name"] for f in FERRAMENTAS]
    assert nomes == ["consultar_regioes", "consultar_documentos", "consultar_horarios_plantao"]
    for ferramenta in FERRAMENTAS:
        assert ferramenta["type"] == "function"
        assert ferramenta["function"]["description"]
        assert ferramenta["function"]["parameters"]["type"] == "object"


# --- carregar_dados (subida) ------------------------------------------------


def test_csv_ausente_derruba_a_subida(pasta_dados):
    (pasta_dados / "documentos.csv").unlink()
    with pytest.raises(FileNotFoundError):
        ferramentas.carregar_dados()


def test_csv_so_com_cabecalho_derruba_a_subida(pasta_dados):
    arquivo = pasta_dados / "regioes.csv"
    arquivo.write_text(arquivo.read_text(encoding="utf-8").splitlines()[0] + "\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="regioes.csv está vazio"):
        ferramentas.carregar_dados()


def test_csv_vazio_derruba_a_subida(pasta_dados):
    (pasta_dados / "agenda_plantao.csv").write_text("", encoding="utf-8")
    with pytest.raises(RuntimeError, match="agenda_plantao.csv"):
        ferramentas.carregar_dados()


def test_csv_sem_coluna_derruba_a_subida(pasta_dados):
    (pasta_dados / "documentos.csv").write_text("tipo_renda,documento\nCLT,RG\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="obrigatorio"):
        ferramentas.carregar_dados()
