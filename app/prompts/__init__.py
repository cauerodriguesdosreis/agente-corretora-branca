"""Prompt de sistema do agente (app/prompts/sistema.md).

O texto fica num .md separado, e não numa string no código, para a Corretora
Branca poder ler e revisar o prompt sem passar por Python.
"""

from functools import cache
from pathlib import Path

ARQUIVO_SISTEMA = Path(__file__).with_name("sistema.md")


@cache
def prompt_do_sistema() -> str:
    """Lê o prompt uma vez e guarda em memória.

    O main.py chama esta função na subida: se o arquivo sumir do deploy ou
    vier vazio, o servidor nem sobe, em vez de o agente responder sem regras.
    """
    texto = ARQUIVO_SISTEMA.read_text(encoding="utf-8").strip()
    if not texto:
        raise RuntimeError(f"{ARQUIVO_SISTEMA.name} está vazio")
    return texto
