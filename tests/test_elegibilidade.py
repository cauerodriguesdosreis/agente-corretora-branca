"""Trava de elegibilidade do número principal (ADR 0006), sem banco e sem servidor."""

import pytest

from app.elegibilidade import (
    Configuracao,
    Decisao,
    decidir,
    ler_configuracao,
    mascarar,
    pode_comandar,
    pode_responder,
    veio_de_anuncio,
)
from app.eventos import Mensagem

LEAD = "+5511999998888"
OUTRO = "+5521988887777"
ANUNCIO = {"source_type": "ad", "source_id": "MEDIA-ID", "ctwa_clid": "feRgX__abc"}

TESTE = Configuracao(modo="teste", numeros_liberados=frozenset({LEAD}))
PRODUCAO = Configuracao(modo="producao", numeros_liberados=frozenset({LEAD}))


def mensagem(telefone=OUTRO, autor="lead", origem_anuncio=None):
    return Mensagem(
        wamid="wamid.teste",
        telefone=telefone,
        autor=autor,
        tipo="text",
        texto="Oi",
        nome=None,
        origem_anuncio=origem_anuncio,
        recebida_em=None,
    )


# --- ler_configuracao ----------------------------------------------------------


def test_sem_variaveis_o_modo_e_teste_sem_numeros():
    assert ler_configuracao({}) == Configuracao(modo="teste", numeros_liberados=frozenset())


@pytest.mark.parametrize("modo", ["", "  "])
def test_modo_vazio_conta_como_teste(modo):
    assert ler_configuracao({"AGENTE_MODO": modo}).modo == "teste"


def test_modo_aceita_maiusculas_e_espacos():
    assert ler_configuracao({"AGENTE_MODO": " PRODUCAO "}).modo == "producao"


@pytest.mark.parametrize("modo", ["produção", "prod", "on"])
def test_modo_invalido_derruba_a_subida(modo):
    with pytest.raises(RuntimeError, match="AGENTE_MODO"):
        ler_configuracao({"AGENTE_MODO": modo})


def test_numeros_liberados_aceita_espacos_e_virgula_sobrando():
    config = ler_configuracao({"NUMEROS_LIBERADOS": f" {LEAD} ,{OUTRO},"})
    assert decidir(mensagem(LEAD), config) is Decisao.PROCESSAR
    assert decidir(mensagem(OUTRO), config) is Decisao.PROCESSAR


@pytest.mark.parametrize("numero", ["11999998888", "5511999998888", "+55 11 99999-8888", "+0511999998888"])
def test_numero_fora_do_e164_derruba_a_subida_sem_ir_para_o_log(numero):
    with pytest.raises(RuntimeError, match="item 2") as erro:
        ler_configuracao({"NUMEROS_LIBERADOS": f"{LEAD},{numero}"})
    assert numero not in str(erro.value)


# --- decidir: modo teste -------------------------------------------------------


def test_modo_teste_processa_numero_liberado():
    assert decidir(mensagem(LEAD), TESTE) is Decisao.PROCESSAR


def test_modo_teste_bloqueia_numero_fora_da_lista():
    assert decidir(mensagem(OUTRO), TESTE) is Decisao.IGNORAR


def test_modo_teste_bloqueia_lead_de_anuncio_fora_da_lista():
    # No teste nem anúncio libera: só quem está na lista.
    assert decidir(mensagem(OUTRO, origem_anuncio=ANUNCIO), TESTE) is Decisao.IGNORAR


def test_modo_teste_eco_de_numero_liberado_so_com_conversa():
    assert decidir(mensagem(LEAD, autor="corretora"), TESTE) is Decisao.SO_COM_CONVERSA


def test_modo_teste_eco_fora_da_lista_e_ignorado():
    assert decidir(mensagem(OUTRO, autor="corretora"), TESTE) is Decisao.IGNORAR


# --- decidir: modo producao ----------------------------------------------------


