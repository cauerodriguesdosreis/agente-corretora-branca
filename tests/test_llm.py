"""Cliente da IA com o transporte HTTP trocado por um falso: sem rede."""

import json

import httpx2
import pytest

from app.llm import (
    HISTORICO_PADRAO,
    MAX_TENTATIVAS_EXTRAS,
    MAX_TOKENS_SAIDA,
    TEMPERATURA,
    ClienteChat,
    ConfiguracaoLLM,
    LimiteDoProvedor,
    RespostaIncompleta,
    esforco_da_leitura,
    ler_configuracao,
    ler_limite_historico,
)

CONFIG = ConfiguracaoLLM(base_url="https://provedor.exemplo/v1/", api_key="chave-teste", model="modelo-teste")
TEXTO_DO_LEAD = "Oi, tenho interesse no apartamento"
# Sem isto, cada teste de 429 esperaria 3,5 s entre as tentativas do SDK.
SEM_ESPERA = {"retry-after-ms": "1"}
CHAT = [{"role": "user", "content": TEXTO_DO_LEAD}]


def resposta_do_chat(texto: str | None, finish_reason: str = "stop", tool_calls=None) -> dict:
    mensagem = {"role": "assistant", "content": texto}
    if tool_calls:
        mensagem["tool_calls"] = tool_calls
    return {
        "id": "chatcmpl-teste",
        "object": "chat.completion",
        "created": 0,
        "model": "modelo-teste",
        "choices": [{"index": 0, "finish_reason": finish_reason, "message": mensagem}],
        "usage": {"prompt_tokens": 812, "completion_tokens": 41, "total_tokens": 853},
    }


def cliente_com(responder) -> ClienteChat:
    return ClienteChat(CONFIG, http_client=httpx2.Client(transport=httpx2.MockTransport(responder)))


@pytest.fixture
def pedidos():
    return []


@pytest.fixture
def cliente(pedidos):
    def responder(pedido: httpx2.Request) -> httpx2.Response:
        pedidos.append(pedido)
        return httpx2.Response(200, json=resposta_do_chat("Oie! Tudo bem?"))

    return cliente_com(responder)


def test_chama_a_base_url_com_o_modelo_e_os_limites(cliente, pedidos):
    texto = cliente.completar(CHAT)

    assert texto == "Oie! Tudo bem?"
    (pedido,) = pedidos
    assert str(pedido.url) == "https://provedor.exemplo/v1/chat/completions"
    assert pedido.headers["authorization"] == "Bearer chave-teste"
    corpo = json.loads(pedido.content)
    assert corpo["model"] == "modelo-teste"
    assert corpo["temperature"] == TEMPERATURA == 0.3
    assert corpo["max_completion_tokens"] == MAX_TOKENS_SAIDA == 500
    # Sem ferramentas nem esforço configurado, os campos nem vão: há provedor
    # que recusa tools vazio ou reasoning_effort em modelo que não raciocina.
    assert "tools" not in corpo and "tool_choice" not in corpo
    assert "reasoning_effort" not in corpo


def test_reasoning_effort_vai_quando_configurado(pedidos):
    def responder(pedido):
        pedidos.append(pedido)
        return httpx2.Response(200, json=resposta_do_chat("Oie!"))

    config = ConfiguracaoLLM(CONFIG.base_url, CONFIG.api_key, CONFIG.model, reasoning_effort="medium")
    ClienteChat(config, http_client=httpx2.Client(transport=httpx2.MockTransport(responder))).completar(CHAT)

    assert json.loads(pedidos[0].content)["reasoning_effort"] == "medium"


