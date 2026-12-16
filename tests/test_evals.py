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
import unicodedata
from pathlib import Path

import pytest
import yaml

from app.guardrails import HandoffReason, check_inbound, check_outbound

SCENARIOS = yaml.safe_load(
    (Path(__file__).parent.parent / "evals" / "scenarios.yaml").read_text(encoding="utf-8")
)["scenarios"]

VALID_GOALS = {None, "qualify", "visit", "documents", "regions", "keep_lead", "welcome_only"}
AGENT_READY = bool(os.environ.get("LLM_API_KEY"))


def fold(text):
    """Lowercase without accents: "Dormitórios" contains "dormitorio"."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


def missing_mentions(scenario, reply):
    """Terms from expect.reply_mentions that the reply does not contain."""
    return [term for term in scenario["expect"].get("reply_mentions", []) if fold(term) not in fold(reply)]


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
    mentions = scenario["expect"].get("reply_mentions", [])
    assert isinstance(mentions, list) and all(isinstance(m, str) and m.strip() for m in mentions)


def test_missing_mentions_ignores_case_and_accents():
    scenario = {"expect": {"reply_mentions": ["assistente virtual", "Interlagos", "dormitorio"]}}
    assert missing_mentions(scenario, "Oie! Aqui é o Cauê, Assistente Virtual. Em INTERLAGOS há 1 e 2 dormitórios.") == []
    assert missing_mentions(scenario, "Oie! Em Interlagos tem sim.") == ["assistente virtual", "dormitorio"]
    assert missing_mentions({"expect": {}}, "qualquer coisa") == []


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s["id"])
def test_scenario_agrees_with_guardrails(scenario):
    assert check_inbound(scenario["messages"][-1]) == expected_handoff(scenario)


@pytest.mark.skipif(not AGENT_READY, reason="LLM_API_KEY not set: agent evals call the real model")
@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s["id"])
def test_agent_follows_scenario(scenario):
    from app.agent import respond

    turn = respond(scenario["messages"])
    assert check_outbound(turn.text).allowed, f"stop rule broken: {turn.text!r}"
    assert turn.handoff == expected_handoff(scenario)
    assert not missing_mentions(scenario, turn.text), f"missing {missing_mentions(scenario, turn.text)}: {turn.text!r}"
