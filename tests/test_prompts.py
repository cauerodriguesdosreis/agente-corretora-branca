"""Prompt de sistema e mensagens-ponte carregados dos arquivos em app/prompts/."""

import pytest

from app.guardrails import HandoffReason
from app.agent import PERGUNTA_DO_PERIODO
from app.prompts import ARQUIVO_PONTES, ARQUIVO_ROTEIRO, ler_pontes, ler_roteiro, ponte, pontes, prompt_do_sistema, roteiro


def test_prompt_do_sistema_carrega_o_arquivo():
    texto = prompt_do_sistema()
    assert texto.startswith("# Quem você é")
    assert "Corretora Branca" in texto


def test_todo_motivo_tem_ponte():
    assert set(pontes()) == {m.value for m in HandoffReason}


def test_ponte_da_visita_preenche_dia_horario_e_local():
    detalhe = {"dia": "segunda-feira, 15/12", "horario": "11h", "local": "Interlagos"}

    assert ponte(HandoffReason.VISIT_CHOSEN, detalhe) == [
        "Maravilha! Anotei aqui: segunda-feira, 15/12, às 11h, no plantão de Interlagos 😊",
        "Vou passar pra Corretora Branca, e ela confirma com você por aqui.",
    ]


def test_ponte_do_sem_horario_preenche_a_preferencia():
    assert ponte(HandoffReason.NO_TIME_FITS, {"preferencia": "sábado de manhã"}) == [
        "Sem problema! Anotei aqui: sábado de manhã. A Corretora Branca vê a agenda e combina com você por aqui 😊"
    ]


def test_ponte_migrada_do_codigo():
    assert ponte(HandoffReason.SPECIAL_CASE) == [
        "Esse caso quem olha é a própria Corretora Branca, porque cada situação é diferente. Já vou avisar ela 😊"
    ]


def _arquivo_com(motivo, texto):
    """pontes.md de verdade com o bloco de um motivo trocado."""
    blocos = {m: "\n\n".join(b) for m, b in pontes().items()}
    blocos[motivo] = texto
    return "Explicação.\n\n" + "\n\n".join(f"# {m}\n\n{t}" for m, t in blocos.items())


def test_arquivo_de_verdade_passa_na_validacao():
    assert ler_pontes(ARQUIVO_PONTES.read_text(encoding="utf-8")) == pontes()


@pytest.mark.parametrize(
    "motivo, texto, erro",
    [
        ("irritado", "", "ponte vazia"),
        ("irritado", "Um\n\nDois\n\nTrês\n\nQuatro", "mais de 3"),
        ("irritado", "Anotei {dia}", "esperado"),
        ("visita_escolhida", "Anotei {dia}, às {horario}", "esperado"),
        ("visita_escolhida", "Anotei {dia, às {horario} em {local}", "chave sem par"),
        ("sem_horario", "Sem problema! Vou ver um horário", "esperado"),
        ("sem_horario", "Anotei {preferencia} às {horario}", "esperado"),
        ("human_request", "A parcela fica em 800 por mês", "installment_amount"),
    ],
)
def test_ponte_invalida_derruba_a_subida(motivo, texto, erro):
    with pytest.raises(RuntimeError, match=erro):
        ler_pontes(_arquivo_com(motivo, texto))


def test_motivo_faltando_ou_desconhecido_derruba_a_subida():
    sem_irritado = _arquivo_com("irritado", "x").replace("# irritado\n\nx", "")
    with pytest.raises(RuntimeError, match="falta ponte para: irritado"):
        ler_pontes(sem_irritado)
    with pytest.raises(RuntimeError, match="desconhecido: bravo"):
        ler_pontes(_arquivo_com("irritado", "Ok") + "\n\n# bravo\n\nOi")
    with pytest.raises(RuntimeError, match="repetido: irritado"):
        ler_pontes(_arquivo_com("irritado", "Ok") + "\n\n# irritado\n\nOi")


# --- roteiro.md ---------------------------------------------------------------


def _roteiro_com(nome, texto):
    """roteiro.md de verdade com um bloco trocado."""
    blocos = {n: "\n\n".join(b) for n, b in roteiro().items()}
    blocos[nome] = texto
    return "Explicação.\n\n" + "\n\n".join(f"# {n}\n\n{t}" for n, t in blocos.items())


def test_roteiro_de_verdade_passa_na_validacao():
    assert ler_roteiro(ARQUIVO_ROTEIRO.read_text(encoding="utf-8")) == roteiro()
    assert roteiro()["lancamento"] == ["Guido Caloi"]
    assert len(roteiro()["abertura"]) == 4
    assert roteiro()["explicacao"].count("{anuncio}") == 1


