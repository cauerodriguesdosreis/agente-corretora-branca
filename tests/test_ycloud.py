"""Envio pela YCloud com o transporte HTTP trocado por um falso: sem rede."""

import json

import httpx
import pytest

from app.ycloud import URL_ENVIO, enviar_modelo, enviar_texto, ler_configuracao

LEAD = "+5511999998888"
EMPRESA = "+5511900001111"


@pytest.fixture(autouse=True)
def variaveis(monkeypatch):
    monkeypatch.setenv("YCLOUD_API_KEY", "chave-teste")
    monkeypatch.setenv("WHATSAPP_NUMERO_EMPRESA", EMPRESA)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_envia_texto_e_devolve_o_wamid():
    pedidos = []

    def responder(pedido):
        pedidos.append(pedido)
        return httpx.Response(200, json={"id": "ycloud-id", "wamid": "wamid.enviada", "status": "accepted"})

    wamid = await enviar_texto(LEAD, "Oie!", transport=httpx.MockTransport(responder))

    assert wamid == "wamid.enviada"
    (pedido,) = pedidos
    assert str(pedido.url) == URL_ENVIO == "https://api.ycloud.com/v2/whatsapp/messages/sendDirectly"
    assert pedido.headers["X-API-Key"] == "chave-teste"
    assert json.loads(pedido.content) == {"from": EMPRESA, "to": LEAD, "type": "text", "text": {"body": "Oie!"}}


@pytest.mark.anyio
async def test_erro_da_ycloud_vira_excecao():
    transporte = httpx.MockTransport(lambda pedido: httpx.Response(429, json={"error": {"code": "TOO_MANY_REQUESTS"}}))

    with pytest.raises(httpx.HTTPStatusError):
        await enviar_texto(LEAD, "Oie!", transport=transporte)


@pytest.mark.parametrize("numero", ["", "11900001111", "+55 11 90000-1111"])
def test_numero_da_empresa_fora_do_e164_derruba_a_subida(numero):
    with pytest.raises(RuntimeError, match="WHATSAPP_NUMERO_EMPRESA"):
        ler_configuracao({"YCLOUD_API_KEY": "chave", "WHATSAPP_NUMERO_EMPRESA": numero})


@pytest.mark.anyio
async def test_remetente_troca_o_from():
    pedidos = []

    def responder(pedido):
        pedidos.append(pedido)
        return httpx.Response(200, json={"id": "ycloud-id", "wamid": "wamid.alerta"})

    await enviar_texto("+5511988887777", "Alerta", transport=httpx.MockTransport(responder), remetente="+5511977776666")

    assert json.loads(pedidos[0].content)["from"] == "+5511977776666"


@pytest.mark.anyio
async def test_envia_modelo_com_as_variaveis_na_ordem():
    pedidos = []

    def responder(pedido):
        pedidos.append(json.loads(pedido.content))
        return httpx.Response(200, json={"id": "abc", "wamid": "wamid.modelo"})

    wamid = await enviar_modelo(
        LEAD, "alerta_passagem", ["Maria", LEAD, "irritado"], transport=httpx.MockTransport(responder), remetente=EMPRESA
    )

    assert wamid == "wamid.modelo"
    assert pedidos == [{
        "from": EMPRESA,
        "to": LEAD,
        "type": "template",
        "template": {
            "name": "alerta_passagem",
            "language": {"code": "pt_BR"},
            "components": [{"type": "body", "parameters": [
                {"type": "text", "text": "Maria"}, {"type": "text", "text": LEAD}, {"type": "text", "text": "irritado"},
            ]}],
        },
    }]


@pytest.mark.anyio
@pytest.mark.parametrize("status", [200, 500])
async def test_envio_abre_a_janela_da_retomada_mesmo_se_falhar(monkeypatch, status):
    from app import janela

    monkeypatch.setattr(janela, "_aberta_ate", float("-inf"))
    transporte = httpx.MockTransport(lambda pedido: httpx.Response(status, json={"id": "x"}))
    try:
        await enviar_texto(LEAD, "Oie!", transport=transporte)
    except httpx.HTTPStatusError:
        pass

    assert janela.aberta()
