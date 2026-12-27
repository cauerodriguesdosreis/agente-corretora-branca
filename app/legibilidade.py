"""Texto quebrado da IA, visto só pela estrutura: pontuação solta no lugar de palavras.

O modelo às vezes se perde e devolve "RG", "...", "... Eita! ... … …", e o
check_outbound não vê nada de errado: não há preço nem promessa ali. Nenhuma
palavra é procurada aqui: o que conta é o balão ter mais pontuação do que
letras e números, ou nenhuma letra.
"""

import re
import unicodedata

_LINHA_EM_BRANCO = re.compile(r"\n\s*\n")
# "Ok..." e "Sim!!!" são uma palavra e um sinal, não um sinal a cada caractere.
_PONTUACAO_DA_PALAVRA = re.compile(r"(?<=\w)[.!?]+")
_PONTOS_SOLTOS = re.compile(r"(?<!\S)[.…]+(?!\S)")
# Entre duas frases: depois de "!", "?" ou emoji, e de ponto só se a palavra tem
# três letras ou mais, para "Av. Guido Caloi" não virar duas.
_ENTRE_FRASES = re.compile(r"(?<=[!?])\s+|(?<=\w{3}[.…])\s+|(?<=[\u2600-\u27bf\ufe0f\U0001f000-\U0001faff])\s+(?=\w)")
# Terminar numa destas é frase cortada no meio.
_PALAVRA_DE_LIGACAO = frozenset(
    "a o as os e ou de do da dos das em no na nos nas um uma com para pra por que se seu sua voce".split()
)


def texto_quebrado(texto: str) -> bool:
    """Algum balão do texto não dá para mandar ao lead. Texto vazio não conta."""
    return any(_balao_quebrado(balao) for balao in _LINHA_EM_BRANCO.split(texto) if balao.strip())


def _balao_quebrado(balao: str) -> bool:
    # NFKC: "…" vira "...", e os dois contam igual.
    balao = _PONTUACAO_DA_PALAVRA.sub(".", unicodedata.normalize("NFKC", balao))
    escritos = sum(c.isalnum() for c in balao)
    if not escritos:
        # Sem nada escrito, só emoji é resposta.
        return not any(_e_emoji(c) for c in balao)
    return sum(_e_pontuacao(c) for c in balao) > escritos


def _e_pontuacao(c: str) -> bool:
    return unicodedata.category(c)[0] == "P" or (c.isascii() and unicodedata.category(c)[0] == "S")


def _e_emoji(c: str) -> bool:
    return ord(c) > 0x2000 and unicodedata.category(c) == "So"


def trecho_legivel(texto: str) -> str:
    """Só as linhas do texto que são frase inteira, sem as reticências soltas."""
    linhas = []
    for linha in texto.split("\n"):
        if linha.strip() and not texto_quebrado(linha):
            linha = " ".join(_PONTOS_SOLTOS.sub(" ", linha).split())
            if _frase_inteira(linha):
                linhas.append(linha)
    return "\n".join(linhas)


def sem_perguntas(linha: str) -> str:
    """A linha só com as frases que não são pergunta."""
    return " ".join(f for f in _ENTRE_FRASES.split(linha.strip()) if "?" not in f)


def termina_frase(linha: str) -> bool:
    """A linha acaba em pontuação de fim de frase ou emoji."""
    fim = linha.rstrip()[-1:]
    return bool(fim) and (fim in ".!?:" or unicodedata.category(fim) in ("So", "Sk", "Mn"))


def _frase_inteira(linha: str) -> bool:
    """Duas palavras ou mais, com fim de frase; sem ele, três e sem parar numa de ligação."""
    palavras = re.findall(r"\w+", unicodedata.normalize("NFKD", linha).encode("ascii", "ignore").decode().lower())
    if termina_frase(linha):
        return len(palavras) >= 2
    return len(palavras) >= 3 and palavras[-1] not in _PALAVRA_DE_LIGACAO
