"""Quando a retomada (app/retomada.py) pode consultar o banco (ADR 0009).

O Neon só suspende sem consultas, e o plano grátis tem um teto de horas por
mês com o banco ligado: uma busca a cada 30 s o dia inteiro passaria dele, e
o agente pararia até o mês seguinte. A busca só roda depois de algo que possa
ter deixado resposta pela metade: a subida, uma mensagem de lead que o
agente atende, um comando do agente ou um envio. Confirmação de entrega, eco e
evento ignorado não abrem: o movimento do número principal não pode manter o
banco acordado.

Fica na memória do processo, sem banco: um processo novo abre a sua na subida.
"""

import time

SUBIDA_SEGUNDOS = 10 * 60
ATIVIDADE_SEGUNDOS = 5 * 60
# Com resposta aberta que pode sair agora: cobre os 60 s até ela contar como
# parada e mais duas voltas da busca. Cada volta que ainda a vê estende de novo.
PENDENCIA_SEGUNDOS = 2 * 60

_aberta_ate = float("-inf")


def abrir(segundos: float) -> None:
    """Abre ou estende; nunca encurta uma janela já aberta por mais tempo."""
    global _aberta_ate
    _aberta_ate = max(_aberta_ate, _relogio() + segundos)


def aberta() -> bool:
    return _relogio() < _aberta_ate


def _relogio() -> float:
    # Função, e não time.monotonic direto: os testes trocam o relógio.
    return time.monotonic()