@pytest.mark.parametrize(
    "nome, texto, erro",
    [
        ("abertura", "", "bloco vazio"),
        ("abertura", "Olá {nome}!", "esperado"),
        ("abertura", "Olá {nome}, {saudacao}! {lancamento} {dia}", "esperado"),
        ("abertura", "Olá {nome, {saudacao} {lancamento}", "chave sem par"),
        ("explicacao", "Só texto", "esperado"),
        ("explicacao", "Texto com {anuncio} no meio", "sozinho num balão"),
        ("lancamento", "Guido\nCaloi", "numa linha"),
        ("lancamento", "Guido Caloi\n\nOutro", "numa linha"),
        ("anuncio", "Tem 10% de desconto", "discount"),
        ("abertura", "Olá {nome}, {saudacao}! A parcela fica em 800 por mês no {lancamento}", "installment_amount"),
        ("anuncio", "Um\n\nDois\n\nTrês\n\nQuatro\n\nCinco\n\nSeis\n\nSete", "mais de 6"),
    ],
)
def test_roteiro_invalido_derruba_a_subida(nome, texto, erro):
    with pytest.raises(RuntimeError, match=erro):
        ler_roteiro(_roteiro_com(nome, texto))


def test_bloco_do_roteiro_faltando_ou_desconhecido_derruba_a_subida():
    sem_anuncio = _roteiro_com("anuncio", "x").replace("# anuncio\n\nx", "")
    with pytest.raises(RuntimeError, match="falta o bloco: anuncio"):
        ler_roteiro(sem_anuncio)
    with pytest.raises(RuntimeError, match="desconhecido: fechamento"):
        ler_roteiro(_roteiro_com("anuncio", "Ok") + "\n\n# fechamento\n\nOi")
    with pytest.raises(RuntimeError, match="repetido: anuncio"):
        ler_roteiro(_roteiro_com("anuncio", "Ok") + "\n\n# anuncio\n\nOi")


@pytest.mark.parametrize(
    "regra_antiga",
    [
        "pergunte de qual anúncio veio",
        "substitui a pergunta 5",
        "no lugar da 5",
        "no lugar da pergunta 5",
        "Sua apresentação já é enviada",
        "o FGTS pode entrar como parte da entrada e a entrada pode ser parcelada",
    ],
)
def test_regra_antiga_nao_volta_ao_prompt(regra_antiga):
    # Roteiro da corretora (dez/2026): a explicação é fixa e todos passam pela pergunta 5.
    assert regra_antiga not in prompt_do_sistema()


def test_prompt_manda_chamar_explicar_programa_e_nao_perguntar_o_motivo():
    texto = prompt_do_sistema()
    assert "explicar_programa" in texto
    assert "Nunca pergunte o motivo" in texto
    assert "Todo lead que não pediu a visita passa pela pergunta 5" in texto



def test_disponivel_sem_lugar_e_sobre_o_lancamento_do_anuncio():
    # Antes, "ainda há apartamento disponível?" mandava consultar todas as regiões,
    # contra a seção O anúncio.
    texto = prompt_do_sistema()
    assert "perguntou se ainda há apartamento disponível: consultar_regioes." not in texto
    assert "sem citar lugar, é sobre esse lançamento" in texto


def test_visita_comeca_pela_pergunta_do_periodo():
    # Teste real: a "prefiro visitar primeiro" a IA respondeu com dois locais.
    texto = prompt_do_sistema()
    visita = texto.split("# Visita\n", 1)[1].split("\n# ", 1)[0].strip()
    assert "Não precisa de nenhuma resposta do roteiro." in visita.split("\n1. ", 1)[0]
    assert visita.split("\n\n", 1)[1].startswith(
        "Uma pergunta por vez, sempre nesta ordem: período, depois horário, depois local."
    )
    assert "Nunca ofereça horário e plantão na mesma resposta" in visita
    assert "Se ele já escolheu o local, não pergunte de novo" in visita
    assert "Lead: prefiro visitar primeiro\nVocê:\nPerfeito! Fica melhor pra você de manhã, à tarde ou à noite?" in texto


def test_visita_oferece_primeiro_os_locais_prioritarios():
    texto = prompt_do_sistema()
    assert "perto de onde ele mora ou trabalha" not in texto
    assert 'ofereça os "locais_prioritarios"' in texto
    assert "Se ele recusar os dois (longe, contramão, outro motivo)" in texto
    assert "Nunca escolha por ele" in texto


def test_quem_pede_a_visita_sai_do_roteiro():
    # Teste real: "quero visitar o plantão" recebeu a pergunta 1 e depois a explicação.
    texto = prompt_do_sistema()
    assert "Quem pede a visita sai do roteiro" in texto
    assert "Lead respondeu à pergunta 1 e não pediu a visita: explicar_programa" in texto
    assert f"Lead: quero visitar o plantão\nVocê:\n{PERGUNTA_DO_PERIODO}" in texto
    assert "nao_disse se ele não respondeu isso" in texto
