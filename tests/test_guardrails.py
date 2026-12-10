from datetime import datetime, timezone

import pytest

from app.guardrails import (
    SAO_PAULO,
    HandoffReason,
    check_inbound,
    check_outbound,
    within_service_hours,
)

# --- Rule 1: the agent never talks about prices or credit -----------------


@pytest.mark.parametrize(
    "reply, rule",
    [
        ("O apartamento sai por R$ 230.000", "currency_amount"),
        ("Fica em torno de 250 mil", "amount_in_words"),
        ("Posso te mandar a tabela de preços", "price_word"),
        ("Os valores a corretora te passa na visita", "price_word"),
        ("As parcelas ficam bem acessíveis", "installment"),
        ("Dá pra começar com entrada de 10%", "down_payment_amount"),
        ("Você ganha subsídio do governo", "subsidy"),
        ("Com essa renda você consegue financiar tranquilo", "credit_estimate"),
        ("Seu crédito aprovado sai rapidinho", "credit_estimate"),
        ("Você teria direito a um apartamento de 2 quartos", "credit_estimate"),
    ],
)
def test_blocks_price_and_credit_talk(reply, rule):
    result = check_outbound(reply)
    assert result.allowed is False
    assert result.rule == rule


@pytest.mark.parametrize(
    "reply",
    [
        "Oie! Tudo bem? 😊",
        "Maravilha! Qual região você prefere?",
        "Posso agendar sua visita no plantão da Guido Caloi amanhã?",
        "Para a análise de crédito, a corretora vai precisar de alguns documentos.",
        "A entrada do plantão fica do lado da estação.",
    ],
)
def test_allows_normal_replies(reply):
    assert check_outbound(reply).allowed is True


# --- Rule 2: hand-off to the broker ---------------------------------------


@pytest.mark.parametrize(
    "message, reason",
    [
        ("Meu nome tá sujo, ainda consigo?", HandoffReason.NAME_RESTRICTION),
        ("Tenho uma restrição no Serasa", HandoffReason.NAME_RESTRICTION),
        ("Sou autônomo, trabalho por conta", HandoffReason.SELF_EMPLOYED),
        ("Trabalho sem registro", HandoffReason.SELF_EMPLOYED),
        ("Tenho MEI faz dois anos", HandoffReason.SELF_EMPLOYED),
        ("Segue meus documentos", HandoffReason.DOCUMENTS),
        ("Já mandei o RG e o holerite", HandoffReason.DOCUMENTS),
    ],
)
def test_hands_off_to_broker(message, reason):
    assert check_inbound(message) == reason


def test_attachment_always_hands_off():
    assert check_inbound("", has_attachment=True) == HandoffReason.DOCUMENTS


@pytest.mark.parametrize(
    "message",
    [
        "Oi, vi o anúncio do apartamento",
        "Quais documentos eu preciso?",
        "Moro na zona sul, perto de Interlagos",
        "Trabalho registrado há 3 anos",
    ],
)
def test_agent_keeps_the_conversation(message):
    assert check_inbound(message) is None


# --- Rule 3: service hours (06:00 to 21:00, Sao Paulo) --------------------


@pytest.mark.parametrize(
    "hour, minute, expected",
    [
        (5, 59, False),
        (6, 0, True),
        (14, 30, True),
        (20, 59, True),
        (21, 0, False),
        (23, 15, False),
    ],
)
def test_service_hours(hour, minute, expected):
    moment = datetime(2026, 12, 8, hour, minute, tzinfo=SAO_PAULO)
    assert within_service_hours(moment) is expected


def test_service_hours_converts_from_utc():
    # 09:30 UTC is 06:30 in Sao Paulo (UTC-3).
    assert within_service_hours(datetime(2026, 12, 8, 9, 30, tzinfo=timezone.utc)) is True


def test_service_hours_rejects_naive_datetime():
    with pytest.raises(ValueError):
        within_service_hours(datetime(2026, 12, 8, 10, 0))
