"""Kill switch (ADR 0007): reconhecer o comando e montar a confirmação, sem banco."""

from datetime import datetime, timedelta, timezone

import pytest

from app.controle import (
    Comando,
    Pendente,
    comando_autorizado,
    confirmacao,
    dentro_da_janela,
    ler_comando,
    normalizar,
)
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


AGORA = datetime(2026, 12, 17, 14, 15, tzinfo=timezone.utc)  # 11:15 em São Paulo


def pendente(numero, nome="Maria Silva", desde=None, ultima=None, quantidade=2):
    desde = desde or AGORA - timedelta(minutes=83)  # 9:52
    return Pendente(numero, nome, desde, ultima or desde, f"wamid.{numero}", quantidade)


def test_confirmacao_de_ligar_sem_pendentes():
    assert confirmacao(Comando.LIGAR, True, DESDE, (), AGORA) == "Agente ligado ✅"


def test_ligar_lista_quem_o_agente_retoma_e_quem_fica_com_ela():
    retoma = pendente("+5511900000001")
    velho = pendente("+5511900000002", nome=None, desde=AGORA - timedelta(hours=26), quantidade=1)

    assert confirmacao(Comando.LIGAR, True, DESDE, [velho, retoma], AGORA) == (
        "Agente ligado ✅\n\n"
        "Ele já vai responder quem ficou esperando (1 cliente):\n\n"
        "1. Maria Silva · desde 9h52 · 2 mensagens\nhttps://wa.me/5511900000001\n\n"
        "Passaram de 24h desde a última mensagem, e o WhatsApp não deixa o agente responder (1 cliente). "
        "Responda você:\n\n"
        "1. (sem nome) · desde 16/12 às 9h15 · 1 mensagem\nhttps://wa.me/5511900000002"
    )


def test_janela_conta_da_ultima_mensagem_do_lead():
    antigo_mas_escreveu_de_novo = pendente(
        "+5511900000001", desde=AGORA - timedelta(hours=30), ultima=AGORA - timedelta(hours=1)
    )
    assert dentro_da_janela(antigo_mas_escreveu_de_novo, AGORA)
    assert not dentro_da_janela(pendente("+5511900000002", desde=AGORA - timedelta(hours=23)), AGORA)


def test_lista_corta_em_dez_e_limpa_o_nome():
    muitos = [pendente(f"+55119000000{i:02d}", nome="Ana\n  de   Souza") for i in range(12)]
    longo = pendente("+5511900000099", nome="x" * 50)

    texto = confirmacao(Comando.STATUS, False, DESDE, muitos, AGORA)
    assert "10. Ana de Souza" in texto
    assert "11." not in texto
    assert "e mais 2" in texto
    assert "x" * 29 + "…" in confirmacao(Comando.STATUS, False, DESDE, [longo], AGORA)


def test_status():
    assert confirmacao(Comando.STATUS, True, DESDE, (), AGORA) == "O agente está ligado."
    assert confirmacao(Comando.STATUS, False, DESDE, (), AGORA) == "O agente está desligado desde 16/12 às 14h05."


def test_status_desligado_lista_quem_espera():
    texto = confirmacao(Comando.STATUS, False, DESDE, [pendente("+5511900000001")], AGORA)

    assert texto.startswith("O agente está desligado desde 16/12 às 14h05.\n\nEsperando resposta (1 cliente):")
    assert "https://wa.me/5511900000001" in texto
    assert texto.endswith("Quando você mandar LIGAR AGENTE, ele responde quem escreveu nas últimas 24h.")


def test_status_ligado_so_lista_conversa_parada_ha_mais_de_5_minutos():
    na_espera = pendente("+5511900000001", desde=AGORA - timedelta(seconds=20))
    parada = pendente("+5511900000002", desde=AGORA - timedelta(minutes=40))

    assert confirmacao(Comando.STATUS, True, DESDE, [na_espera], AGORA) == "O agente está ligado."
    texto = confirmacao(Comando.STATUS, True, DESDE, [na_espera, parada], AGORA)
    assert "sem resposta (1 cliente)" in texto
    assert "5511900000002" in texto and "5511900000001" not in texto


def test_ligar_ja_ligado_lista_so_as_paradas_ha_mais_de_5_minutos():
    na_espera = pendente("+5511900000001", desde=AGORA - timedelta(seconds=20))
    parada = pendente("+5511900000002", desde=AGORA - timedelta(minutes=40))

    assert confirmacao(Comando.LIGAR, True, DESDE, [na_espera], AGORA, ja_ligado=True) == "O agente já estava ligado ✅"
    texto = confirmacao(Comando.LIGAR, True, DESDE, [na_espera, parada], AGORA, ja_ligado=True)
    assert texto.startswith("O agente já estava ligado ✅\n\nEle já vai responder quem ficou esperando (1 cliente):")
    assert "5511900000002" in texto and "5511900000001" not in texto


# --- de noite, quem espera fica para as 6h (retomada da manhã) ---------------------

NOITE = datetime(2026, 12, 18, 1, 0, tzinfo=timezone.utc)  # 22:00 de 17/12 em São Paulo


def noturnos():
    recente = pendente("+5511900000001", desde=NOITE - timedelta(minutes=30))
    velho = pendente("+5511900000002", desde=NOITE - timedelta(hours=26))
    return [velho, recente]


def test_ligar_de_noite_promete_resposta_a_partir_das_6h():
    texto = confirmacao(Comando.LIGAR, True, DESDE, noturnos(), NOITE)

    manha, dela = texto.split("Passaram de 24h")
    assert "Quem ficou esperando vai ser respondido a partir das 6h (1 cliente):" in manha
    assert "já vai responder" not in texto
    assert "5511900000001" in manha and "5511900000002" in dela


def test_status_ligado_de_noite_separa_as_da_manha_das_que_ficam_com_ela():
    texto = confirmacao(Comando.STATUS, True, DESDE, noturnos(), NOITE)

    manha, dela = texto.split("Passaram de 24h")
    assert manha.startswith("O agente está ligado.\n\nQuem ficou esperando vai ser respondido a partir das 6h (1 cliente):")
    assert "Responda você" not in manha
    assert "5511900000001" in manha and "5511900000002" in dela


def test_status_desligado_de_noite_diz_que_a_resposta_sai_a_partir_das_6h():
    texto = confirmacao(Comando.STATUS, False, DESDE, noturnos(), NOITE)

    assert texto.endswith("Quando você mandar LIGAR AGENTE, ele responde a partir das 6h, quem escreveu nas últimas 24h.")
