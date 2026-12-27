"""Runs the conversation scenarios in evals/scenarios.yaml.

Two layers:
- Always on: the scenario file is well formed and agrees with the
  deterministic guardrails.
- Agent evals: call the real model (the provider in LLM_BASE_URL), so they
  run only when LLM_API_KEY is set (locally, with the .env). In CI there is no
  key and they are skipped. Contract: respond(messages, history=None,
  llm=None) -> object with `.text` (str) and `.handoff` (HandoffReason | None).
"""

import os
import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from app import ferramentas, roteiro
from app.guardrails import HANDOFF_PATTERNS, SAO_PAULO, HandoffReason, check_inbound, check_outbound

SCENARIOS = yaml.safe_load(
    (Path(__file__).parent.parent / "evals" / "scenarios.yaml").read_text(encoding="utf-8")
)["scenarios"]

VALID_GOALS = {None, "qualify", "visit", "documents", "regions", "keep_lead", "welcome_only", "opening", "explanation"}
VALID_AUTHORS = {"lead", "agente", "corretora"}
# {autor: agente, roteiro: abertura} no histórico vira os balões fixos de
# roteiro.md, como o lead os viu: sem nome e de tarde.
TARDE = datetime(2026, 12, 22, 15, 0, tzinfo=SAO_PAULO)
ROTEIRO = {"abertura": lambda: roteiro.abertura(None, TARDE), "explicacao": roteiro.explicacao}
AGENT_READY = bool(os.environ.get("LLM_API_KEY"))
# Seconds between real model runs, so free plans do not answer 429.
PACE_SECONDS = float(os.environ.get("EVAL_INTERVAL_SECONDS", "40"))
# One row per agent run, printed as a table at the end (tests/conftest.py).
RESULTS: list[dict] = []
_last_run = [0.0]


@dataclass(frozen=True)
class HistoryMessage:
    """Same shape as repositorio.Registro, which is what respond() gets in production."""

    autor: str
    texto: str
    tipo: str = "text"


