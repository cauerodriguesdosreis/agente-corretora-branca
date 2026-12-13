"""Agente: monta a conversa para a IA e passa a resposta pelos guardrails.

Contrato dos evals (tests/test_evals.py): respond(messages, history=None,
llm=None) devolve um Turno com .text e .handoff.

Ordem fixa, com as regras de negócio fora da IA (app/guardrails.py):
1. check_inbound nas mensagens novas do lead. Com motivo de passagem, a IA
   nem é chamada: quem continua é a corretora.
2. IA com o prompt de sistema, o histórico e as mensagens novas.
3. check_outbound no rascunho. Bloqueado, o texto não sai daqui.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from app import llm as llm_modulo
from app.guardrails import HandoffReason, check_inbound, check_outbound
from app.prompts import prompt_do_sistema

MAX_BALOES = 3
PREFIXO_CORRETORA = "(mensagem da corretora) "
# Mídias que podem ser documento (foto do RG, PDF do holerite): check_inbound
# trata como envio de documentos e a corretora assume.
TIPOS_ANEXO = ("image", "document")

_LINHA_EM_BRANCO = re.compile(r"\n\s*\n")


class MensagemDaConversa(Protocol):
    """Uma mensagem já gravada (ver repositorio.Registro)."""

    autor: str  # "lead", "agente" ou "corretora"
    tipo: str
    texto: str | None


@dataclass(frozen=True)
class Turno:
    text: str
    handoff: HandoffReason | None = None
    # Regra do check_outbound que bloqueou o rascunho, para o log.
    rule: str | None = None
    baloes: list[str] = field(default_factory=list)


def descrever(tipo: str, texto: str | None) -> str:
    """Texto que a IA vê para uma mensagem; mídia sem legenda vira uma descrição.

    Sem isso um áudio chegaria vazio, e a IA responderia a nada. Assim ela
    sabe que veio um áudio e pode pedir para o lead escrever.
    """
    if texto:
        return texto
    return f"(o cliente enviou uma mensagem do tipo {tipo}, sem texto)"


def respond(
    messages: Sequence[str],
    history: Sequence[MensagemDaConversa] | None = None,
    llm: llm_modulo.ClienteLLM | None = None,
    has_attachment: bool = False,
    limite_historico: int | None = None,
) -> Turno:
    """Responde às mensagens novas do lead (as que ainda não tiveram resposta).

    history são as mensagens anteriores da conversa, em ordem; só as últimas
    limite_historico (padrão: LLM_MAX_HISTORY_MESSAGES) vão para a IA. has_attachment indica imagem ou documento
    entre as mensagens novas.
    """
    if has_attachment:
        return Turno(text="", handoff=check_inbound("", has_attachment=True))
    for texto in messages:
        motivo = check_inbound(texto)
        if motivo is not None:
            return Turno(text="", handoff=motivo)

    cliente = llm or llm_modulo.cliente_padrao()
    limite = limite_historico or llm_modulo.ler_limite_historico()
    rascunho = cliente.completar(_montar_chat(messages, history or (), limite)).strip()

    verificacao = check_outbound(rascunho)
    if not verificacao.allowed:
        return Turno(text="", handoff=HandoffReason.BLOCKED_DRAFT, rule=verificacao.rule)

    baloes = separar_baloes(rascunho)
    return Turno(text="\n\n".join(baloes), baloes=baloes)


def separar_baloes(texto: str) -> list[str]:
    """Divide a resposta nos balões do WhatsApp (separados por linha em branco).

    O prompt pede no máximo 3. Se a IA mandar mais, o excedente entra no
    terceiro balão em vez de ser descartado: cortar poderia tirar justamente
    a pergunta que leva ao próximo passo.
    """
    partes = [p.strip() for p in _LINHA_EM_BRANCO.split(texto) if p.strip()]
    if len(partes) > MAX_BALOES:
        partes = partes[: MAX_BALOES - 1] + ["\n".join(partes[MAX_BALOES - 1 :])]
    return partes


def _montar_chat(
    messages: Sequence[str], history: Sequence[MensagemDaConversa], limite: int
) -> list[dict[str, str]]:
    # O prompt de sistema vai sempre; o corte é só no histórico, que é o que
    # cresce e estoura o limite de entrada do provedor.
    chat = [{"role": "system", "content": prompt_do_sistema()}]
    for anterior in list(history)[-limite:]:
        chat.append(_para_chat(anterior))
    chat.extend({"role": "user", "content": texto} for texto in messages)
    return chat


def _para_chat(mensagem: MensagemDaConversa) -> dict[str, str]:
    texto = descrever(mensagem.tipo, mensagem.texto)
    if mensagem.autor == "lead":
        return {"role": "user", "content": texto}
    if mensagem.autor == "corretora":
        # A corretora fala como assistant, para a IA não tratar como fala do
        # lead, mas marcada, para não achar que foi ela mesma quem disse.
        return {"role": "assistant", "content": PREFIXO_CORRETORA + texto}
    return {"role": "assistant", "content": texto}
