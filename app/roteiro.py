"""Roteiro inicial da corretora: abertura e explicação, montadas dos textos de roteiro.md.

Os textos são fixos (app/prompts/roteiro.md) e saem pelo código, nunca pela
IA, fora do MAX_BALOES. Aqui só se escolhem a saudação pela hora, o primeiro
nome do lead e o trecho do anúncio.
"""

import re
import unicodedata
from collections.abc import Sequence
from datetime import datetime
from functools import cache
from pathlib import Path

from app.guardrails import SAO_PAULO
from app.prompts import BALAO_DO_ANUNCIO, roteiro

ARQUIVO_NOMES = Path(__file__).parent / "dados" / "nomes_proprios.txt"
# Sem nome, "Olá {nome}, {saudacao}!" vira "Olá, boa tarde!".
_CHAVE_DO_NOME = re.compile(r"\s*\{nome\}")


def _dobrar(texto: str) -> str:
    return unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower().strip()


@cache
def nomes_proprios() -> frozenset[str]:
    """Primeiros nomes de nomes_proprios.txt, sem acento e em minúsculas."""
    linhas = ARQUIVO_NOMES.read_text(encoding="utf-8").splitlines()
    nomes = frozenset(_dobrar(l) for l in linhas if l.strip() and not l.lstrip().startswith("#"))
    if not nomes:
        raise RuntimeError(f"{ARQUIVO_NOMES.name} está vazio")
    return nomes


def primeiro_nome(perfil: str | None) -> str | None:
    """Primeiro nome do perfil do WhatsApp, só se for um nome próprio da lista.

    Perfil de loja ("Loja da Ana"), frase ("Deus é Fiel") ou emoji não vira
    "Olá Loja": melhor sem nome que com um errado. Só a primeira letra em
    maiúscula ("ERICK" vira "Erick").
    """
    if not isinstance(perfil, str) or not perfil.split():
        return None
    primeiro = perfil.split()[0]
    if not primeiro.isalpha() or _dobrar(primeiro) not in nomes_proprios():
        return None
    return primeiro[:1].upper() + primeiro[1:].lower()


def saudacao(momento: datetime) -> str:
    """Bom dia até 11h59, boa tarde até 17h59 e boa noite depois, na hora de São Paulo."""
    hora = momento.astimezone(SAO_PAULO).hour
    if hora < 12:
        return "bom dia"
    if hora < 18:
        return "boa tarde"
    return "boa noite"


def lancamento() -> str:
    """Nome do lançamento do anúncio de agora (bloco lancamento)."""
    return roteiro()["lancamento"][0]


def abertura(nome: str | None, momento: datetime, depois_da_boas_vindas: bool = False) -> list[str]:
    """Balões da abertura. Quem já recebeu a boas-vindas da noite não ouve a apresentação de novo."""
    bloco = "abertura_depois_da_boas_vindas" if depois_da_boas_vindas else "abertura"
    valores = {"saudacao": saudacao(momento), "lancamento": lancamento()}
    if nome:
        return [b.format(nome=nome, **valores) for b in roteiro()[bloco]]
    return [_CHAVE_DO_NOME.sub("", b).format(**valores) for b in roteiro()[bloco]]


def explicacao() -> list[str]:
    """Balões da explicação, com os do anúncio no lugar de {anuncio}."""
    baloes: list[str] = []
    for balao in roteiro()["explicacao"]:
        baloes.extend(roteiro()["anuncio"] if balao == BALAO_DO_ANUNCIO else [balao])
    return baloes


def ultimo_balao_da_abertura() -> set[str]:
    """A pergunta que fecha a abertura ("Podemos conversar por aqui?"), nos dois blocos."""
    return {roteiro()["abertura"][-1], roteiro()["abertura_depois_da_boas_vindas"][-1]}


def explicacao_enviada(textos: Sequence[str | None]) -> bool:
    """A explicação já saiu nesta conversa: o primeiro balão dela está entre os textos do agente."""
    return explicacao()[0] in textos
