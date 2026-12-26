"""Dados da ficha lidos pelo código: só o inequívoco e em primeira pessoa."""

import pytest

from app.ficha import dados_inequivocos

INDIVIDUAL = {"composicao_renda": "individual"}
CLT = {"vinculo": "clt"}
AUTONOMO = {"vinculo": "autonomo"}


@pytest.mark.parametrize(
    "texto, esperado",
    [
        ("só no meu nome e sou registrada", INDIVIDUAL | CLT),
        ("Só no meu nome", INDIVIDUAL),
        ("apenas em meu nome mesmo", INDIVIDUAL),
        ("não, só no meu nome", INDIVIDUAL),
        ("só no meu nome, não vou juntar com ninguém", INDIVIDUAL),
        ("sou registrado", CLT),
        ("Sou CLT há 3 anos", CLT),
        ("sou autônoma", AUTONOMO),
        ("sou autônomo, consigo financiar?", AUTONOMO),
        ("não sou CLT, sou autônomo", AUTONOMO),
        ("não sou registrada e sou autônoma", AUTONOMO),
        ("sou registrada, meu marido é autônomo", CLT),
        ("meu marido é registrado e eu sou autônoma", AUTONOMO),
    ],
)
def test_diz_com_todas_as_letras(texto, esperado):
    assert dados_inequivocos([texto]) == esperado


@pytest.mark.parametrize(
    "texto",
    [
        # Outra pessoa.
        "meu marido é registrado",
        "minha esposa é CLT",
        "meu marido disse sou registrado",
        "ele é autônomo",
        # Negação.
        "não sou registrada",
        "nem sou autônomo",
        "sou registrada não",
        "não é só no meu nome",
        "nao e so no meu nome",
        "não quero só no meu nome",
        # Pergunta, condição, dúvida.
        "posso fazer só no meu nome?",
        "tem que ser registrado?",
        "e se eu fizer só no meu nome",
        "acho que sou autônoma",
        "sou autônomo ou CLT",
        "só no meu nome, ou com a minha esposa",
        # Junta renda ou tem os dois vínculos.
        "só no meu nome e no da minha esposa",
        "só no meu nome, com meu marido",
        "só no meu nome, aliás quero juntar com minha irmã",
        "sou CLT e autônomo",
        # Outro assunto.
        "o carro está só no meu nome",
        "sou registrada como MEI",
        "sou registrada no CRECI",
        "registrado",
        "oi, tudo bem?",
    ],
)
def test_na_duvida_nao_registra(texto):
    assert dados_inequivocos([texto]) == {}


def test_varias_mensagens_e_valores_que_se_contradizem():
    assert dados_inequivocos(["só no meu nome", None, "sou registrada"]) == INDIVIDUAL | CLT
    assert dados_inequivocos(["sou registrada", "aliás sou autônoma"]) == {}
    assert dados_inequivocos([]) == {}
