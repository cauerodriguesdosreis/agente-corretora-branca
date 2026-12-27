"""Texto quebrado da IA: reticências soltas, "Oops", balão sem nada escrito.

O modelo às vezes se perde e devolve "RG", "...", "... Oops! ... … …", e o
check_outbound não vê nada de errado: não há preço nem promessa ali. Aqui só
se olha a forma do texto, nunca o assunto.
"""

import re
import unicodedata

_LINHA_EM_BRANCO = re.compile(r"\n\s*\n")
# Dois grupos seguidos ("... …") ou pontos demais. "Hmm... entendi" tem um só.
_RETICENCIAS_REPETIDAS = re.compile(r"(?:\.{3,}|…)\s*(?:\.{3,}|…)")
_LINHA_SO_DE_PONTOS = re.compile(r"^[ \t]*(?:\.+|…)[ \t]*$", re.MULTILINE)
_OOPS = re.compile(r"\bo{2,}ps\b", re.IGNORECASE)
# Frase com a pontuação e o emoji do fim.
_FRASE = re.compile(r"[^.!?…]+[.!?…]*[^\w\s.!?…]*\s*|[.!?…]+\s*")
# Terminar numa destas é frase cortada no meio.
_PALAVRA_DE_LIGACAO = frozenset(
    "a o as os e ou de do da dos das em no na nos nas um uma com para pra por que se seu sua voce".split()
)


def texto_quebrado(texto: str) -> bool:
    """Algum balão do texto não dá para mandar ao lead. Texto vazio não conta."""
    if _RETICENCIAS_REPETIDAS.search(texto) or _LINHA_SO_DE_PONTOS.search(texto) or _OOPS.search(texto):
        return True
    return any(not _tem_conteudo(balao) for balao in _LINHA_EM_BRANCO.split(texto) if balao.strip())


def trecho_legivel(texto: str) -> str:
    """O texto sem os pedaços quebrados e sem as linhas que não são frase inteira."""
    linhas = []
    for linha in texto.split("\n"):
        if texto_quebrado(linha):
            linha = "".join(f for f in _FRASE.findall(linha) if not texto_quebrado(f)).strip()
        if _frase_inteira(linha):
            linhas.append(linha.strip())
    return "\n".join(linhas)


def _tem_conteudo(balao: str) -> bool:
    """Tem letra, número ou, sozinho, emoji ("😊" é resposta; "?" e "—" não)."""
    return any(c.isalnum() or (ord(c) > 0x2000 and unicodedata.category(c) == "So") for c in balao)


def _frase_inteira(linha: str) -> bool:
    """Termina em pontuação ou emoji; sem isso, só com três palavras e sem parar numa de ligação."""
    linha = linha.strip()
    palavras = re.findall(r"\w+", unicodedata.normalize("NFKD", linha).encode("ascii", "ignore").decode().lower())
    if not palavras:
        return False
    if linha[-1] in ".!?:" or unicodedata.category(linha[-1]) in ("So", "Sk", "Mn"):
        return True
    return len(palavras) >= 3 and palavras[-1] not in _PALAVRA_DE_LIGACAO
