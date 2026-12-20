"""CPF fora do banco e da IA (LGPD). Os CPFs são fictícios, só com dígitos verificadores válidos."""

import pytest

from app.privacidade import CPF_REMOVIDO, remover_cpf


@pytest.mark.parametrize("cpf", ["529.982.247-25", "529982247-25", "52998224725"])
def test_os_tres_formatos_saem(cpf):
    assert remover_cpf(cpf) == CPF_REMOVIDO


@pytest.mark.parametrize("cpf", ["529.982.247-25", "529982247-25", "52998224725"])
def test_cpf_no_meio_da_frase(cpf):
    assert remover_cpf(f"Oi, meu CPF é {cpf}, pode ver?") == "Oi, meu CPF é [CPF removido], pode ver?"


def test_mais_de_um_cpf_na_mesma_mensagem():
    texto = "o meu é 52998224725\ne o dela 111.444.777-35."
    assert remover_cpf(texto) == "o meu é [CPF removido]\ne o dela [CPF removido]."


def test_com_pontuacao_sai_mesmo_com_digito_errado():
    assert remover_cpf("529.982.247-20") == CPF_REMOVIDO


def test_hifen_trocado_pelo_teclado():
    assert remover_cpf("529.982.247\u201325") == CPF_REMOVIDO


def test_verificador_zero_quando_o_resto_e_dez():
    assert remover_cpf("12345678909") == CPF_REMOVIDO
    assert remover_cpf("10000002810") == CPF_REMOVIDO


@pytest.mark.parametrize(
    "texto",
    [
        "me liga no 11999998888",  # DDD e celular: os verificadores não batem
        "(11) 99999-8888",
        "+5511999998888",
        "ganho 3500 e moro no 04567-000",
        "protocolo 529982247251",  # 12 algarismos
        "52998224724",  # só algarismos e verificador errado
        "",
    ],
)
def test_o_que_nao_e_cpf_fica_igual(texto):
    assert remover_cpf(texto) == texto
