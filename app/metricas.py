"""Métricas de cada turno do atendimento: chamadas à IA, tokens, latência, custo e resultado.

Um turno é uma vez que o atendimento chega à IA ou à passagem de entrada
(app/atendimento.py). Cada um vira uma linha no log e na tabela turnos
(db/schema.sql); a view metricas_conversas soma por conversa. Nada de texto
de mensagem: só números, nomes de ferramentas e o resultado.

O consumo é anotado onde acontece: app/llm.py anota cada chamada à IA e
app/agent.py cada ferramenta, numa ContextVar aberta pelo atendimento com
medir(). asyncio.to_thread copia o contexto para a thread, e o Consumo é o
mesmo objeto, então o que a thread anota chega ao atendimento, inclusive
quando a IA estoura o limite no meio do turno. Fora de medir() (evals,
scripts) as anotações não vão a lugar nenhum.

Variáveis de ambiente (opcionais, lidas por ler_precos):
- LLM_PRICE_INPUT_PER_MILLION e LLM_PRICE_OUTPUT_PER_MILLION: preço por
  milhão de tokens de entrada e de saída, na moeda da fatura do provedor.
  Sem as duas, o custo fica nulo; só uma, ou valor inválido, derruba a subida.
"""

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

RESPONDEU = "respondeu"
PASSOU = "passou"
LIMITE_DO_PROVEDOR = "limite_do_provedor"
ERRO = "erro"
# A IA respondeu (e custou), mas nada saiu: chegou mensagem mais nova, a
# corretora assumiu ou o agente foi desligado. Sem isso, esse custo sumiria
# no meio dos outros resultados.
DESCARTADO = "descartado"
RESULTADOS = (RESPONDEU, PASSOU, LIMITE_DO_PROVEDOR, ERRO, DESCARTADO)

VARIAVEL_PRECO_ENTRADA = "LLM_PRICE_INPUT_PER_MILLION"
VARIAVEL_PRECO_SAIDA = "LLM_PRICE_OUTPUT_PER_MILLION"


@dataclass(frozen=True)
class Precos:
    entrada: float
    saida: float


@dataclass
class Consumo:
    """Soma de todas as chamadas à IA de um turno."""

    modelo: str | None = None
    chamadas: int = 0
    tokens_entrada: int = 0
    tokens_saida: int = 0
    # Soma da latência das chamadas à IA, não do turno: a espera de 6 s e o
    # envio ficam de fora (o tempo até a 1ª resposta está na view).
    latencia_ms: int = 0
    ferramentas: list[str] = field(default_factory=list)

    def custo(self, precos: Precos | None) -> float | None:
        if precos is None:
            return None
        return round((self.tokens_entrada * precos.entrada + self.tokens_saida * precos.saida) / 1_000_000, 6)


_atual: ContextVar[Consumo | None] = ContextVar("consumo_do_turno", default=None)


@contextmanager
def medir(consumo: Consumo) -> Iterator[Consumo]:
    """Anota em `consumo` tudo que a IA e as ferramentas gastarem dentro do bloco."""
    marca = _atual.set(consumo)
    try:
        yield consumo
    finally:
        _atual.reset(marca)


def anotar_chamada(modelo: str | None, tokens_entrada: int, tokens_saida: int, latencia_ms: int) -> None:
    """Uma chamada à IA, com ou sem sucesso (a recusada por limite também conta)."""
    consumo = _atual.get()
    if consumo is None:
        return
    consumo.modelo = modelo or consumo.modelo
    consumo.chamadas += 1
    consumo.tokens_entrada += tokens_entrada
    consumo.tokens_saida += tokens_saida
    consumo.latencia_ms += latencia_ms


def anotar_ferramenta(nome: str) -> None:
    consumo = _atual.get()
    if consumo is not None:
        consumo.ferramentas.append(nome)


def ler_precos(ambiente: Mapping[str, str] | None = None) -> Precos | None:
    """Preços por milhão de tokens, ou None sem as duas variáveis.

    Só uma delas é erro, e não custo pela metade: a conta sairia baixa sem
    ninguém perceber. A mensagem traz o nome da variável, nunca o valor.
    """
    ambiente = os.environ if ambiente is None else ambiente
    brutos = {nome: (ambiente.get(nome) or "").strip() for nome in (VARIAVEL_PRECO_ENTRADA, VARIAVEL_PRECO_SAIDA)}
    if not any(brutos.values()):
        return None
    valores = {}
    for nome, bruto in brutos.items():
        try:
            valor = float(bruto.replace(",", "."))
        except ValueError:
            valor = -1.0
        # valor != valor: NaN.
        if valor < 0 or valor != valor or valor == float("inf"):
            raise RuntimeError(f"{nome} deve ser um número maior ou igual a zero (as duas variáveis de preço vão juntas)")
        valores[nome] = valor
    return Precos(valores[VARIAVEL_PRECO_ENTRADA], valores[VARIAVEL_PRECO_SAIDA])