def test_esforco_da_leitura_vale_so_para_a_chamada_dela(pedidos, monkeypatch):
    def responder(pedido):
        pedidos.append(pedido)
        return httpx2.Response(200, json=resposta_do_chat("Oie!"))

    monkeypatch.setenv("LLM_REASONING_EFFORT_LEITURA", "medium")
    config = ConfiguracaoLLM(CONFIG.base_url, CONFIG.api_key, CONFIG.model, reasoning_effort="low")
    cliente = ClienteChat(config, http_client=httpx2.Client(transport=httpx2.MockTransport(responder)))
    cliente.chamar(CHAT, esforco=esforco_da_leitura())
    cliente.chamar(CHAT)

    assert [json.loads(p.content)["reasoning_effort"] for p in pedidos] == ["medium", "low"]
    assert esforco_da_leitura({}) is None


def test_ferramentas_vao_como_tools_e_tool_choice_e_o_tool_call_volta(pedidos):
    ferramenta = {
        "type": "function",
        "function": {"name": "consultar_horario", "parameters": {"type": "object", "properties": {}}},
    }
    chamada = {"id": "call_1", "type": "function", "function": {"name": "consultar_horario", "arguments": "{}"}}

    def responder(pedido):
        pedidos.append(pedido)
        return httpx2.Response(200, json=resposta_do_chat(None, "tool_calls", [chamada]))

    mensagem = cliente_com(responder).chamar(CHAT, [ferramenta], "required")

    corpo = json.loads(pedidos[0].content)
    assert corpo["tools"] == [ferramenta]
    assert corpo["tool_choice"] == "required"
    assert mensagem.tool_calls[0].function.name == "consultar_horario"


def test_log_tem_tokens_e_latencia_sem_o_texto(cliente, capsys):
    cliente.completar(CHAT)

    log = capsys.readouterr().out
    assert log.startswith("IA: tokens_entrada=812 tokens_saida=41 latencia_ms=")
    assert "apartamento" not in log
    assert "Oie" not in log


AMBIENTE = {
    "LLM_BASE_URL": "https://provedor.exemplo/v1",
    "LLM_API_KEY": "chave",
    "LLM_MODEL": "modelo",
}


def test_ler_configuracao():
    assert ler_configuracao(AMBIENTE) == ConfiguracaoLLM(
        "https://provedor.exemplo/v1/", "chave", "modelo", HISTORICO_PADRAO
    )


def test_base_url_aceita_com_ou_sem_barra_no_fim():
    assert ler_configuracao({**AMBIENTE, "LLM_BASE_URL": "https://provedor.exemplo/v1/"}).base_url == (
        "https://provedor.exemplo/v1/"
    )


@pytest.mark.parametrize("variavel", list(AMBIENTE))
def test_variavel_faltando_derruba_a_subida_com_o_nome_dela(variavel):
    with pytest.raises(RuntimeError, match=variavel):
        ler_configuracao({**AMBIENTE, variavel: " "})


def test_erro_de_configuracao_nao_mostra_a_chave():
    with pytest.raises(RuntimeError) as erro:
        ler_configuracao({**AMBIENTE, "LLM_API_KEY": "segredo-123", "LLM_MODEL": ""})
    assert "segredo-123" not in str(erro.value)
    assert "segredo-123" not in repr(ler_configuracao({**AMBIENTE, "LLM_API_KEY": "segredo-123"}))


def test_base_url_sem_https_derruba_a_subida():
    with pytest.raises(RuntimeError, match="LLM_BASE_URL"):
        ler_configuracao({**AMBIENTE, "LLM_BASE_URL": "provedor.exemplo/v1"})


def test_reasoning_effort_e_opcional():
    assert ler_configuracao(AMBIENTE).reasoning_effort is None
    assert ler_configuracao({**AMBIENTE, "LLM_REASONING_EFFORT": " medium "}).reasoning_effort == "medium"


def test_limite_do_historico():
    assert ler_limite_historico({}) == HISTORICO_PADRAO == 30
    assert ler_limite_historico({"LLM_MAX_HISTORY_MESSAGES": " 4 "}) == 4
    assert ler_configuracao({**AMBIENTE, "LLM_MAX_HISTORY_MESSAGES": "6"}).max_historico == 6


