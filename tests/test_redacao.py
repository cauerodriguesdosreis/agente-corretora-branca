"""O texto que a IA escreve (app/redacao.py), com a IA falsa."""

from datetime import date

import pytest

from app.dados import Agenda
from app.fonte_dados import carregar_csvs
from app.llm import LimiteDoProvedor, RespostaIncompleta
from app.prompts import ARQUIVO_FATOS, ARQUIVO_LEITURA, ARQUIVO_RESPOSTA, ARQUIVO_REVISAO, fatos
from app.redacao import Escrita, RascunhoReprovado, dados_do_turno, escrever
from tests.ia_falsa import IAFalsa

AGENDA = Agenda(carregar_csvs(), date(2027, 1, 5))


def rascunho(texto, sem_dado=False):
    return {"texto": texto, "sem_dado": sem_dado}


def rodar(ia, assuntos=("outro_assunto",), ficha=None, mensagens=("tem piscina?",)):
    return escrever(ia, mensagens, "O que fica melhor pra você?", assuntos, dados_do_turno(assuntos, ficha or {}, AGENDA))


def test_texto_bom_sai_depois_da_revisao():
    ia = IAFalsa(responder=[rascunho("Tem sim, lazer completo com piscina 😊")])
    assert rodar(ia) == Escrita(("Tem sim, lazer completo com piscina 😊",))
    assert ia.nomes == ["responder", "revisar"]


def test_sem_dado_e_sem_texto_nao_gasta_revisao():
    ia = IAFalsa(responder=[rascunho("", sem_dado=True)])
    assert rodar(ia) == Escrita((), sem_dado=True)
    assert ia.nomes == ["responder"]


@pytest.mark.parametrize(
    "ruim, regra",
    [
        ("Tem 45 metros quadrados.", "numero_fora_dos_dados"),
        # 100 é o número de um endereço; com o "%", não está nos dados.
        ("Pode ficar 100% tranquila.", "numero_fora_dos_dados"),
        ("O crédito vai ser aprovado sim.", "approval_promise"),
        ("... … !!", "texto_quebrado"),
        ("Qual o seu nome?", "resposta_vazia"),
        ("", "resposta_vazia"),
    ],
)
def test_reprovado_no_codigo_escreve_de_novo_e_depois_desiste(ruim, regra, capsys):
    bom = rascunho("Sem problema, no seu tempo.")
    ia = IAFalsa(responder=[rascunho(ruim), bom])
    assert rodar(ia).baloes == ("Sem problema, no seu tempo.",)
    assert "O rascunho anterior não pôde sair" in ia.pedidos[1][1]

    with pytest.raises(RascunhoReprovado) as erro:
        rodar(IAFalsa(responder=[rascunho(ruim)]))
    assert erro.value.regra == regra
    if ruim:
        assert ruim not in capsys.readouterr().out


@pytest.mark.parametrize("problema", ["credito", "valor", "prazo", "compromisso", "fora_dos_dados"])
def test_reprovado_na_revisao(problema):
    ia = IAFalsa(revisar=[{"problema": problema}, {"problema": "nenhum"}])
    assert rodar(ia).baloes and ia.nomes == ["responder", "revisar"] * 2
    with pytest.raises(RascunhoReprovado, match=problema):
        rodar(IAFalsa(revisar=[{"problema": problema}]))


@pytest.mark.parametrize("revisao", [None, "isto não é json", {"problema": "outra coisa"}, {}, RespostaIncompleta("length")])
def test_revisao_que_nao_da_para_ler_nao_libera(revisao):
    with pytest.raises(RascunhoReprovado, match="revisao_invalida"):
        rodar(IAFalsa(revisar=[revisao]))


@pytest.mark.parametrize("resposta", [None, "[]", {"texto": "oi"}, {"texto": "oi", "sem_dado": "sim"}, RespostaIncompleta("length")])
def test_redacao_fora_do_formato(resposta):
    with pytest.raises(RascunhoReprovado, match="sem_chamada_valida"):
        rodar(IAFalsa(responder=[resposta]))


def test_falha_do_provedor_sobe():
    with pytest.raises(LimiteDoProvedor):
        rodar(IAFalsa(responder=[LimiteDoProvedor("limite_de_requisicoes", 429, 2)]))
    with pytest.raises(LimiteDoProvedor):
        rodar(IAFalsa(revisar=[LimiteDoProvedor("limite_de_requisicoes", 429, 2)]))


def test_pergunta_e_parentese_saem_e_o_resto_vira_dois_baloes():
    texto = "Tem varanda sim (em algumas unidades). Quer visitar?\n\nPerto do metrô.\n\nE da estação."
    ia = IAFalsa(responder=[rascunho(texto)])
    assert rodar(ia).baloes == ("Tem varanda sim.", "Perto do metrô.\nE da estação.")


def test_parentese_do_endereco_fica():
    endereco = AGENDA.endereco("Guido Caloi")
    assert "(" in endereco
    assert rodar(IAFalsa(responder=[rascunho(f"Fica aqui: {endereco}.")])).baloes == (f"Fica aqui: {endereco}.",)


def test_dados_so_levam_documentos_se_ele_perguntou_e_do_tipo_dele():
    assert "holerites" not in dados_do_turno(("outro_assunto",), {}, AGENDA)
    sem_vinculo = dados_do_turno(("pergunta_documentos",), {}, AGENDA)
    assert "holerites" in sem_vinculo and "extratos" in sem_vinculo
    assert "holerites" not in dados_do_turno(("pergunta_documentos",), {"vinculo": "informal"}, AGENDA)


def test_dados_nao_levam_a_observacao_interna_da_planilha():
    internas = [r["observacao_interna"] for r in carregar_csvs()["regioes.csv"] if r["observacao_interna"]]
    dados = dados_do_turno(("outro_assunto",), {}, AGENDA)
    assert internas and not any(i in dados for i in internas)


def test_cpf_nao_chega_a_ia():
    ia = IAFalsa()
    rodar(ia, mensagens=("meu cpf é 529.982.247-25, serve?",))
    assert "529" not in ia.pedidos[0][1]


def test_prompts_da_ia_cabem_em_1500_palavras():
    arquivos = (ARQUIVO_LEITURA, ARQUIVO_RESPOSTA, ARQUIVO_REVISAO)
    assert sum(len(a.read_text(encoding="utf-8").split()) for a in arquivos) <= 1500


def test_fato_que_quebra_trava_derruba(monkeypatch, tmp_path):
    ruim = tmp_path / "fatos.md"
    ruim.write_text("- A entrega é em março de 2028.", encoding="utf-8")
    monkeypatch.setattr("app.prompts.ARQUIVO_FATOS", ruim)
    fatos.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="quebra a trava"):
            fatos()
    finally:
        fatos.cache_clear()
    assert ARQUIVO_FATOS.exists()
