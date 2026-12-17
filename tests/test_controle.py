"""Kill switch (ADR 0007): reconhecer o comando e montar a confirmação, sem banco."""

from datetime import datetime, timezone

import pytest

from app.controle import Comando, comando_autorizado, confirmacao, ler_comando, normalizar
from app.elegibilidade import Configuracao
from app.eventos import Mensagem

ALERTA = "+5511977776666"
LIBERADO = "+5511999998888"
LEAD = "+5521988887777"
CONFIG = Configuracao(modo="producao", numeros_liberados=frozenset({LIBERADO}), alerta_numero=ALERTA)


def mensagem(texto, telefone=ALERTA, autor="lead", tipo="text"):
    return Mensagem("wamid.cmd", telefone, autor, tipo, texto, None, None, None)


@pytest.mark.parametrize(
    "texto, comando",
    [
        ("PARAR AGENTE", Comando.PARAR),
        ("parar agente", Comando.PARAR),
        ("  Parar   agente!! ", Comando.PARAR),
        ("parar-agente.", Comando.PARAR),
        ("LIGAR AGENTE", Comando.LIGAR),
        ("ligar agente 🙏", Comando.LIGAR),
        ("Status agente?", Comando.STATUS),
        ("STATUS ÁGENTE", Comando.STATUS),
    ],
)
def test_comando_reconhecido_depois_de_normalizar(texto, comando):
    assert ler_comando(texto) is comando


@pytest.mark.parametrize(
    "texto",
    [None, "", "não quero parar agente", "PARAR", "AGENTE PARAR", "parar o agente", "ligar agente agora", "PARAR AGENTES"],
)
def test_so_o_texto_exato_e_comando(texto):
    assert ler_comando(texto) is None


def test_normalizar():
    assert normalizar(" Olá,  ação!\n já ") == "OLA ACAO JA"


@pytest.mark.parametrize("telefone", [ALERTA, LIBERADO, "+551199998888"])  # liberado sem o nono dígito
def test_comando_de_quem_pode(telefone):
    assert comando_autorizado(mensagem("PARAR AGENTE", telefone), CONFIG) is Comando.PARAR


def test_comando_de_numero_nao_autorizado_nao_e_comando():
    assert comando_autorizado(mensagem("PARAR AGENTE", LEAD), CONFIG) is None


def test_comando_vale_em_qualquer_modo():
    teste = Configuracao(modo="teste", alerta_numero=ALERTA)
    assert comando_autorizado(mensagem("PARAR AGENTE"), teste) is Comando.PARAR


def test_eco_nunca_e_comando():
    assert comando_autorizado(mensagem("PARAR AGENTE", LIBERADO, autor="corretora"), CONFIG) is None


def test_legenda_de_imagem_nao_e_comando():
    assert comando_autorizado(mensagem("PARAR AGENTE", tipo="image"), CONFIG) is None


def test_sem_alerta_configurado_so_os_liberados():
    config = Configuracao(modo="producao", numeros_liberados=frozenset({LIBERADO}))
    assert comando_autorizado(mensagem("PARAR AGENTE", ALERTA), config) is None


DESDE = datetime(2026, 12, 16, 17, 5, tzinfo=timezone.utc)  # 14:05 em São Paulo


def test_confirmacao_de_parar():
    assert confirmacao(Comando.PARAR, False, DESDE) == (
        "Agente desligado ✅ Ele não responde mais ninguém até você mandar LIGAR AGENTE."
    )


def test_confirmacao_de_ligar_sem_pendentes():
    assert confirmacao(Comando.LIGAR, True, DESDE, 0) == "Agente ligado ✅"


def test_confirmacao_de_ligar_com_pendentes():
    assert confirmacao(Comando.LIGAR, True, DESDE, 3) == (
        "Agente ligado ✅\n3 conversas receberam mensagem enquanto ele estava desligado; essas você responde"
    )
    assert "1 conversa recebeu" in confirmacao(Comando.LIGAR, True, DESDE, 1)


def test_status():
    assert confirmacao(Comando.STATUS, True, DESDE) == "O agente está ligado."
    assert confirmacao(Comando.STATUS, False, DESDE) == "O agente está desligado desde 16/12 às 14:05."
