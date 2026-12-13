"""Agente com um cliente de IA falso: o que vai para a IA e o que volta dela."""

from dataclasses import dataclass

import pytest

from app.agent import PREFIXO_CORRETORA, descrever, respond, separar_baloes
from app.guardrails import HandoffReason
from app.prompts import prompt_do_sistema


class IAFalsa:
    def __init__(self, resposta="Oie! Tudo bem? 😊"):
        self.resposta = resposta
        self.chamadas = []

    def completar(self, mensagens):
        self.chamadas.append(mensagens)
        return self.resposta


@dataclass(frozen=True)
class Registro:
    autor: str
    texto: str | None
    tipo: str = "text"


def test_chat_tem_prompt_historico_e_mensagens_novas():
    ia = IAFalsa()
    historico = [
        Registro("lead", "Oi"),
        Registro("agente", "Oie! Aqui é o Cauê"),
        Registro("corretora", "Oi, sou a Branca"),
        Registro("lead", None, tipo="audio"),
    ]

    respond(["Quanto custa?", "É em Interlagos?"], history=historico, llm=ia)

    (chat,) = ia.chamadas
    assert chat == [
        {"role": "system", "content": prompt_do_sistema()},
        {"role": "user", "content": "Oi"},
        {"role": "assistant", "content": "Oie! Aqui é o Cauê"},
        {"role": "assistant", "content": PREFIXO_CORRETORA + "Oi, sou a Branca"},
        {"role": "user", "content": descrever("audio", None)},
        {"role": "user", "content": "Quanto custa?"},
        {"role": "user", "content": "É em Interlagos?"},
    ]


def test_historico_leva_so_as_ultimas_10_mensagens_por_padrao(monkeypatch):
    monkeypatch.delenv("LLM_MAX_HISTORY_MESSAGES", raising=False)
    ia = IAFalsa()
    historico = [Registro("lead", f"mensagem {i}") for i in range(30)]

    respond(["Oi"], history=historico, llm=ia)

    (chat,) = ia.chamadas
    # Prompt de sistema sempre primeiro, mensagem nova sempre por último.
    assert chat[0] == {"role": "system", "content": prompt_do_sistema()}
    assert chat[-1] == {"role": "user", "content": "Oi"}
    assert [m["content"] for m in chat[1:-1]] == [f"mensagem {i}" for i in range(20, 30)]


def test_limite_do_historico_vem_de_llm_max_history_messages(monkeypatch):
    monkeypatch.setenv("LLM_MAX_HISTORY_MESSAGES", "3")
    ia = IAFalsa()
    historico = [Registro("lead", f"mensagem {i}") for i in range(30)]

    respond(["Oi"], history=historico, llm=ia)

    assert [m["content"] for m in ia.chamadas[0][1:-1]] == ["mensagem 27", "mensagem 28", "mensagem 29"]


@pytest.mark.parametrize(
    "mensagens, motivo",
    [
        (["Oi", "Tenho nome sujo"], HandoffReason.NAME_RESTRICTION),
        (["Sou autônoma"], HandoffReason.SELF_EMPLOYED),
        (["Segue meu RG"], HandoffReason.DOCUMENTS),
    ],
)
def test_passagem_na_entrada_nao_chama_a_ia(mensagens, motivo):
    ia = IAFalsa()

    turno = respond(mensagens, llm=ia)

    assert turno.handoff is motivo
    assert turno.text == ""
    assert ia.chamadas == []


def test_anexo_passa_para_a_corretora_sem_chamar_a_ia():
    ia = IAFalsa()

    turno = respond([descrever("image", None)], llm=ia, has_attachment=True)

    assert turno.handoff is HandoffReason.DOCUMENTS
    assert ia.chamadas == []


def test_rascunho_bloqueado_nao_devolve_o_texto():
    ia = IAFalsa("A parcela fica em 800 por mês 😊")

    turno = respond(["Qual a parcela?"], llm=ia)

    assert turno.handoff is HandoffReason.BLOCKED_DRAFT
    assert turno.rule == "installment_amount"
    assert turno.text == ""
    assert turno.baloes == []


def test_resposta_permitida_volta_em_baloes():
    ia = IAFalsa("Oie! 😊\n\nVocê já fez análise de crédito?\n \nOu é seu primeiro contato?")

    turno = respond(["Oi"], llm=ia)

    assert turno.handoff is None
    assert turno.baloes == ["Oie! 😊", "Você já fez análise de crédito?", "Ou é seu primeiro contato?"]
    assert turno.text == "Oie! 😊\n\nVocê já fez análise de crédito?\n\nOu é seu primeiro contato?"


def test_mais_de_tres_baloes_junta_o_excedente_no_terceiro():
    assert separar_baloes("a\n\nb\n\nc\n\nd") == ["a", "b", "c\nd"]


def test_quebra_de_linha_simples_fica_no_mesmo_balao():
    assert separar_baloes("Oie!\nTudo bem?") == ["Oie!\nTudo bem?"]
