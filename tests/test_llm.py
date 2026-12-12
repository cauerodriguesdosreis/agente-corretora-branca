"""Cliente do Foundry com o transporte HTTP trocado por um falso: sem rede."""

import json

import httpx2
import pytest

from app.llm import (
    MAX_TOKENS_SAIDA,
    TEMPERATURA,
    ClienteFoundry,
    RespostaIncompleta,
    ConfiguracaoFoundry,
    ler_configuracao,
)

CONFIG = ConfiguracaoFoundry(
    endpoint="https://recurso-teste.openai.azure.com", api_key="chave-teste", deployment="modelo-teste"
)
TEXTO_DO_LEAD = "Oi, tenho interesse no apartamento"


def resposta_do_chat(texto: str, finish_reason: str = "stop") -> dict:
    return {
        "id": "chatcmpl-teste",
        "object": "chat.completion",
        "created": 0,
        "model": "modelo-teste",
        "choices": [
            {"index": 0, "finish_reason": finish_reason, "message": {"role": "assistant", "content": texto}}
        ],
        "usage": {"prompt_tokens": 812, "completion_tokens": 41, "total_tokens": 853},
    }


@pytest.fixture
def pedidos():
    return []


@pytest.fixture
def cliente(pedidos):
    def responder(pedido: httpx2.Request) -> httpx2.Response:
        pedidos.append(pedido)
        return httpx2.Response(200, json=resposta_do_chat("Oie! Tudo bem?"))

    return ClienteFoundry(CONFIG, http_client=httpx2.Client(transport=httpx2.MockTransport(responder)))


def test_chama_o_endpoint_v1_com_o_deployment_e_os_limites(cliente, pedidos):
    texto = cliente.completar([{"role": "user", "content": TEXTO_DO_LEAD}])

    assert texto == "Oie! Tudo bem?"
    (pedido,) = pedidos
    assert str(pedido.url) == "https://recurso-teste.openai.azure.com/openai/v1/chat/completions"
    assert pedido.headers["authorization"] == "Bearer chave-teste"
    corpo = json.loads(pedido.content)
    assert corpo["model"] == "modelo-teste"
    assert corpo["temperature"] == TEMPERATURA == 0.3
    assert corpo["max_completion_tokens"] == MAX_TOKENS_SAIDA == 300


def test_log_tem_tokens_e_latencia_sem_o_texto(cliente, capsys):
    cliente.completar([{"role": "user", "content": TEXTO_DO_LEAD}])

    log = capsys.readouterr().out
    assert log.startswith("IA: tokens_entrada=812 tokens_saida=41 latencia_ms=")
    assert "apartamento" not in log
    assert "Oie" not in log


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://recurso.services.ai.azure.com",
        "https://recurso.services.ai.azure.com/",
        "https://recurso.services.ai.azure.com/openai/v1",
        "https://recurso.services.ai.azure.com/openai/v1/",
    ],
)
def test_base_url_aceita_o_endpoint_com_ou_sem_o_caminho_v1(endpoint):
    config = ConfiguracaoFoundry(endpoint=endpoint, api_key="x", deployment="y")
    assert config.base_url == "https://recurso.services.ai.azure.com/openai/v1/"


AMBIENTE = {
    "FOUNDRY_ENDPOINT": "https://recurso.openai.azure.com",
    "FOUNDRY_API_KEY": "chave",
    "FOUNDRY_DEPLOYMENT": "modelo",
}


def test_ler_configuracao():
    assert ler_configuracao(AMBIENTE) == ConfiguracaoFoundry("https://recurso.openai.azure.com", "chave", "modelo")


@pytest.mark.parametrize("variavel", list(AMBIENTE))
def test_variavel_faltando_derruba_a_subida(variavel):
    with pytest.raises(RuntimeError, match=variavel):
        ler_configuracao({**AMBIENTE, variavel: " "})


def test_endpoint_sem_https_derruba_a_subida():
    with pytest.raises(RuntimeError, match="FOUNDRY_ENDPOINT"):
        ler_configuracao({**AMBIENTE, "FOUNDRY_ENDPOINT": "recurso.openai.azure.com"})


@pytest.mark.parametrize("motivo", ["length", "content_filter"])
def test_resposta_cortada_ou_filtrada_nao_volta_como_texto(motivo):
    transporte = httpx2.MockTransport(
        lambda pedido: httpx2.Response(200, json=resposta_do_chat("Oie! Você já fez", finish_reason=motivo))
    )
    cliente = ClienteFoundry(CONFIG, http_client=httpx2.Client(transport=transporte))

    with pytest.raises(RespostaIncompleta, match=motivo):
        cliente.completar([{"role": "user", "content": TEXTO_DO_LEAD}])
