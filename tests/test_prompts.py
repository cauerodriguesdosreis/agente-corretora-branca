"""Prompt de sistema e mensagens-ponte carregados dos arquivos em app/prompts/."""

import pytest

from app.guardrails import HandoffReason
from app.prompts import ARQUIVO_PONTES, ler_pontes, ponte, pontes, prompt_do_sistema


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
