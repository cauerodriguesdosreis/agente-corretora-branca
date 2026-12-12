"""Cliente da IA: modelo publicado no Microsoft Foundry, chamado pelo SDK oficial da OpenAI.

O Foundry expõe a API v1 compatível com a OpenAI em <endpoint>/openai/v1/:
o cliente é o OpenAI() comum, com a chave em api_key, sem api-version, e o
"model" é o nome do deployment, não o do modelo no catálogo.
https://learn.microsoft.com/en-us/azure/ai-foundry/openai/api-version-lifecycle

Variáveis de ambiente (lidas por ler_configuracao):
- FOUNDRY_ENDPOINT: https://<recurso>.openai.azure.com ou
  https://<recurso>.services.ai.azure.com (com ou sem /openai/v1 no fim).
- FOUNDRY_API_KEY: chave do recurso.
- FOUNDRY_DEPLOYMENT: nome do deployment do modelo.

Quem usa o cliente (app/agent.py) depende só de ClienteLLM, para os testes
passarem um falso sem rede.
"""

import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

import httpx2
from openai import OpenAI

TEMPERATURA = 0.3
# Até 3 balões de uma ou duas frases cabem com folga em ~300 tokens; o limite
# também corta uma resposta que desande em texto longo.
MAX_TOKENS_SAIDA = 300
# O lead espera no WhatsApp; mais que isso, melhor desistir e não responder
# do que mandar uma resposta minutos depois.
TIMEOUT_SEGUNDOS = 20

VARIAVEIS = ("FOUNDRY_ENDPOINT", "FOUNDRY_API_KEY", "FOUNDRY_DEPLOYMENT")


class RespostaIncompleta(Exception):
    """A IA parou antes de terminar: limite de tokens ou filtro de conteúdo."""


class ClienteLLM(Protocol):
    def completar(self, mensagens: list[dict[str, str]]) -> str:
        """Recebe as mensagens no formato do chat (role/content) e devolve o texto."""
        ...


@dataclass(frozen=True)
class ConfiguracaoFoundry:
    endpoint: str
    api_key: str
    deployment: str

    @property
    def base_url(self) -> str:
        # Aceita o endpoint como o portal mostra (só o host) ou já com /openai/v1.
        base = self.endpoint.rstrip("/")
        if not base.endswith("/openai/v1"):
            base += "/openai/v1"
        return base + "/"


def ler_configuracao(ambiente: Mapping[str, str] | None = None) -> ConfiguracaoFoundry:
    """Lê as variáveis do Foundry. Falta de qualquer uma derruba a subida."""
    ambiente = os.environ if ambiente is None else ambiente
    valores = {nome: (ambiente.get(nome) or "").strip() for nome in VARIAVEIS}
    faltando = [nome for nome, valor in valores.items() if not valor]
    if faltando:
        raise RuntimeError(f"{', '.join(faltando)} não configurada(s)")
    if not valores["FOUNDRY_ENDPOINT"].startswith("https://"):
        raise RuntimeError("FOUNDRY_ENDPOINT deve começar com https://")
    return ConfiguracaoFoundry(
        endpoint=valores["FOUNDRY_ENDPOINT"],
        api_key=valores["FOUNDRY_API_KEY"],
        deployment=valores["FOUNDRY_DEPLOYMENT"],
    )


class ClienteFoundry:
    def __init__(self, config: ConfiguracaoFoundry, http_client: httpx2.Client | None = None):
        self._deployment = config.deployment
        self._cliente = OpenAI(
            base_url=config.base_url,
            api_key=config.api_key,
            timeout=TIMEOUT_SEGUNDOS,
            # Uma nova tentativa cobre um 429 ou 5xx passageiro do Foundry sem
            # deixar o lead esperando demais.
            max_retries=1,
            http_client=http_client,
        )

    def completar(self, mensagens: list[dict[str, str]]) -> str:
        inicio = time.perf_counter()
        resposta = self._cliente.chat.completions.create(
            model=self._deployment,
            messages=mensagens,
            temperature=TEMPERATURA,
            max_completion_tokens=MAX_TOKENS_SAIDA,
        )
        latencia_ms = round((time.perf_counter() - inicio) * 1000)
        uso = resposta.usage
        # Só números: o texto da conversa nunca vai para os logs do Render.
        print(
            f"IA: tokens_entrada={uso.prompt_tokens if uso else '?'} "
            f"tokens_saida={uso.completion_tokens if uso else '?'} latencia_ms={latencia_ms}"
        )
        escolha = resposta.choices[0]
        # "length": cortada no meio de uma frase, talvez sem a pergunta que
        # leva ao próximo passo. "content_filter": o Foundry barrou o texto.
        # Nenhuma das duas vai para o lead; quem chama trata como falha.
        if escolha.finish_reason in ("length", "content_filter"):
            raise RespostaIncompleta(escolha.finish_reason)
        return escolha.message.content or ""


_padrao: ClienteFoundry | None = None


def cliente_padrao() -> ClienteFoundry:
    """Cliente das variáveis de ambiente, criado na primeira chamada e reaproveitado."""
    global _padrao
    if _padrao is None:
        _padrao = ClienteFoundry(ler_configuracao())
    return _padrao
