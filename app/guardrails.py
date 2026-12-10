"""Deterministic guardrails for the Branca agent.

These checks run outside the LLM, so a bad generation cannot break the
business rules. The LLM decides *how* to talk; this module decides what
must never be said and when a human has to take over.

Three rules from the v1 spec:

1. Outbound stop rule: the agent never talks about prices, installments,
   down payments or credit estimates. That negotiation belongs to the broker.
2. Inbound hand-off: name restrictions, self-employed income and documents
   sent by the client go straight to the broker.
3. Service hours: the agent holds full conversations from 06:00 to 21:00
   (Sao Paulo time). Outside that window it only sends a welcome message.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, time
from enum import Enum
from zoneinfo import ZoneInfo

SAO_PAULO = ZoneInfo("America/Sao_Paulo")
SERVICE_START = time(6, 0)
SERVICE_END = time(21, 0)


def normalize(text: str) -> str:
    """Lowercase and strip accents, so "Restrição" and "restricao" match."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


# --- Rule 1: outbound stop rule ------------------------------------------

# Each pattern is matched against normalized text (lowercase, no accents).
PRICE_OR_CREDIT_PATTERNS: dict[str, str] = {
    "currency_amount": r"r\$\s*\d",
    "amount_in_words": r"\b\d[\d.,]*\s*(mil|reais)\b",
    "price_word": r"\b(preco|precos|valor|valores|tabela de precos?)\b",
    "installment": r"\bparcelas?\b",
    "down_payment_amount": r"\bentrada de\s*(r\$|\d)",
    "subsidy": r"\bsubsidios?\b",
    "credit_estimate": r"\b(consegue|pode|vai) financiar\b|\bcredito aprovado\b|\b(tem|teria) direito a\b",
}


@dataclass(frozen=True)
class OutboundCheck:
    allowed: bool
    rule: str | None = None


def check_outbound(reply: str) -> OutboundCheck:
    """Block a reply that mentions prices or estimates credit.

    Conservative on purpose: a false positive only swaps the reply for a
    safe hand-off message; a false negative breaks the stop rule.
    """
    text = normalize(reply)
    for rule, pattern in PRICE_OR_CREDIT_PATTERNS.items():
        if re.search(pattern, text):
            return OutboundCheck(allowed=False, rule=rule)
    return OutboundCheck(allowed=True)


# --- Rule 2: inbound hand-off ---------------------------------------------


class HandoffReason(str, Enum):
    NAME_RESTRICTION = "name_restriction"
    SELF_EMPLOYED = "self_employed"
    DOCUMENTS = "documents"


HANDOFF_PATTERNS: dict[HandoffReason, str] = {
    HandoffReason.NAME_RESTRICTION: (
        r"\bnome\s+(ta\s+|esta\s+)?(sujo|negativado|restrito)\b|\bnegativad[oa]\b"
        r"|\brestri(cao|coes)\b|\bspc\b|\bserasa\b"
    ),
    HandoffReason.SELF_EMPLOYED: (
        r"\bautonom[oa]\b|\bmei\b|\binformal\b|\bsem (registro|carteira)\b|\bfaco bicos?\b"
    ),
    # Sending documents hands off; asking which documents are needed does not.
    HandoffReason.DOCUMENTS: (
        r"\b(segue|seguem|enviei|mandei|vou mandar|vou enviar|to mandando|estou mandando|estou enviando)\b"
        r".*\b(documentos?|rg|cpf|holerites?|comprovantes?|extratos?|ctps|carteira de trabalho)\b"
    ),
}


def check_inbound(message: str, has_attachment: bool = False) -> HandoffReason | None:
    """Return why the broker must take over, or None if the agent continues."""
    if has_attachment:
        return HandoffReason.DOCUMENTS
    text = normalize(message)
    for reason, pattern in HANDOFF_PATTERNS.items():
        if re.search(pattern, text):
            return reason
    return None


# --- Rule 3: service hours --------------------------------------------------


def within_service_hours(moment: datetime) -> bool:
    """True from 06:00 to 20:59 in Sao Paulo, whatever timezone `moment` is in."""
    if moment.tzinfo is None:
        raise ValueError("moment must be timezone-aware")
    local = moment.astimezone(SAO_PAULO).time()
    return SERVICE_START <= local < SERVICE_END