@pytest.mark.parametrize("valor", ["0", "-2", "dez"])
def test_limite_do_historico_invalido_derruba_a_subida(valor):
    with pytest.raises(RuntimeError, match="LLM_MAX_HISTORY_MESSAGES"):
        ler_configuracao({**AMBIENTE, "LLM_MAX_HISTORY_MESSAGES": valor})


@pytest.mark.parametrize("motivo", ["length", "content_filter"])
def test_resposta_cortada_ou_filtrada_nao_volta_como_texto(motivo):
    cliente = cliente_com(lambda pedido: httpx2.Response(200, json=resposta_do_chat("Oie! Você já fez", motivo)))

    with pytest.raises(RespostaIncompleta, match=motivo):
        cliente.completar(CHAT)


def test_429_vira_limite_de_requisicoes():
    cliente = cliente_com(
        lambda pedido: httpx2.Response(
            429,
            headers=SEM_ESPERA,
            json={"error": {"code": "RateLimitReached", "message": "Rate limit"}},
        )
    )

    with pytest.raises(LimiteDoProvedor) as erro:
        cliente.completar(CHAT)
    assert (erro.value.motivo, erro.value.status, erro.value.mensagens) == ("limite_de_requisicoes", 429, 1)


def test_429_passageiro_responde_na_quarta_tentativa():
    respostas = [httpx2.Response(429, headers=SEM_ESPERA, json={"error": {"message": "limite"}}) for _ in range(3)]
    respostas.append(httpx2.Response(200, json=resposta_do_chat("Oie!")))

    assert cliente_com(lambda pedido: respostas.pop(0)).completar(CHAT) == "Oie!"
    assert respostas == []


@pytest.mark.parametrize(
    "status, corpo",
    [
        (413, {"error": {"code": "tokens_limit_reached", "message": "Request body too large"}}),
        (400, {"error": {"code": "context_length_exceeded", "message": "too many tokens"}}),
        (400, {"code": "tokens_limit_reached", "message": "too many tokens"}),
    ],
)
def test_pedido_grande_demais(status, corpo):
    cliente = cliente_com(lambda pedido: httpx2.Response(status, json=corpo))

    with pytest.raises(LimiteDoProvedor) as erro:
        cliente.completar(CHAT)
    assert (erro.value.motivo, erro.value.status) == ("pedido_grande_demais", status)


def test_outro_400_continua_sendo_erro_da_api():
    cliente = cliente_com(lambda pedido: httpx2.Response(400, json={"error": {"code": "invalid_value"}}))

    with pytest.raises(Exception) as erro:
        cliente.completar(CHAT)
    assert not isinstance(erro.value, LimiteDoProvedor)


# --- métricas do turno ----------------------------------------------------------------


def test_cada_chamada_anota_tokens_e_latencia_no_turno(cliente):
    from app.metricas import Consumo, medir

    consumo = Consumo()
    with medir(consumo):
        cliente.completar(CHAT)
        cliente.completar(CHAT)

    assert (consumo.modelo, consumo.chamadas, consumo.tokens_entrada, consumo.tokens_saida) == ("modelo-teste", 2, 1624, 82)
    assert consumo.latencia_ms >= 0


def test_chamada_recusada_por_limite_tambem_conta_no_turno():
    from app.metricas import Consumo, medir

    tentativas = []

    def recusar(pedido):
        tentativas.append(pedido)
        return httpx2.Response(429, headers=SEM_ESPERA, json={"error": {"message": "limite"}})

    cliente = cliente_com(recusar)
    consumo = Consumo()
    with medir(consumo), pytest.raises(LimiteDoProvedor):
        cliente.completar(CHAT)

    # max_retries=3: as novas tentativas ficam dentro da mesma chamada do SDK.
    assert len(tentativas) == 1 + MAX_TENTATIVAS_EXTRAS == 4
    assert (consumo.chamadas, consumo.tokens_entrada, consumo.tokens_saida) == (1, 0, 0)