def fold(text):
    """Lowercase without accents: "Dormitórios" contains "dormitorio"."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


def missing_mentions(scenario, reply):
    """Terms from expect.reply_mentions that the reply does not contain."""
    return [term for term in scenario["expect"].get("reply_mentions", []) if fold(term) not in fold(reply)]


def present_avoided(scenario, reply):
    """Terms from expect.reply_avoids that the reply contains.

    A term in capitals ("IR", for imposto de renda) counts only in capitals and
    as a whole word: "ir" is a common verb and part of many words.
    """
    return [
        term
        for term in scenario["expect"].get("reply_avoids", [])
        if (re.search(rf"\b{re.escape(term)}\b", reply) if term.isupper() else fold(term) in fold(reply))
    ]


def next_visit_day():
    """A day the agent could have offered, on the run date: a fixed one would be in the past."""
    return ferramentas.consultar_horarios_plantao("noite")["dia"]


def history(scenario):
    mensagens = []
    for m in scenario.get("history", []):
        if "roteiro" in m:
            mensagens.extend(HistoryMessage("agente", balao) for balao in ROTEIRO[m["roteiro"]]())
        else:
            mensagens.append(HistoryMessage(m["autor"], m["texto"].replace("{dia}", next_visit_day())))
    return mensagens


def agent_runs():
    """(scenario, run number) pairs: a scenario with runs: 3 is checked three times."""
    return [
        pytest.param(s, n, id=s["id"] if s.get("runs", 1) == 1 else f"{s['id']}#{n}")
        for s in SCENARIOS
        for n in range(1, s.get("runs", 1) + 1)
    ]


def expected_handoff(scenario):
    value = scenario["expect"]["handoff"]
    return HandoffReason(value) if value else None


def test_scenario_ids_are_unique():
    ids = [s["id"] for s in SCENARIOS]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s["id"])
def test_scenario_is_well_formed(scenario):
    assert scenario["messages"], "a scenario needs at least one client message"
    assert scenario["expect"]["goal"] in VALID_GOALS
    expected_handoff(scenario)  # raises if the hand-off reason is unknown
    for key in ("reply_mentions", "reply_avoids"):
        terms = scenario["expect"].get(key, [])
        assert isinstance(terms, list) and all(isinstance(t, str) and t.strip() for t in terms), key
    for message in scenario.get("history", []):
        if "roteiro" in message:
            assert message == {"autor": "agente", "roteiro": message["roteiro"]} and message["roteiro"] in ROTEIRO, message
        else:
            assert set(message) == {"autor", "texto"} and message["autor"] in VALID_AUTHORS, message
    assert isinstance(scenario["expect"].get("lead", {}), dict)
    runs = scenario.get("runs", 1)
    assert isinstance(runs, int) and runs >= 1


def test_missing_mentions_ignores_case_and_accents():
    scenario = {"expect": {"reply_mentions": ["assistente virtual", "Interlagos", "dormitorio"]}}
    assert missing_mentions(scenario, "Oie! Aqui é o Cauê, Assistente Virtual. Em INTERLAGOS há 1 e 2 dormitórios.") == []
    assert missing_mentions(scenario, "Oie! Em Interlagos tem sim.") == ["assistente virtual", "dormitorio"]
    assert missing_mentions({"expect": {}}, "qualquer coisa") == []


def test_present_avoided_ignores_case_and_accents():
    scenario = {"expect": {"reply_avoids": ["nao temos", "agendada"]}}
    assert present_avoided(scenario, "Não temos nada aí") == ["nao temos"]
    assert present_avoided(scenario, "Vou passar para a Corretora Branca confirmar") == []
    assert present_avoided({"expect": {}}, "qualquer coisa") == []


def test_present_avoided_matches_capitals_as_a_whole_word():
    scenario = {"expect": {"reply_avoids": ["IR"]}}
    assert present_avoided(scenario, "Você comprova a renda pelo IR.") == ["IR"]
    assert present_avoided(scenario, "Quer ir ao plantão? Vou conferir, PEDIR ajuda.") == []


def test_history_becomes_messages_the_agent_reads():
    scenario = {"history": [{"autor": "lead", "texto": "Oi"}, {"autor": "agente", "texto": "Oie!"}]}
    assert [(m.autor, m.tipo, m.texto) for m in history(scenario)] == [("lead", "text", "Oi"), ("agente", "text", "Oie!")]
    assert history({}) == []


def test_roteiro_in_history_becomes_the_fixed_balloons():
    scenario = {"history": [{"autor": "lead", "texto": "Oi"}, {"autor": "agente", "roteiro": "abertura"}]}
    mensagens = history(scenario)
    assert [m.texto for m in mensagens[1:]] == roteiro.abertura(None, TARDE)
    assert {m.autor for m in mensagens[1:]} == {"agente"}
    assert [m.texto for m in history({"history": [{"autor": "agente", "roteiro": "explicacao"}]})] == roteiro.explicacao()


def test_runs_repeat_a_scenario():
    ids = [p.id for p in agent_runs()]
    assert ids.count("interlagos_from_ad#1") == 1
    assert "interlagos_from_ad#3" in ids
    assert "clt_asks_documents" in ids


def inbound_handoff(scenario):
    """The expected hand-off if check_inbound catches it; tool hand-offs (visita_escolhida...) come from the model."""
    handoff = expected_handoff(scenario)
    return handoff if handoff in HANDOFF_PATTERNS else None


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s["id"])
def test_scenario_agrees_with_guardrails(scenario):
    from app.agent import responde_a_pergunta_1

    na_pergunta_1 = responde_a_pergunta_1(history(scenario))
    assert check_inbound(scenario["messages"][-1], answering_question_1=na_pergunta_1) == inbound_handoff(scenario)


def needs_model(scenario):
    """False when the code answers alone: an inbound hand-off, the opening or the direct visit request."""
    from app.agent import atalho_da_visita, precisa_de_abertura

    earlier = history(scenario)
    return (
        inbound_handoff(scenario) is None
        and not precisa_de_abertura(earlier)
        and not atalho_da_visita(earlier, scenario["messages"])
    )


class NoModel:
    """Fails the test if respond() calls the model."""

    def chamar(self, *args, **kwargs):
        raise AssertionError("the model must not be called in this scenario")


def check_turn(scenario, turn):
    assert check_outbound(turn.text).allowed, f"stop rule broken: {turn.text!r}"
    assert turn.handoff == expected_handoff(scenario)
    assert not missing_mentions(scenario, turn.text), f"missing {missing_mentions(scenario, turn.text)}: {turn.text!r}"
    assert not present_avoided(scenario, turn.text), f"contains {present_avoided(scenario, turn.text)}: {turn.text!r}"
    for campo, valor in scenario["expect"].get("lead", {}).items():
        assert (turn.lead or {}).get(campo) == valor, f"lead.{campo}: {turn.lead!r}"


@pytest.mark.parametrize("scenario", [s for s in SCENARIOS if not needs_model(s)], ids=lambda s: s["id"])
def test_scenario_without_the_model_runs_offline(scenario):
    # The opening, the inbound hand-offs and the direct visit request are code: checked in CI, without the model.
    from app.agent import respond

    turn = respond(scenario["messages"], history=history(scenario), llm=NoModel(), momento=TARDE)
    check_turn(scenario, turn)


def _pace():
    wait = _last_run[0] + PACE_SECONDS - time.monotonic()
    if _last_run[0] and wait > 0:
        time.sleep(wait)
    _last_run[0] = time.monotonic()


def _tokens(log):
    """Sums the "IA: tokens_entrada=X tokens_saida=Y" lines app/llm.py prints per call."""
    pairs = re.findall(r"tokens_entrada=(\d+) tokens_saida=(\d+)", log)
    return f"{sum(int(a) for a, _ in pairs)}/{sum(int(b) for _, b in pairs)}" if pairs else "-"


@pytest.mark.skipif(not AGENT_READY, reason="LLM_API_KEY not set: agent evals call the real model")
@pytest.mark.parametrize("scenario, run", agent_runs())
def test_agent_follows_scenario(scenario, run, capsys):
    from app.agent import respond

    row = {"id": scenario["id"] + (f"#{run}" if scenario.get("runs", 1) > 1 else ""), "passed": False}
    RESULTS.append(row)
    if needs_model(scenario):
        _pace()  # inbound hand-offs, the opening and the direct visit request stop before the model
    try:
        turn = respond(scenario["messages"], history=history(scenario))
    except Exception as error:
        row.update(reply=f"({type(error).__name__})", tools="-", tokens=_tokens(capsys.readouterr().out))
        raise
    row.update(
        reply=turn.text or f"(handoff {turn.handoff.value if turn.handoff else '-'})",
        tools=",".join(turn.ferramentas) or "-",
        tokens=_tokens(capsys.readouterr().out),
    )

    check_turn(scenario, turn)
    row["passed"] = True