def test_producao_processa_numero_liberado():
    assert decidir(mensagem(LEAD), PRODUCAO) is Decisao.PROCESSAR


def test_producao_aceita_lead_de_anuncio():
    assert decidir(mensagem(OUTRO, origem_anuncio=ANUNCIO), PRODUCAO) is Decisao.PROCESSAR


def test_producao_sem_anuncio_so_com_conversa():
    # Sem anúncio e sem estar na lista: só passa se já tiver conversa no banco,
    # o que o repositório confere (tests/test_repositorio.py).
    assert decidir(mensagem(OUTRO), PRODUCAO) is Decisao.SO_COM_CONVERSA


@pytest.mark.parametrize("telefone", [LEAD, OUTRO])
def test_producao_eco_nunca_cria_lead(telefone):
    # Nem número liberado: o eco só atualiza conversa que já existe.
    assert decidir(mensagem(telefone, autor="corretora"), PRODUCAO) is Decisao.SO_COM_CONVERSA


# --- nono dígito -------------------------------------------------------------


def test_numero_liberado_com_nono_digito_aceita_o_formato_antigo():
    assert decidir(mensagem("+551199998888"), TESTE) is Decisao.PROCESSAR


def test_numero_liberado_no_formato_antigo_aceita_o_com_nono_digito():
    config = ler_configuracao({"NUMEROS_LIBERADOS": "+551199998888"})
    assert decidir(mensagem(LEAD), config) is Decisao.PROCESSAR


def test_nono_digito_nao_confunde_celular_com_fixo():
    # Fixo de São Paulo começa de 2 a 5; não pode bater com nenhum celular.
    config = ler_configuracao({"NUMEROS_LIBERADOS": "+5511933334444"})
    assert decidir(mensagem("+551133334444"), config) is Decisao.IGNORAR


# --- veio_de_anuncio ---------------------------------------------------------


def test_referral_do_exemplo_da_ycloud_e_anuncio(exemplo):
    referral = exemplo("inbound_anuncio")["whatsappInboundMessage"]["referral"]
    assert veio_de_anuncio(referral) is True


@pytest.mark.parametrize(
    "referral, esperado",
    [
        ({"source_type": "ad"}, True),
        ({"source_type": "post"}, True),  # anúncio feito de post impulsionado
        ({"ctwa_clid": "feRgX__abc"}, True),
        ({"source_type": "outro"}, False),
        ({}, False),
        (None, False),
    ],
)
def test_veio_de_anuncio(referral, esperado):
    assert veio_de_anuncio(referral) is esperado


# --- mascarar ------------------------------------------------------------------


@pytest.mark.parametrize(
    "telefone, mascarado",
    [
        ("+5511999998888", "+55119****8888"),
        ("+551199998888", "+55119****8888"),
        ("+16315552222", "****"),  # curto demais para esconder 3 dígitos
        ("", "****"),
        (None, "****"),
    ],
)
def test_mascarar(telefone, mascarado):
    assert mascarar(telefone) == mascarado


# --- modo observacao -----------------------------------------------------------

OBSERVACAO = Configuracao(modo="observacao", numeros_liberados=frozenset({LEAD}))


def test_ler_configuracao_aceita_observacao():
    assert ler_configuracao({"AGENTE_MODO": "Observacao"}).modo == "observacao"


def test_observacao_grava_lead_de_anuncio_como_producao():
    assert decidir(mensagem(OUTRO, origem_anuncio=ANUNCIO), OBSERVACAO) is Decisao.PROCESSAR


def test_observacao_sem_anuncio_so_com_conversa():
    assert decidir(mensagem(OUTRO), OBSERVACAO) is Decisao.SO_COM_CONVERSA


@pytest.mark.parametrize("telefone", [LEAD, OUTRO])
def test_observacao_eco_so_com_conversa(telefone):
    assert decidir(mensagem(telefone, autor="corretora"), OBSERVACAO) is Decisao.SO_COM_CONVERSA


# --- pode_responder ------------------------------------------------------------


