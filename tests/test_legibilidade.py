"""O que conta como texto quebrado e o que é só resposta curta."""

import pytest

from app import roteiro
from app.legibilidade import texto_quebrado, trecho_legivel
from app.prompts import BOAS_VINDAS, pontes


@pytest.mark.parametrize(
    "texto",
    [
        "...",
        "…",
        "?",
        "—",
        "* * *",
        ":)",
        "Oi … …",
        "... Oops! ... … …",
        "... Eita! ... … …",
        "— — sim — —",
        "?!?! ok ?!?!",
        "\"\" , , a",
        "Certo\n\n...",
        "Perfeito!\n\n— . —\n\nQual horário fica melhor?",
    ],
)
def test_quebrado(texto):
    assert texto_quebrado(texto)


@pytest.mark.parametrize(
    "texto",
    [
        "Perfeito!",
        "Tá joia 😊",
        "Hmm... entendi",
        "Tá bom....",
        "Ok...",
        "Sim!!!",
        "*Ok*",
        # Nenhuma palavra é proibida: só a estrutura conta.
        "Oops, me confundi! Pode sim.",
        "Guarapiranga: Rua José Rafaeli, 100, Socorro, São Paulo - SP, CEP 04763-280",
        "Então... pode ser... sim",
        "😊",
        "👩\u200d💻",
        "❤️",
        "11h",
        "Pode sim 😊\n\nQual horário fica melhor?",
        "",
    ],
)
def test_nao_quebrado(texto):
    assert not texto_quebrado(texto)


def test_textos_fixos_nao_contam_como_quebrados():
    fixos = [BOAS_VINDAS, *roteiro.explicacao(), *(b for baloes in pontes().values() for b in baloes)]
    assert not any(texto_quebrado(b) for b in fixos)


@pytest.mark.parametrize(
    "texto, legivel",
    [
        ("Pode juntar sim 😊", "Pode juntar sim 😊"),
        ("... … Pode juntar sim. ...", "Pode juntar sim."),
        ("Oops!", ""),
        ("Fica na Av. Guido Caloi, 1002.", "Fica na Av. Guido Caloi, 1002."),
        ("Pode juntar com amigo", "Pode juntar com amigo"),
        ("Os documentos que você", ""),
        ("RG", ""),
        ("... Oops! ... … …", ""),
    ],
)
def test_trecho_legivel(texto, legivel):
    assert trecho_legivel(texto) == legivel
