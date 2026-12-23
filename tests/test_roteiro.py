"""Roteiro inicial: nome, saudação, abertura e explicação montadas de roteiro.md."""

from datetime import datetime, timezone

import pytest

from app import roteiro
from app.guardrails import SAO_PAULO, check_outbound
from app.prompts import roteiro as blocos


@pytest.mark.parametrize(
    "perfil, nome",
    [
        ("Erick Souza", "Erick"),
        ("ERICK", "Erick"),
        ("joão pedro", "João"),
        ("Deus é Fiel", None),
        ("Loja da Ana", None),
        ("❤️", None),
        ("❤️ Ana", None),
        ("", None),
        ("   ", None),
        (None, None),
        ("Ana2020", None),
    ],
)
def test_primeiro_nome_so_da_lista_de_nomes_proprios(perfil, nome):
    assert roteiro.primeiro_nome(perfil) == nome


@pytest.mark.parametrize(
    "hora, esperada",
    [(6, "bom dia"), (11, "bom dia"), (12, "boa tarde"), (17, "boa tarde"), (18, "boa noite"), (20, "boa noite")],
)
def test_saudacao_pela_hora_de_sao_paulo(hora, esperada):
    assert roteiro.saudacao(datetime(2026, 12, 22, hora, 59, tzinfo=SAO_PAULO)) == esperada


def test_saudacao_converte_do_utc():
    # 14h UTC é 11h em São Paulo.
    assert roteiro.saudacao(datetime(2026, 12, 22, 14, 0, tzinfo=timezone.utc)) == "bom dia"


TARDE = datetime(2026, 12, 22, 15, 0, tzinfo=SAO_PAULO)


def test_abertura_com_nome():
    assert roteiro.abertura("Erick", TARDE) == [
        "Olá Erick, boa tarde!",
        "Tudo bem?",
        "Aqui é o Cauê, assistente virtual da Corretora Branca 😊 Estou retornando o seu contato de interesse "
        "no lançamento da Guido Caloi. Se preferir falar direto com ela, é só me pedir!",
        "Podemos conversar por aqui?",
    ]


def test_abertura_sem_nome():
    assert roteiro.abertura(None, TARDE)[0] == "Olá, boa tarde!"
    assert roteiro.abertura("", TARDE)[0] == "Olá, boa tarde!"


def test_abertura_depois_da_boas_vindas_nao_se_apresenta_de_novo():
    baloes = roteiro.abertura("Ana", datetime(2026, 12, 22, 7, 0, tzinfo=SAO_PAULO), depois_da_boas_vindas=True)

    assert baloes[0] == "Olá Ana, bom dia!"
    assert not any("Aqui é o Cauê" in b for b in baloes)
    assert any("Estou retornando o seu contato de interesse no lançamento da Guido Caloi" in b for b in baloes)
    assert baloes[-1] == "Podemos conversar por aqui?"


def test_explicacao_traz_o_anuncio_no_lugar_da_chave_e_termina_na_pergunta_3():
    baloes = roteiro.explicacao()

    assert len(baloes) == 5
    assert "{anuncio}" not in baloes
    assert baloes[2:4] == blocos()["anuncio"]
    assert baloes[-1] == "Hoje o seu interesse é em financiamento apenas em seu nome ou pretende juntar a renda com mais alguém?"
    assert all(check_outbound(b).allowed for b in baloes)


def test_explicacao_enviada():
    assert roteiro.explicacao_enviada(["Oi", roteiro.explicacao()[0]])
    assert not roteiro.explicacao_enviada(["Oi", None])


def test_lancamento_vem_do_bloco():
    assert roteiro.lancamento() == "Guido Caloi"