@pytest.mark.parametrize(
    "config, telefone, esperado",
    [
        (TESTE, LEAD, True),
        (TESTE, OUTRO, False),
        (OBSERVACAO, LEAD, True),
        (OBSERVACAO, OUTRO, False),  # gravado (anúncio ou conversa), mas sem resposta
        (PRODUCAO, LEAD, True),
        (PRODUCAO, OUTRO, True),
    ],
    ids=["teste-liberado", "teste-outro", "observacao-liberado", "observacao-outro", "producao-liberado", "producao-outro"],
)
def test_pode_responder_nos_tres_modos(config, telefone, esperado):
    assert pode_responder(telefone, config) is esperado


def test_pode_responder_aceita_numero_sem_nono_digito():
    assert pode_responder("+551199998888", OBSERVACAO) is True


# --- kill switch e números da empresa (ADR 0007) ---------------------------------

ALERTA = "+5511933334444"  # 9 seguido de 3: a _chave não mexe nele
EMPRESA = "+5511900001111"
CHIP = "+5511900002222"
COM_ALERTA = {
    modo: Configuracao(
        modo=modo,
        numeros_liberados=frozenset({LEAD}),
        alerta_numero=ALERTA,
        numeros_empresa=frozenset({EMPRESA, CHIP}),
    )
    for modo in ("teste", "observacao", "producao")
}


def test_ler_configuracao_traz_alerta_e_numeros_da_empresa():
    config = ler_configuracao(
        {"ALERTA_NUMERO": ALERTA, "WHATSAPP_NUMERO_EMPRESA": EMPRESA, "ALERTA_REMETENTE": CHIP}
    )
    assert config.alerta_numero == ALERTA
    assert config.numeros_empresa == frozenset({EMPRESA, CHIP})


def test_ler_configuracao_sem_alerta():
    config = ler_configuracao({"ALERTA_NUMERO": " ", "WHATSAPP_NUMERO_EMPRESA": EMPRESA})
    assert config.alerta_numero is None
    assert config.numeros_empresa == frozenset({EMPRESA})


@pytest.mark.parametrize("variavel", ["ALERTA_NUMERO", "ALERTA_REMETENTE", "WHATSAPP_NUMERO_EMPRESA"])
def test_numero_da_empresa_fora_do_e164_derruba_a_subida(variavel):
    with pytest.raises(RuntimeError, match=variavel):
        ler_configuracao({variavel: "11977776666"})


@pytest.mark.parametrize("modo", ["teste", "observacao", "producao"])
@pytest.mark.parametrize("anuncio", [None, ANUNCIO])
def test_mensagem_do_alerta_que_nao_e_comando_e_ignorada(modo, anuncio):
    assert decidir(mensagem(ALERTA, origem_anuncio=anuncio), COM_ALERTA[modo]) is Decisao.IGNORAR


def test_alerta_que_tambem_e_liberado_segue_a_regra_dos_liberados():
    config = Configuracao(modo="teste", numeros_liberados=frozenset({ALERTA}), alerta_numero=ALERTA)
    assert decidir(mensagem(ALERTA), config) is Decisao.PROCESSAR


@pytest.mark.parametrize("modo", ["teste", "observacao", "producao"])
@pytest.mark.parametrize("numero", [EMPRESA, CHIP])
@pytest.mark.parametrize("autor", ["lead", "corretora"])
def test_numero_da_empresa_e_sempre_ignorado(modo, numero, autor):
    config = Configuracao(
        modo=modo, numeros_liberados=frozenset({numero}), numeros_empresa=frozenset({EMPRESA, CHIP})
    )
    assert decidir(mensagem(numero, autor=autor, origem_anuncio=ANUNCIO), config) is Decisao.IGNORAR


def test_pode_comandar():
    config = COM_ALERTA["teste"]
    assert pode_comandar(ALERTA, config) is True
    assert pode_comandar(LEAD, config) is True
    assert pode_comandar(OUTRO, config) is False
