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


def ler_linha(etapa, marcas):
    (frase,) = prova.ler_arquivo(f"{etapa} | {marcas} | oi")
    return frase


def test_frases_do_repositorio_sao_validas_e_cobrem_todo_sinal():
    frases = prova.ler_arquivo(FRASES.read_text(encoding="utf-8"))
    marcas = [x for f in frases for x in f.esperados]

    assert {x.sinal for x in marcas if x.tipo != "vai"} == set(SINAIS)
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
        "vinculo | vai:lugar_nenhum | segredo",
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
    "etapa, marcas, lidos, notas",
    [
        ("renda", "mei", [Sinal("mei")], ["ok"]),
        ("renda", "mei", [Sinal("mei", modo="nega")], ["faltou"]),
        ("renda", "nao:mei", [Sinal("mei", modo="passado")], ["ok"]),
        ("renda", "nao:mei", [Sinal("mei")], ["sobrou"]),
        # Passou por um sinal que ninguém marcou.
        ("renda", "adia", [Sinal("adia"), Sinal("irritacao")], ["ok", "sobrou"]),
        ("caminho", "nega:escolhe_analise", [Sinal("escolhe_analise", modo="nega")], ["ok"]),
        ("caminho", "nega:escolhe_analise", [], ["faltou"]),
        ("vinculo", "vinculo=clt", [Sinal("vinculo", "clt", "compra_junto")], ["faltou"]),
        ("vinculo", "vinculo@compra_junto=clt", [Sinal("vinculo", "clt", "compra_junto")], ["ok"]),
        ("renda", "regiao_atual=Grajaú", [Sinal("regiao_atual", "no grajau")], ["ok"]),
        ("v_horario", "horario=9h", [Sinal("horario", "11h")], ["faltou"]),
        ("v_horario", "horario=recusou", [Sinal("horario", "recusou")], ["ok"]),
        ("v_plantao", "nao:plantao", [Sinal("plantao", "Guarapiranga", modo="nega")], ["ok"]),
        ("vinculo", "nao:mei, vai:caminho", [Sinal("vinculo", "clt")], ["ok"]),
    ],
)
def test_correcao_dos_sinais(etapa, marcas, lidos, notas):
    assert [nota for _, nota in prova.corrigir(ler_linha(etapa, marcas).esperados, lidos)] == notas


@pytest.mark.parametrize(
    "etapa, marcas, lidos, passou_certo, etapa_certa, indevida",
    [
        ("renda", "mei", [Sinal("mei")], True, None, False),
        ("renda", "mei", [Sinal("composicao", "individual")], False, None, False),
        ("renda", "nao:mei", [Sinal("mei")], False, None, False),
        # Sinal errado que leva à mesma ação não é erro de ação.
        ("caminho", "nao:irritacao, adia", [Sinal("outro_assunto")], True, True, False),
        ("renda", "composicao=individual", [Sinal("vinculo", "clt")], True, False, False),
        ("vinculo", "nao:mei, vai:caminho", [Sinal("vinculo", "clt")], True, True, False),
        ("v_horario", "horario=9h", [Sinal("horario", "9h")], True, True, False),
        # A etapa é a mesma, mas o horário é outro.
        ("v_horario", "horario=9h", [Sinal("horario", "11h")], True, True, True),
        ("v_horario", "pergunta_valor", [Sinal("pergunta_valor"), Sinal("tanto_faz")], True, False, True),
        ("v_plantao", "plantao=Guarapiranga", [Sinal("plantao", "Guarapiranga")], True, None, False),
        ("v_plantao", "plantao=Guarapiranga", [Sinal("plantao", "Guido Caloi")], True, None, True),
        ("v_plantao", "nao:plantao", [Sinal("plantao", "Guarapiranga")], False, None, True),
        # Texto livre vem vazio do progresso, e mesmo assim conta como dito.
        ("v_horario", "horario=recusou, preferencia", [Sinal("horario", "recusou"), Sinal("preferencia")], True, None, False),
        ("v_periodo", "dia=sabado", [Sinal("preferencia")], False, None, False),
        # Leitura inválida: nada foi lido.
        ("renda", "nao:mei", [], False, False, False),
    ],
)
def test_acao(etapa, marcas, lidos, passou_certo, etapa_certa, indevida):
    feita = prova.acao(etapa, ler_linha(etapa, marcas).esperados, lidos)
    assert (feita.passou_certo, feita.etapa_certa, feita.escolha_indevida) == (passou_certo, etapa_certa, indevida)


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
    assert prova.main() == 1  # completa, mas sem nenhuma etapa para medir
    saida = capsys.readouterr().out

    assert pedidos == ["frase um", "frase dois", "frase tres"]
    assert "Frases: 3 de 3" in saida and "Decisão de passar: 3/3 = 100%" in saida
    assert "frase um" not in saida + (tmp_path / "frases.txt.progresso.jsonl").read_text(encoding="utf-8")

    monkeypatch.setenv("LLM_MODEL", "outro")  # resultado de outro modelo não vale
    prova.main()
    assert len(pedidos) == 6
