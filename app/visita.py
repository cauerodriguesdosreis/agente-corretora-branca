"""Pedido de visita com todas as letras, lido pelo código.

A "quero visitar o plantão" a IA respondia com a pergunta 1 e, na
insistência, com a explicação do programa. Duas leituras da mesma frase:
pede_visita (o lead pediu, mesmo com outra coisa junto) recusa a
explicação; so_pede_visita (pediu e não disse mais nada) deixa o código
perguntar o período sem a IA. Na dúvida, não é pedido: segue para a IA.
"""

import re
from collections.abc import Sequence

from app.ficha import INCERTO, OUTRA_PESSOA, oracoes

_LUGAR = r"(plantao|plantoes|stand)( de vendas?)?"
_IMOVEL = r"(apartamento|apto|ape|imovel|lancamento|decorado|empreendimento)"
_ARTIGO = r"(o|os|a|ao|aos|no|nos|um|esse|este|ate o)"
_PEDIDO = re.compile(
    r"\b(quero|queria|gostaria de|prefiro|preferia|vou querer)( (so|muito|mesmo|primeiro|antes))?( ir)?"
    r" ("
    rf"visitar( ({_ARTIGO} )?({_LUGAR}|{_IMOVEL})| voces)?"
    rf"|((marcar|agendar|fazer|combinar) )?((a|uma|minha) )?visita( {_ARTIGO} ({_LUGAR}|{_IMOVEL}))?"
    rf"|(conhecer|ver) ({_ARTIGO} )?{_LUGAR}"
    rf"|(?<=ir )({_ARTIGO} ){_LUGAR}"
    r"|conhecer pessoalmente"
    r")(?= |$)( (pessoalmente|primeiro|antes|mesmo|sim|logo))*"
)
# "Queria visitar" é pedido educado, mas também conta o que não deu certo.
_NAO_DEU_CERTO = re.compile(
    r"\bqueria\b.*\b(nao (deu|consegui|pude|fui|rolou)|desisti|acabei)\b|\b(outra vez|na epoca|ano passado)\b.*\bqueria\b"
)
# "Quero visitar com minha esposa": quem visita é o lead.
_ACOMPANHANTE = re.compile(rf"\b(com|e) ((o|a) )?(meu|minha) {OUTRA_PESSOA.pattern}")
# O que pode vir em volta do pedido sem ser outro assunto. "Primeiro" sozinho
# fica de fora: é resposta à pergunta 1.
_NEUTRO = re.compile(
    r"\b(bom dia|boa tarde|boa noite|tudo bem|tudo bom|por favor|pode ser|pode sim|pode falar|na verdade|ta bom|ta joia"
    r"|oi|oie|ola|opa|sim|ok|okay|certo|claro|beleza|blz|perfeito|maravilha|legal|otimo|entao|eu|pfv|pf|obrigad[oa]|obg)\b"
)


def pede_visita(texto: str | None) -> bool:
    """O lead pede a visita em primeira pessoa, mesmo com outro assunto junto.

    Negação, dúvida ("acho que", "se der"), passado e visita de outra pessoa
    não contam.
    """
    partes = [oracao for oracao, _ in oracoes(texto or "")]
    if _NAO_DEU_CERTO.search(" ".join(partes)):
        return False
    return any(
        _PEDIDO.search(parte)
        and not INCERTO.search(parte)
        and not OUTRA_PESSOA.search(_ACOMPANHANTE.sub(" ", parte))
        for parte in partes
    )


def so_pede_visita(mensagens: Sequence[str | None]) -> bool:
    """Uma das mensagens pede a visita e nenhuma traz pergunta nem outro assunto.

    Lista de permissão: qualquer palavra fora do pedido e dos cumprimentos
    (dia, plantão pelo nome, renda) deixa a resposta com a IA.
    """
    return any(pede_visita(texto) for texto in mensagens) and all(
        texto and "?" not in texto and _sem_outro_assunto(texto) for texto in mensagens
    )


def _sem_outro_assunto(texto: str) -> bool:
    return not any(_NEUTRO.sub(" ", _PEDIDO.sub(" ", parte)).strip() for parte, _ in oracoes(texto))
