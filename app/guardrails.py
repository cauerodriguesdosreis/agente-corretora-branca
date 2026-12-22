"""Deterministic guardrails for the Branca agent.

These checks run outside the LLM, so a bad generation cannot break the
business rules. The LLM decides *how* to talk; this module decides what
must never be said and when a human has to take over.

Three rules from the v1 spec:

1. Outbound hard locks (broker's document 04, "Diretrizes de Comportamento"):
   the agent never states a final price, a discount or a payment term with a
   number, never promises credit approval or what Caixa releases, never gives
   a delivery date and never says anything that sets a contractual
   expectation. Answering a price question with "it depends on what Caixa
   approves, let's start with the analysis" (step 1) is the agent's job, so
   words like "valor", "preço" or "parcela" on their own never block.
2. Inbound hand-off: name restrictions (debts, low score), special cases
   (retired, pensioner, civil servant, already owns a home), MEI, a request
   to talk to a person and documents sent by the client go straight to the
   broker. Other self-employed or informal income does not: the agent asks
   for the documents first, and sending them is what hands off (ADR 0005).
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


# --- Rule 1: outbound hard locks -------------------------------------------

# Building blocks for the patterns below.

# Meses do ano, já sem acento ("marco" = março).
_MONTHS = r"janeiro|fevereiro|marco|abril|maio|junho|julho|agosto|setembro|outubro|novembro|dezembro"

# Números por extenso de dois a novecentos ("um/uma" ficam de fora: confundem com artigo).
_NUMBER_WORDS = (
    r"dois|duas|tres|quatro|cinco|seis|sete|oito|nove|dez|onze|doze|treze|quatorze|catorze|quinze"
    r"|dezesseis|dezessete|dezoito|dezenove|vinte|trinta|quarenta|cinquenta|sessenta|setenta|oitenta|noventa"
    r"|cem|cento|duzent[oa]s|trezent[oa]s|quatrocent[oa]s|quinhent[oa]s|seiscent[oa]s|setecent[oa]s"
    r"|oitocent[oa]s|novecent[oa]s"
)

# Número em algarismos que não é horário ("10%" e "800" contam; "10h" e "10:30" não).
_NUMBER = r"\d+(?![\d.,]*\s*(h\b|h\d|:|horas?\b))"

# Ignora o trecho logo depois de "se" ou "quanto", com ou sem sujeito no meio
# ("a análise mostra quanto você consegue financiar", "pra saber se o crédito
# vai ser aprovado"): aí é pergunta, não promessa.
# Lista fechada de sujeitos porque o lookbehind do módulo re precisa ter
# tamanho fixo: cada sujeito vira um lookbehind próprio. Um "se" longe do verbo
# ("se você quiser, o crédito vai ser aprovado") continua bloqueando, que é o
# lado seguro do erro.
_SUBJECTS = (
    "",
    "voce ",
    "o credito ",
    "seu credito ",
    "o seu credito ",
    "o financiamento ",
    "seu financiamento ",
    "o seu financiamento ",
    "a caixa ",
)
_NOT_AFTER_IF_OR_HOW_MUCH = "".join(
    rf"(?<!\b{word} {subject})" for word in ("se", "quanto") for subject in _SUBJECTS
)

# Each pattern is matched against normalized text (lowercase, no accents).
# Only the hard locks block; the first rule that matches names the block.
PRICE_OR_CREDIT_PATTERNS: dict[str, str] = {
    # Trava 1: "R$" seguido de número, ou número com milhar separado por ponto ou espaço
    # ("R$ 230.000", "230.000", "230 000").
    "currency_amount": r"r\$\s*\d|\b\d{1,3}([. ]\d{3})+\b",
    # Trava 1: número (algarismo ou extenso) seguido de mil, milhão ou reais ("250 mil", "duzentos mil").
    "amount_in_words": rf"(\d[\d.,]*|\b(um|poucos|{_NUMBER_WORDS})\b)\s*(mil|milhao|milhoes|reais)\b",
    # Trava 1: valor, preço ou "custa" com número até 25 caracteres depois ("o valor fica em 230").
    "price_amount": rf"\b(valor|valores|preco|precos|custa)\b[^.!?\n\d]{{0,25}}?{_NUMBER}",
    # Trava 1: desconto, com ou sem número ("10% de desconto", "consigo um desconto pra você").
    "discount": r"\bdescontos?\b",
    # Trava 1: entrada com número ou percentual logo depois ou logo antes ("entrada de 10%", "10% de entrada").
    "down_payment_amount": (
        rf"\bentrada\b[^.!?\n\d]{{0,25}}?{_NUMBER}|{_NUMBER}\s*(%|por cento)?\s*(de|da|na|como)?\s*entrada\b"
    ),
    # Trava 1: parcela com número antes ou depois, valor por mês ou parcelamento ("parcela fica em 800", "em 10x").
    "installment_amount": (
        rf"\b(parcelas?|prestac(ao|oes)|mensalidades?)\b[^.!?\n\d]{{0,25}}?{_NUMBER}"
        rf"|{_NUMBER}\s*(%|por cento)?\s*(de|da|na)?\s*(parcelas?|prestac(ao|oes)|mensalidades?)\b"
        rf"|{_NUMBER}\s*(reais\s*)?(por|ao|/)\s*mes\b"
        rf"|\bem (ate )?(\d+|{_NUMBER_WORDS})\s*(x|vezes)\b"
    ),
    # Trava 2: promessa de aprovação ("vai ser aprovado", "crédito aprovado", "a Caixa vai aprovar", "garantido"),
    # mas não "se o crédito vai ser aprovado" (pergunta que a análise responde).
    "approval_promise": (
        rf"{_NOT_AFTER_IF_OR_HOW_MUCH}\b(vai|vao|sera|serao|seria) (ser |sair |ficar )?aprovad[oa]s?\b"
        rf"|{_NOT_AFTER_IF_OR_HOW_MUCH}\b(vai|vao) aprovar\b"
        r"|(?<!\bse o )(?<!\bse seu )(?<!\bse o seu )\bcredito (ja )?(esta |ta |sai )?aprovado\b"
        r"|\b(aprovacao|credito) garantid[oa]\b|\bgarant\w* (a |sua |o |seu |o seu )?(aprovacao|credito)\b"
    ),
    # Trava 2: promessa de financiar ou de benefício ("consegue financiar", "dá pra financiar sim",
    # "tem direito a", "ganha subsídio"). "Consegue sim" e "dá certo" sozinhos não entram: aparecem
    # na resposta sobre mandar documento e virariam passagem por rascunho bloqueado.
    "financing_promise": (
        rf"{_NOT_AFTER_IF_OR_HOW_MUCH}\b(consegue|conseguiria|vai conseguir|pode|vai|da pra|da para|e possivel)"
        r" financiar\b"
        rf"|{_NOT_AFTER_IF_OR_HOW_MUCH}\b(tem|teria|tera|vai ter) direito a\b"
        r"|\b(ganha|ganharia|vai ganhar|recebe|receberia|vai receber)\b[^.!?\n]{0,15}\bsubsidio"
    ),
    # Trava 2: "a Caixa libera" afirmado ("A Caixa libera até 200 mil"), não "quanto/o que/se a Caixa libera".
    "caixa_release": (
        r"(?<!\bquanto a )(?<!\bque a )(?<!\bse a )"
        r"\bcaixa (((te|lhe) )?(libera|liberaria|liberou)|vai ((te|lhe) )?liberar)\b"
    ),
    # Trava 3: entrega, chaves ou "fica pronto" com mês, ano ou prazo logo depois ("chaves em março de 2028").
    "delivery_date": (
        r"\b(entrega|entregue|chaves|(fica|ficam|ficara|vai ficar|estara) pront[oa]s?|obra (termina|acaba))\b"
        rf"[^.!?\n]{{0,25}}?\b({_MONTHS}|20\d\d|\d+\s*(meses|anos)|(primeiro|segundo) semestre"
        r"|(fim|final) do ano|ano que vem)\b"
    ),
    # Trava 4: oferta de tabela de preços ou de valores ("Posso te mandar a tabela de preços").
    "price_table": r"\btabelas? de (precos?|valores)\b",
}


@dataclass(frozen=True)
class OutboundCheck:
    allowed: bool
    rule: str | None = None


def check_outbound(reply: str) -> OutboundCheck:
    """Block a reply that breaks a hard lock; let everything else through.

    Step 1 (the client asks about price, down payment or installments) is
    the agent's job: it explains that the amount depends on what Caixa
    approves and invites the client to the analysis or a visit. A blocked
    reply is swapped for the bridge message and the broker is alerted.
    """
    text = normalize(reply)
    for rule, pattern in PRICE_OR_CREDIT_PATTERNS.items():
        if re.search(pattern, text):
            return OutboundCheck(allowed=False, rule=rule)
    return OutboundCheck(allowed=True)


# --- Rule 2: inbound hand-off ---------------------------------------------


class HandoffReason(str, Enum):
    NAME_RESTRICTION = "name_restriction"
    DOCUMENTS = "documents"
    # Retired, pensioner, civil servant or already owns a home: Caixa treats
    # each one differently, so the broker looks at it herself.
    SPECIAL_CASE = "special_case"
    # MEI (microempreendedor individual): Caixa does not take it as such, the
    # client buys as self-employed, and the broker looks at it case by case.
    MEI = "mei"
    # The client asked for a person: the agent never insists on staying.
    HUMAN_REQUEST = "human_request"
    # Not inbound triggers, kept here so every hand-off reason lives in one
    # enum. Set by app/agent.py when check_outbound blocks the LLM draft:
    BLOCKED_DRAFT = "rascunho_bloqueado"
    # Set by the LLM through the passar_para_corretora tool (app/ferramentas.py):
    VISIT_CHOSEN = "visita_escolhida"
    INSISTED_ON_PRICE = "insistiu_em_valor"
    ANGRY = "irritado"
    NO_TIME_FITS = "sem_horario"


# "nao tenho divida", "nao sou aposentado", "nem pensionista": a negation right
# before the trigger means the client is denying it. One lookbehind per
# phrase because Python's re only takes fixed-width lookbehinds.
_NOT_DENIED = r"(?<!\bnao )(?<!\bnao sou )(?<!\bnao to )(?<!\bnao estou )(?<!\bnem )(?<!\bnunca )"

# "nao tenho nenhuma restricao no serasa", "sem restricao", "nao possuo nome
# sujo": the client is denying it. Removed from the text before the search,
# instead of a lookbehind, because the words in between vary and the place
# ("no SPC nem no Serasa") is a trigger by itself. What is left still counts:
# "nao tenho restricao, mas to devendo" hands off.
_DENIED_RESTRICTION = re.compile(
    r"\b(nao (tenho|possuo)|sem|nem|nenhuma)"
    r"( (mais|nenhuma|nenhum|qualquer|tipo de|uma|o|meu))*"
    r" (restri(cao|coes)|nome (sujo|negativado|restrito))\b"
    r"( (no|na|em) (meu |minha )?(nome|cpf|spc|serasa)\b((,| e| ou| nem)( no| na)? (spc|serasa)\b)*)?"
)

_MEI = r"(mei|(micro[ -]?)?empreendedora? individual|micro[ -]?empreendedora?)"

# "nao sou MEI", "nao tenho mais CNPJ", "negocio proprio sem MEI". Removed
# before the search, like the restriction above. Only these words may come in
# between, so "nao sou registrado, sou MEI" and "nao, sou MEI" still count.
_DENIED_MEI = re.compile(
    r"\b(nao|nunca|nem|sem)"
    r"( (sou|e|era|fui|tenho|tive|possuo|abri|estou|trabalho|com|como|mais|ainda|nem|nenhum|um|o|meu))*"
    rf" ({_MEI}|cnpj)\b( ou ({_MEI}|cnpj)\b)*"
)

# "ja mandei meus documentos pra outro corretor": the documents went to someone
# else (a previous contact), not to us. Removed before the search, so "mandei
# meus documentos" and "mandei pra outro corretor, segue o RG" still hand off.
_SENT_ELSEWHERE = re.compile(
    r"\b(enviei|mandei|entreguei|passei)\b[^.!?\n]{0,60}?"
    r"\b(pra|para|pro|pros|pras|ao|a|com) (o |a |um |uma )?outr[oa]s? "
    r"(corretor|corretora|corretores|corretoras|imobiliaria|imobiliarias|empresa|construtora|pessoa)\b"
)

# "nao quero falar com...", "nao precisa chamar...": not a request.
_NOT_ASKED = _NOT_DENIED + r"(?<!\bnao quero )(?<!\bnao precisa )(?<!\bnao precisa me )"

# Who the client asks for in a human request.
_PERSON = (
    r"(a |o |um |uma |alguma |algum )?(propria |proprio )?"
    r"(corretora|corretor|branca|atendente|humano|humana|pessoa de verdade|pessoa real|alguem)\b"
)

# Verbs of the documents hand-off: sending now or later, and sent before.
_SENDING_NOW = r"segue|seguem|vou mandar|vou enviar|to mandando|estou mandando|estou enviando"
_SENT_BEFORE = r"enviei|mandei|entreguei"
_DOCUMENT = r"\b(documentos?|rg|cpf|holerites?|comprovantes?|extratos?|ctps|carteira de trabalho)\b"

HANDOFF_PATTERNS: dict[HandoffReason, str] = {
    HandoffReason.NAME_RESTRICTION: (
        r"\bnome\s+(ta\s+|esta\s+)?(sujo|negativado|restrito)\b|\bnegativad[oa]\b"
        r"|\brestri(cao|coes)\b|\bspc\b|\bserasa\b"
        # "tenho uma pendência no banco", "tô com dívida", "pendência no cpf".
        rf"|{_NOT_DENIED}\b(tenho|to com|estou com) (uma |umas |alguma |algumas |muita |muitas )?(pendencias?|dividas?)\b"
        r"|\bpendencias? (no|na|com o|com a) (banco|caixa|receita|cpf|nome|cartao)\b"
        # "tô devendo no cartão".
        rf"|{_NOT_DENIED}\b(to|tou|estou|ando|fiquei|ta) devendo\b"
        # "meu cpf tá com problema", "meu score é baixo".
        r"|\bcpf\b[^.!?\n]{0,20}\b(problemas?|bloqueado|irregular|pendente|pendencias?|sujo|suspenso)\b"
        r"|\bscore\b[^.!?\n]{0,15}\b(baixo|baixissimo|ruim|pessimo|caiu|zerado)\b|\b(baixo|pouco) score\b"
    ),
    HandoffReason.SPECIAL_CASE: (
        rf"{_NOT_DENIED}\b(aposentad[oa]|pensionista|concursad[oa])s?\b"
        rf"|{_NOT_DENIED}\b(servidor|servidora|funcionari[oa]) public[oa]\b"
        # "já tenho um imóvel", "tenho casa própria"; not "quero sair do
        # aluguel" nor "não tenho imóvel". "Imóvel no meu nome" stays out:
        # the negation comes too far before it ("não tenho imóvel no meu nome").
        rf"|{_NOT_DENIED}\bja tenho (um |uma |outro |outra )?(imovel|casa|apartamento|ape|apto|terreno)\b"
        rf"|{_NOT_DENIED}\btenho (um |uma |outro |outra )?(imovel|casa propria)\b"
    ),
    # Any mention of MEI counts ("meu marido é MEI", "aceita MEI?"), except
    # "mei" as slang for "meio" ("tô mei perdida", "mei dia"). CNPJ only when
    # it is the client's: "qual o CNPJ de vocês?" is fear of a scam.
    HandoffReason.MEI: (
        rf"(?<!\bto )(?<!\bta )\b{_MEI}\b(?! dia\b)"
        r"|\b(tenho|possuo|abri) (um |o |meu )?cnpj\b|\bmeu cnpj\b"
        r"|\b(trabalho|empresa|negocio( proprio)?|loja|comercio) (com|pelo|no) (um |o |meu )?cnpj\b"
    ),
    # "quero falar com a corretora", "posso falar com a Branca?", "me passa pra
    # um atendente", "chama a corretora pra mim". A person is named after
    # falar/passar/chamar, so "quero visitar a corretora" and "juntar renda com
    # outra pessoa" stay with the agent; "você é robô?" is answered by it.
    HandoffReason.HUMAN_REQUEST: (
        rf"{_NOT_ASKED}\b(falar|conversar|tratar) (direto |diretamente )?com {_PERSON}"
        rf"|{_NOT_ASKED}\bme (passa|passe|transfere|transfira|encaminha|encaminhe|coloca|coloque) (pra|para|com) {_PERSON}"
        rf"|{_NOT_ASKED}\b(chama|chame|chamar) {_PERSON}"
    ),
    # Sending documents hands off; asking which documents are needed does not.
    HandoffReason.DOCUMENTS: rf"\b({_SENDING_NOW}|{_SENT_BEFORE})\b.*{_DOCUMENT}",
}

# Answering question 1 ("já visitou ou fez análise?"), "já enviei meus
# documentos na outra vez" is a previous contact told in the past tense, not
# documents sent to us: only sending now ("segue", "estou mandando") hands off.
_DOCUMENTS_NOW = rf"\b({_SENDING_NOW})\b.*{_DOCUMENT}"


def check_inbound(
    message: str, has_attachment: bool = False, answering_question_1: bool = False
) -> HandoffReason | None:
    """Return why the broker must take over, or None if the agent continues.

    answering_question_1: the agent's last message was question 1 (previous
    contact). Documents mentioned in the past tense then do not hand off;
    an attachment, "segue" or "estou mandando" still do.
    """
    if has_attachment:
        return HandoffReason.DOCUMENTS
    text = _SENT_ELSEWHERE.sub(" ", _DENIED_MEI.sub(" ", _DENIED_RESTRICTION.sub(" ", normalize(message))))
    for reason, pattern in HANDOFF_PATTERNS.items():
        if reason is HandoffReason.DOCUMENTS and answering_question_1:
            pattern = _DOCUMENTS_NOW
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
