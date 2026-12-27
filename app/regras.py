"""Regras de negócio que a Corretora Branca aprova, cada uma num lugar só.

Mudar uma regra é mudar uma linha aqui; nada disso vai para o prompt da IA,
que só lê o que o lead disse (app/leitura.py).
"""

from dataclasses import dataclass

from app.guardrails import HandoffReason

# Quem está na compra. Dúvida sobre de quem é o fato passa: na dúvida, a
# corretora olha.
NA_COMPRA = frozenset({"lead", "compra_junto", "incerto"})
SO_O_LEAD = frozenset({"lead", "incerto"})


@dataclass(frozen=True)
class Passagem:
    motivo: HandoffReason
    modos: frozenset[str]
    pessoas: frozenset[str] = NA_COMPRA


def _passa(motivo: HandoffReason, *modos: str, pessoas: frozenset[str] = NA_COMPRA) -> Passagem:
    return Passagem(motivo, frozenset(modos), pessoas)


# Sinal -> quando ele passa a conversa. Modo fora da lista não passa ("nega", sempre).
# A ordem é a de prioridade, se a mensagem trouxer mais de um.
PASSAGENS: dict[str, Passagem] = {
    # Aguardando aprovação: "passado" (dívida já resolvida também passa) e a
    # situação de quem compra junto (NA_COMPRA), nas quatro primeiras.
    "restricao": _passa(HandoffReason.NAME_RESTRICTION, "afirma", "pergunta", "incerto", "passado"),
    # Aguardando aprovação: "passado" (já teve imóvel e vendeu também passa).
    "tem_imovel": _passa(HandoffReason.SPECIAL_CASE, "afirma", "pergunta", "incerto", "passado"),
    "renda_especial": _passa(HandoffReason.SPECIAL_CASE, "afirma", "pergunta", "incerto"),
    # MEI com baixa ("passado") não passa.
    "mei": _passa(HandoffReason.MEI, "afirma", "pergunta", "incerto"),
    "pede_pessoa": _passa(HandoffReason.HUMAN_REQUEST, "afirma", "pergunta", "incerto", pessoas=SO_O_LEAD),
    # Aguardando aprovação: "depois" (promessa de mandar) não passa, o agente continua.
    "documentos": _passa(HandoffReason.DOCUMENTS, "afirma", "incerto"),
    "irritacao": _passa(HandoffReason.ANGRY, "afirma", "incerto", pessoas=SO_O_LEAD),
}


def motivo_da_passagem(sinal: str, modo: str, de_quem: str) -> HandoffReason | None:
    """O motivo, se este sinal passa a conversa para a corretora; None se não passa."""
    regra = PASSAGENS.get(sinal)
    if regra is None or modo not in regra.modos or de_quem not in regra.pessoas:
        return None
    return regra.motivo
