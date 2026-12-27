"""Cliente da IA: qualquer provedor com a API de Chat Completions da OpenAI, pelo SDK oficial.

O provedor muda só por variável de ambiente, sem mexer no código: o cliente
é o OpenAI() comum, apontado para a base_url do provedor.

Variáveis de ambiente (lidas por ler_configuracao):
- LLM_BASE_URL: URL base da API compatível com a OpenAI (https://...), a
  parte antes de /chat/completions.
- LLM_API_KEY: chave do provedor.
- LLM_MODEL: nome do modelo (ou do deployment) que vai no campo "model".
- LLM_MAX_HISTORY_MESSAGES (opcional, padrão 30): quantas mensagens
  anteriores da conversa vão para a IA.
- LLM_REASONING_EFFORT (opcional): vai como reasoning_effort, para modelos
  que raciocinam antes de responder (ex.: "medium" no gpt-oss do Groq). Vazio,
  o campo nem vai: há provedor e modelo que recusam.
- LLM_REASONING_EFFORT_LEITURA (opcional): o mesmo, só para a leitura dos
  sinais do lead (app/leitura.py). Vazio, vale LLM_REASONING_EFFORT.

Quem usa o cliente (app/agent.py) depende só de ClienteLLM, para os testes
passarem um falso sem rede.
"""

import os
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx2
import openai
from openai import OpenAI

from app import metricas

TEMPERATURA = 0.3
# Até 3 balões de uma ou duas frases cabem em ~300 tokens; os outros ~200
# são para o raciocínio de um modelo que pensa com esforço "medium" (a lista
# de documentos também é maior que um balão comum). O limite ainda corta uma
# resposta que desande em texto longo.
MAX_TOKENS_SAIDA = 500
# O lead espera no WhatsApp; mais que isso, melhor desistir e não responder
# do que mandar uma resposta minutos depois.
TIMEOUT_SEGUNDOS = 20
# Novas tentativas do SDK para 429, 5xx, 408, 409, timeout e queda de conexão:
# o limite por minuto do provedor costuma passar em segundos, e com uma só o
# lead ficava sem resposta. O SDK espera 0,5 s, 1 s e 2 s entre elas, ou o que
# o provedor pedir em Retry-After, até 2 min. Pior caso de uma chamada: 4
# tentativas de 20 s + 3,5 s = 83,5 s sem Retry-After; com 2 min pedidos nas
# três, 440 s. Um turno faz até 4 chamadas (rodadas de ferramentas, a só de
# registro e a resposta).
MAX_TENTATIVAS_EXTRAS = 3

VARIAVEIS = ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL")
VARIAVEL_HISTORICO = "LLM_MAX_HISTORY_MESSAGES"
VARIAVEL_RACIOCINIO = "LLM_REASONING_EFFORT"
VARIAVEL_RACIOCINIO_LEITURA = "LLM_REASONING_EFFORT_LEITURA"
# Planos grátis limitam a entrada por requisição (8000 tokens em alguns). O
# prompt de sistema vai sempre; o que cresce com a conversa é o histórico.
# 30 mensagens curtas de WhatsApp cobrem a qualificação inteira (com 10, a IA
# esquecia o que o lead disse no começo) e ainda cabem ao lado dele. Se um
# plano recusar, vira LimiteDoProvedor e o valor baixa pela variável.
HISTORICO_PADRAO = 30

# Códigos que os provedores compatíveis com a OpenAI usam para "a entrada
# passou do limite do modelo ou do plano".
_CODIGOS_GRANDE_DEMAIS = ("context_length_exceeded", "tokens_limit_reached", "string_above_max_length")


class RespostaIncompleta(Exception):
    """A IA parou antes de terminar: limite de tokens ou filtro de conteúdo."""


class LimiteDoProvedor(Exception):
    """O provedor recusou o pedido por limite do plano, não por erro nosso.

    motivo: "limite_de_requisicoes" (429) ou "pedido_grande_demais" (entrada
    acima do limite de tokens). Quem chama registra no log e não responde:
    nada de resposta inventada para o lead.
    """

    def __init__(self, motivo: str, status: int | None, mensagens: int):
        super().__init__(motivo)
        self.motivo = motivo
        self.status = status
        self.mensagens = mensagens


class ClienteLLM(Protocol):
    def completar(self, mensagens: list[dict[str, str]]) -> str:
        """Recebe as mensagens no formato do chat (role/content) e devolve o texto."""
        ...

    def chamar(
        self,
        mensagens: Sequence[dict[str, Any]],
        ferramentas: Sequence[dict[str, Any]] | None = None,
        escolha_ferramenta: str | dict[str, Any] | None = None,
        *,
        max_tokens: int = MAX_TOKENS_SAIDA,
        temperatura: float = TEMPERATURA,
        esforco: str | None = None,
    ) -> Any:
        """Uma chamada com ferramentas; devolve a message (content e tool_calls)."""
        ...


@dataclass(frozen=True)
class ConfiguracaoLLM:
    base_url: str
    # repr=False: um print ou traceback com a configuração não expõe a chave.
    api_key: str = field(repr=False)
    model: str
    max_historico: int = HISTORICO_PADRAO
    # Em modelos que raciocinam, o raciocínio conta em MAX_TOKENS_SAIDA: sem
    # limitar o esforço, ele come o orçamento e a resposta sai cortada.
    reasoning_effort: str | None = None


def ler_limite_historico(ambiente: Mapping[str, str] | None = None) -> int:
    """LLM_MAX_HISTORY_MESSAGES, ou 30 se ausente. Valor inválido derruba a subida."""
    ambiente = os.environ if ambiente is None else ambiente
    bruto = (ambiente.get(VARIAVEL_HISTORICO) or "").strip()
    if not bruto:
        return HISTORICO_PADRAO
    try:
        valor = int(bruto)
    except ValueError:
        valor = 0
    if valor < 1:
        raise RuntimeError(f"{VARIAVEL_HISTORICO} deve ser um inteiro maior que zero")
    return valor


