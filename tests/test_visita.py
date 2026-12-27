"""Pedido de visita lido pelo código: só com todas as letras e em primeira pessoa."""

import pytest

from app.visita import pede_visita, so_pede_visita


@pytest.mark.parametrize(
    "texto",
    [
        "quero visitar",
        "prefiro visitar primeiro",
        "quero marcar uma visita",
        "quero conhecer o plantão",
        "quero visitar o plantão mesmo",
        "Boa noite! Quero visitar 😊",
        "sim, quero visitar o plantão",
        "prefiro a visita",
        "Oi, eu queria visitar o plantão, por favor",
        "quero ir no plantão",
    ],
)
def test_so_o_pedido_de_visita(texto):
    assert pede_visita(texto)
    assert so_pede_visita([texto])


@pytest.mark.parametrize(
    "texto",
    [
        "quero visitar, quanto custa?",
        "quero visitar o plantão, onde fica?",
        "quero visitar sábado",
        "quero visitar o plantão de Interlagos",
        "é meu primeiro contato, quero visitar",
        # "Primeiro" é resposta à pergunta 1.
        "primeiro, quero visitar",
        "quero visitar com minha esposa",
        "já visitei e quero visitar de novo",
        "só no meu nome, quero visitar",
    ],
)
def test_pedido_com_outro_assunto_vai_para_a_ia(texto):
    assert pede_visita(texto)
    assert not so_pede_visita([texto])


@pytest.mark.parametrize(
    "texto",
    [
        # Negação.
        "não quero visitar",
        "não quero marcar uma visita",
        # Passado.
        "já visitei",
        "queria visitar mas não deu",
        # Dúvida.
        "acho que quero visitar",
        "não sei se quero visitar",
        "talvez eu queira visitar",
        "quero visitar se der",
        "posso visitar?",
        # Outra pessoa.
        "minha mãe quer visitar",
        "quero marcar uma visita pra minha mãe",
        "quero visitar minha mãe",
        # Outro assunto.
        "quero conhecer mais",
        "prefiro a análise",
        "",
        None,
    ],
)
def test_nao_e_pedido_de_visita(texto):
    assert not pede_visita(texto)
    assert not so_pede_visita([texto])


def test_varias_mensagens_novas():
    assert so_pede_visita(["oi", "quero visitar"])
    assert not so_pede_visita(["quanto custa?", "quero visitar"])
    assert not so_pede_visita(["quero visitar", "(o cliente enviou uma mensagem do tipo audio, sem texto)"])
    assert not so_pede_visita(["oi", "tudo bem"])
    assert not so_pede_visita([])
