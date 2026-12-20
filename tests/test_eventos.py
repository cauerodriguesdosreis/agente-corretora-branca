"""Leitura dos eventos da YCloud com os exemplos da documentação.

Os JSON em tests/exemplos_ycloud/ vêm destas páginas:
https://docs.ycloud.com/reference/whatsapp-inbound-message-webhook-examples
https://docs.ycloud.com/reference/whatsapp-business-app-sent-message-sync-webhook-examples
"""

from datetime import datetime, timezone

import pytest

from app.eventos import ler_evento


def test_texto_do_lead(exemplo):
    msg = ler_evento(exemplo("inbound_texto"))

    assert msg.wamid == "wamid.HBgNODi..."
    assert msg.autor == "lead"
    assert msg.telefone == "CUSTOMER-PHONE-NUMBER"  # "from", não o número da empresa
    assert msg.tipo == "text"
    assert msg.texto == "OK"
    assert msg.nome == "Joe"
    assert msg.origem_anuncio is None
    assert msg.recebida_em == datetime(2023, 2, 22, 12, 0, tzinfo=timezone.utc)


def test_texto_vindo_de_anuncio_guarda_a_origem(exemplo):
    msg = ler_evento(exemplo("inbound_anuncio"))

    assert msg.texto == "OK"
    assert msg.origem_anuncio["source_type"] == "ad"
    assert msg.origem_anuncio["source_id"] == "MEDIA-ID"
    assert msg.origem_anuncio["headline"] == "Chat with us"
    assert msg.origem_anuncio["ctwa_clid"].startswith("feRgX__")


def test_imagem_do_lead_usa_a_legenda_como_texto(exemplo):
    msg = ler_evento(exemplo("inbound_imagem"))

    assert msg.autor == "lead"
    assert msg.tipo == "image"
    assert msg.texto == "Go for a walk."


@pytest.mark.parametrize("tipo, mime", [("image", "image/jpeg"), ("document", "application/pdf")])
def test_arquivo_do_lead_nao_e_guardado(exemplo, tipo, mime):
    # LGPD: o lead manda RG e extrato bancário. Só o tipo e a legenda entram;
    # link, id e nome do arquivo ficam de fora, e ninguém consegue baixá-lo.
    evento = exemplo("inbound_imagem")
    dados = evento["whatsappInboundMessage"]
    arquivo = {**dados.pop("image"), "mime_type": mime, "filename": "extrato-maria.pdf", "caption": "meu extrato"}
    dados.update({"type": tipo, tipo: arquivo})

    msg = ler_evento(evento)

    assert (msg.tipo, msg.texto) == (tipo, "meu extrato")
    for campo in ("link", "id", "sha256", "filename"):
        assert arquivo[campo] not in repr(msg)


def test_cpf_digitado_sai_na_leitura(exemplo):
    # LGPD: no texto, na legenda e no eco da corretora (que pode repetir o CPF do lead).
    texto, legenda, eco = exemplo("inbound_texto"), exemplo("inbound_imagem"), exemplo("eco_texto")
    texto["whatsappInboundMessage"]["text"]["body"] = "meu cpf é 529.982.247-25"
    legenda["whatsappInboundMessage"]["image"]["caption"] = "RG, cpf 52998224725"
    eco["whatsappMessage"]["text"]["body"] = "confirma o 529982247-25?"

    assert ler_evento(texto).texto == "meu cpf é [CPF removido]"
    assert ler_evento(legenda).texto == "RG, cpf [CPF removido]"
    assert ler_evento(eco).texto == "confirma o [CPF removido]?"


def test_eco_de_texto_da_corretora(exemplo):
    msg = ler_evento(exemplo("eco_texto"))

    assert msg.wamid == "wamid.EXAMPLE"
    assert msg.autor == "corretora"
    assert msg.telefone == "+16315552222"  # "to": o lead é o destinatário
    assert msg.tipo == "text"
    assert msg.texto == "Your order is ready for pickup."
    assert msg.nome is None  # o perfil do eco só traz username


def test_eco_de_imagem_usa_o_numero_do_lead(exemplo):
    msg = ler_evento(exemplo("eco_imagem"))

    assert msg.autor == "corretora"
    assert msg.telefone == "CUSTOMER-PHONE-NUMBER"
    assert msg.tipo == "image"
    assert msg.texto is None  # imagem sem legenda


def test_tipo_desconhecido_e_ignorado(exemplo):
    # Evento real da YCloud que não tratamos; vizinho do eco, por isso o teste.
    assert ler_evento(exemplo("smb_message_created")) is None


def test_mensagem_sem_telefone_e_ignorada(exemplo):
    # Exemplo da doc em que a YCloud omite "from" (número indisponível).
    assert ler_evento(exemplo("inbound_sem_telefone")) is None


@pytest.mark.parametrize(
    "evento",
    [
        {"teste": True},
        {},
        [],
        "texto",
        {"type": "whatsapp.inbound_message.received"},
        {"type": "whatsapp.inbound_message.received", "whatsappInboundMessage": {"from": "+5511999998888"}},
    ],
)
def test_evento_malformado_e_ignorado(evento):
    assert ler_evento(evento) is None


def test_numero_da_empresa_e_o_outro_lado_da_mensagem(exemplo):
    # Mensagem do lead: a empresa é o "to". Eco: a empresa é o "from".
    assert ler_evento(exemplo("inbound_texto")).numero_empresa == "BUSINESS-PHONE-NUMBER"
    assert ler_evento(exemplo("eco_texto")).numero_empresa == "+16315551111"
