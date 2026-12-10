# 0003. The agent never discusses prices or credit

- **Status:** accepted
- **Date:** 2026-08, stop rule added 2026-12

## Context

The broker sells housing credit, not apartments. Prices, installments and floor plans before the credit analysis overload the client and set expectations that the analysis may not confirm. Negotiation is the broker's job.

## Decision

The agent qualifies the lead and guides them to a credit analysis or a site visit. It never quotes prices, installments, down payments or subsidies, never shares floor plans or sizes, and never estimates what the client can afford.

Stop rule: if the agent breaks this during the pilot, it is switched off immediately.

## Consequences

- An outbound guardrail checks every reply outside the LLM ([`app/guardrails.py`](../../app/guardrails.py)). It is strict on purpose: a false positive only swaps the draft for the bridge message and alerts the broker ([ADR 0005](0005-hand-off-with-bridge-message.md)).
- Clients who insist on a price are invited to a visit or handed off to the broker.
