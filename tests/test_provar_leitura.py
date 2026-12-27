"""Script da prova da leitura: formato do arquivo, contas e retomada. Sem IA."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.leitura import SINAIS, Sinal
from app.llm import LimiteDoProvedor
from app.regras import PASSAGENS
from scripts import provar_leitura as prova

FRASES = Path(prova.RAIZ, "evals", "leitura.txt")


def corrigir(etapa, marcas, *lidos):
    (frase,) = prova.ler_arquivo(f"{etapa} | {marcas} | oi")
    return prova.corrigir(etapa, frase.esperados, lidos)


def test_frases_do_repositorio_sao_validas_e_cobrem_todo_sinal():
    frases = prova.ler_arquivo(FRASES.read_text(encoding="utf-8"))
    marcas = [x for f in frases for x in f.esperados]

    assert {x.sinal for x in marcas} == set(SINAIS)
    # Nos de passar, também o caso em que não pode passar.
    assert {x.sinal for x in marcas if x.tipo == "nao"} >= set(PASSAGENS)


@pytest.mark.parametrize(
    "linha",
    [
        "renda | mei",
        "etapa_x | mei | segredo",
        "renda | sinal_x | segredo",
        "v_horario | horario | segredo",
        "v_horario | horario=17h | segredo",
        "renda | horario=9h | segredo",
        "vinculo | vinculo@vizinho=clt | segredo",
    ],
)
def test_formato_errado_diz_a_linha_e_nao_a_frase(linha):
    with pytest.raises(ValueError, match="^linha 2: ") as erro:
        prova.ler_arquivo(f"# comentário\n{linha}")
    assert "segredo" not in str(erro.value)


def test_mensagens_seguidas_e_barra_na_mensagem():
    (frase,) = prova.ler_arquivo("renda | mei | oi // sou mei | rs")
    assert frase.mensagens == ("oi", "sou mei | rs")


@pytest.mark.parametrize(
    "etapa, marcas, lidos, notas, indevida",
    [
        ("renda", "mei", [Sinal("mei")], ["ok"], False),
        ("renda", "mei", [Sinal("mei", modo="nega")], ["faltou"], False),
        ("renda", "nao:mei", [Sinal("mei", modo="passado")], ["ok"], False),
        ("renda", "nao:mei", [Sinal("mei")], ["sobrou"], False),
        # Passou por um sinal que ninguém marcou.
        ("renda", "adia", [Sinal("adia"), Sinal("irritacao")], ["ok", "sobrou"], False),
        ("caminho", "nega:escolhe_analise", [Sinal("escolhe_analise", modo="nega")], ["ok"], False),
        ("caminho", "nega:escolhe_analise", [], ["faltou"], False),
        ("vinculo", "vinculo=clt", [Sinal("vinculo", "clt", "compra_junto")], ["faltou"], False),
        ("vinculo", "vinculo@compra_junto=clt", [Sinal("vinculo", "clt", "compra_junto")], ["ok"], False),
        ("renda", "regiao_atual=Grajaú", [Sinal("regiao_atual", "no grajau")], ["ok"], False),
        ("v_horario", "horario=9h", [Sinal("horario", "11h")], ["faltou"], True),
        ("v_horario", "horario=recusou", [Sinal("horario", "recusou")], ["ok"], False),
        ("v_horario", "pergunta_valor", [Sinal("pergunta_valor"), Sinal("tanto_faz")], ["ok"], True),
        ("v_plantao", "nao:plantao", [Sinal("plantao", "Guarapiranga", modo="nega")], ["ok"], False),
        ("v_periodo", "aceita", [Sinal("aceita"), Sinal("tanto_faz")], ["ok"], False),
    ],
)
def test_correcao(etapa, marcas, lidos, notas, indevida):
    dadas, escolheu_por_ele = corrigir(etapa, marcas, *lidos)
    assert ([nota for _, nota in dadas], escolheu_por_ele) == (notas, indevida)


def test_detalhe_nao_leva_valor_escrito_pelo_lead():
    assert prova.resumo(Sinal("regiao_atual", "Rua Tal")) == "regiao_atual (afirma, lead)"
    assert prova.resumo(Sinal("horario", "9h")) == "horario=9h (afirma, lead)"


def test_para_no_limite_e_continua_de_onde_parou(tmp_path, monkeypatch, capsys):
    arquivo = tmp_path / "frases.txt"
    arquivo.write_text("renda | mei | frase um\nrenda | mei | frase dois\nrenda | mei | frase tres\n", encoding="utf-8")
    pedidos = []

    class IA:
        cota = 2

        def __init__(self, config):
            pass

        def chamar(self, mensagens, *_, **__):
            if len(pedidos) == IA.cota:
                raise LimiteDoProvedor("limite_de_requisicoes", 429, 2)
            pedidos.append(mensagens[-1]["content"].split("<mensagem>")[1].split("<")[0])
            sinal = {"sinal": "mei", "trecho": "frase", "de_quem": "lead", "modo": "afirma", "valor": ""}
            chamada = SimpleNamespace(function=SimpleNamespace(arguments=json.dumps({"sinais": [sinal]})))
            return SimpleNamespace(tool_calls=[chamada])

    monkeypatch.setattr(prova.llm, "ClienteChat", IA)
    monkeypatch.setattr(prova, "_carregar_env", lambda: None)
    for nome, valor in (("BASE_URL", "https://x.exemplo"), ("API_KEY", "chave"), ("MODEL", "modelo")):
        monkeypatch.setenv(f"LLM_{nome}", valor)
    monkeypatch.setattr(sys, "argv", ["provar_leitura.py", str(arquivo)])

    assert prova.main() == 1  # incompleta
    assert "Frases: 2 de 3" in capsys.readouterr().out
    IA.cota = 9
    assert prova.main() == 1  # completa, mas sem nenhum dos demais sinais
    saida = capsys.readouterr().out

    assert pedidos == ["frase um", "frase dois", "frase tres"]
    assert "Frases: 3 de 3" in saida and "3/3 = 100%" in saida
    assert "frase um" not in saida + (tmp_path / "frases.txt.progresso.jsonl").read_text(encoding="utf-8")

    monkeypatch.setenv("LLM_MODEL", "outro")  # resultado de outro modelo não vale
    prova.main()
    assert len(pedidos) == 6
