"""Dados da ficha que o lead disse com todas as letras, lidos pelo código.

A IA às vezes não chama registrar_lead ("só no meu nome e sou registrada"
ficou sem composicao_renda e sem vinculo). Aqui entra só o inequívoco e em
primeira pessoa; na dúvida, nada: ficha vazia é melhor que ficha errada. O
que a IA registrar no turno vence (agent.respond).
"""

import re
import unicodedata
from collections.abc import Sequence

_FRASE = re.compile(r"[^.!?;\n]+[.!?;]*")
# Vírgula, "mas" e o "e" que abre outra oração do próprio lead. Os outros "e"
# ficam: "só no meu nome e no da minha esposa", "sou CLT e autônomo". Depois
# de "nao", o "e" é "é" sem acento ("nao e so no meu nome").
_ENTRE_ORACOES = re.compile(
    r",|\b(?:mas|porem)\b"
    r"|(?<!nao )\be (?=(?:(?:eu|ja|hoje|tambem) )*(?:sou|so|somente|apenas|trabalho|ganho|moro|tenho|quero|queria|gostaria|"
    r"preciso|recebo|estou|to|vou|nao)\b)"
)
# Negação, dúvida, condição ou alternativa na mesma oração: não é inequívoco.
_INCERTO = re.compile(r"\b(nao|nem|nunca|se|ou|acho|talvez|sera|quase|caso|quando)\b")
_OUTRA_PESSOA = re.compile(
    r"\b(marido|esposa|esposo|mulher|namorad[oa]|noiv[oa]|companheir[oa]|parceir[oa]|conjuge|mae|pai|pais|irmaos?|irmas?|"
    r"filh[oa]s?|amig[oa]s?|sogr[oa]|ti[oa]|prim[oa]|cunhad[oa]|ele|ela|eles|elas|dele|dela)\b"
)

_SO_NO_MEU_NOME = re.compile(r"\b(so|somente|apenas) (no|em) meu nome\b")
# "O carro está só no meu nome" não é o financiamento.
_OUTRO_ASSUNTO = re.compile(r"\b(esta|ta|tenho|divida|carro|conta|contrato|aluguel)\b")
# Juntar renda, ou a oração que continua com outra pessoa (", com meu marido").
_JUNTA_RENDA = re.compile(r"\b(juntar|juntando|junto|somar|compor)\b|^(e )?(com|no|na|do|da|mais) (o |a )?(meu|minha|nome)\b")

# "Registrada" seguida de lugar ou função pode ser outro registro (MEI, CRECI, cadastro).
_VINCULOS = (
    (re.compile(r"\bsou (clt|registrad[oa](?! (como|no|na|em|ai|com|la)\b))\b"), "clt"),
    (re.compile(r"\bsou autonom[oa]\b"), "autonomo"),
)
_TIPOS_DE_VINCULO = (re.compile(r"\b(clt|registrad[oa])\b"), re.compile(r"\bautonom[oa]\b"))


def dados_inequivocos(mensagens: Sequence[str | None]) -> dict[str, str]:
    """composicao_renda e vinculo ditos nas mensagens novas; vazio se houver qualquer dúvida.

    Valores diferentes para o mesmo campo ("sou CLT", "aliás, sou autônoma")
    também são dúvida: fica para a IA.
    """
    oracoes = [oracao for texto in mensagens if texto for oracao in _oracoes(texto)]
    if any(oracao.startswith("ou ") for oracao, _ in oracoes):
        return {}
    composicoes: set[str] = set()
    vinculos: set[str] = set()
    junta_renda = False
    for oracao, pergunta in oracoes:
        if _INCERTO.search(oracao):
            continue
        junta_renda = junta_renda or bool(_JUNTA_RENDA.search(oracao))
        if pergunta or _OUTRA_PESSOA.search(oracao):
            continue
        if _SO_NO_MEU_NOME.search(oracao) and not _OUTRO_ASSUNTO.search(oracao):
            composicoes.add("individual")
        if all(tipo.search(oracao) for tipo in _TIPOS_DE_VINCULO):
            vinculos.update(("clt", "autonomo"))
        vinculos.update(valor for padrao, valor in _VINCULOS if padrao.search(oracao))
    dados = {}
    if composicoes and not junta_renda:
        dados["composicao_renda"] = "individual"
    if len(vinculos) == 1:
        dados["vinculo"] = vinculos.pop()
    return dados


def _oracoes(texto: str) -> list[tuple[str, bool]]:
    """Orações sem acento e em minúsculas, e se cada uma é a pergunta da frase.

    Só a última oração antes do "?" é pergunta: em "sou autônomo, consigo
    financiar?" o lead afirmou que é autônomo.
    """
    # "é" não é o "e" que separa orações: vira "eh" antes de perder o acento.
    texto = re.sub(r"\bé\b", "eh", unicodedata.normalize("NFC", texto), flags=re.IGNORECASE)
    simples = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()
    oracoes = []
    for frase in _FRASE.findall(simples):
        partes = [" ".join(re.findall(r"[a-z0-9]+", p)) for p in _ENTRE_ORACOES.split(frase)]
        partes = [p for p in partes if p]
        oracoes.extend((p, "?" in frase and i == len(partes) - 1) for i, p in enumerate(partes))
    return oracoes