def esforco_da_leitura(ambiente: Mapping[str, str] | None = None) -> str | None:
    ambiente = os.environ if ambiente is None else ambiente
    return (ambiente.get(VARIAVEL_RACIOCINIO_LEITURA) or "").strip() or None


def ler_configuracao(ambiente: Mapping[str, str] | None = None) -> ConfiguracaoLLM:
    """Lê as variáveis da IA. Falta de qualquer uma derruba a subida.

    A mensagem de erro traz o nome da variável, nunca o valor.
    """
    ambiente = os.environ if ambiente is None else ambiente
    valores = {nome: (ambiente.get(nome) or "").strip() for nome in VARIAVEIS}
    faltando = [nome for nome, valor in valores.items() if not valor]
    if faltando:
        raise RuntimeError(f"{', '.join(faltando)} não configurada(s)")
    if not valores["LLM_BASE_URL"].startswith("https://"):
        raise RuntimeError("LLM_BASE_URL deve começar com https://")
    return ConfiguracaoLLM(
        base_url=valores["LLM_BASE_URL"].rstrip("/") + "/",
        api_key=valores["LLM_API_KEY"],
        model=valores["LLM_MODEL"],
        max_historico=ler_limite_historico(ambiente),
        reasoning_effort=(ambiente.get(VARIAVEL_RACIOCINIO) or "").strip() or None,
    )


class ClienteChat:
    def __init__(self, config: ConfiguracaoLLM, http_client: httpx2.Client | None = None):
        self._model = config.model
        self._reasoning_effort = config.reasoning_effort
        self._cliente = OpenAI(
            base_url=config.base_url,
            api_key=config.api_key,
            timeout=TIMEOUT_SEGUNDOS,
            max_retries=MAX_TENTATIVAS_EXTRAS,
            http_client=http_client,
        )

    def completar(self, mensagens: list[dict[str, str]]) -> str:
        return self.chamar(mensagens).content or ""

    def chamar(
        self,
        mensagens: Sequence[dict[str, Any]],
        ferramentas: Sequence[dict[str, Any]] | None = None,
        escolha_ferramenta: str | dict[str, Any] | None = None,
        *,
        max_tokens: int = MAX_TOKENS_SAIDA,
        temperatura: float = TEMPERATURA,
        esforco: str | None = None,
    ) -> Any:
        """Uma chamada de Chat Completions; devolve a message (texto e tool_calls).

        ferramentas e escolha_ferramenta vão como tools e tool_choice, no
        formato da OpenAI. esforco troca o reasoning_effort só desta chamada.
        Sem ferramentas, nenhum dos dois campos vai: há
        provedor que recusa tools vazio.
        """
        extras: dict[str, Any] = {}
        if esforco or self._reasoning_effort:
            extras["reasoning_effort"] = esforco or self._reasoning_effort
        if ferramentas:
            extras["tools"] = list(ferramentas)
            if escolha_ferramenta is not None:
                extras["tool_choice"] = escolha_ferramenta

        inicio = time.perf_counter()
        uso = None
        try:
            resposta = self._cliente.chat.completions.create(
                model=self._model,
                messages=list(mensagens),
                temperature=temperatura,
                max_completion_tokens=max_tokens,
                **extras,
            )
            uso = resposta.usage
        except openai.RateLimitError as erro:
            raise LimiteDoProvedor("limite_de_requisicoes", erro.status_code, len(mensagens)) from None
        except openai.APIStatusError as erro:
            if _grande_demais(erro):
                raise LimiteDoProvedor("pedido_grande_demais", erro.status_code, len(mensagens)) from None
            raise
        finally:
            latencia_ms = round((time.perf_counter() - inicio) * 1000)
            # Também na falha: a chamada recusada conta no turno, com os
            # tokens que o provedor informar (nenhum, se recusou).
            metricas.anotar_chamada(
                self._model,
                getattr(uso, "prompt_tokens", None) or 0,
                getattr(uso, "completion_tokens", None) or 0,
                latencia_ms,
            )
        # Só números: o texto da conversa nunca vai para os logs do Render.
        print(
            f"IA: tokens_entrada={uso.prompt_tokens if uso else '?'} "
            f"tokens_saida={uso.completion_tokens if uso else '?'} latencia_ms={latencia_ms}"
        )
        escolha = resposta.choices[0]
        # "length": cortada no meio de uma frase, talvez sem a pergunta que
        # leva ao próximo passo. "content_filter": o provedor barrou o texto.
        # Nenhuma das duas vai para o lead; quem chama trata como falha.
        if escolha.finish_reason in ("length", "content_filter"):
            raise RespostaIncompleta(escolha.finish_reason)
        return escolha.message


def _grande_demais(erro: openai.APIStatusError) -> bool:
    if erro.status_code == 413:
        return True
    corpo = erro.body if isinstance(erro.body, dict) else {}
    # O SDK entrega o "error" de dentro ou o corpo inteiro, conforme o provedor.
    interno = corpo.get("error")
    if isinstance(interno, dict):
        corpo = interno
    return (erro.code or corpo.get("code")) in _CODIGOS_GRANDE_DEMAIS


_padrao: ClienteChat | None = None


def cliente_padrao() -> ClienteChat:
    """Cliente das variáveis de ambiente, criado na primeira chamada e reaproveitado."""
    global _padrao
    if _padrao is None:
        _padrao = ClienteChat(ler_configuracao())
    return _padrao
