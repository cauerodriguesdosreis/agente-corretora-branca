# 0003. The agent never quotes prices or promises credit

- **Status:** accepted
- **Date:** 2026-08; stop rule added 2026-12; guardrail narrowed to the hard locks 2026-12

## Context

The broker sells housing credit, not apartments. Prices, installments and floor plans before the credit analysis overload the client and set expectations that the analysis may not confirm. Negotiation is the broker's job.

Clients still ask about price, down payment and installments in almost every conversation. The first outbound guardrail blocked the words themselves ("valor", "preço", "parcela"), so the agent could not even say that the amount depends on the credit analysis, and every one of those replies became a hand-off.

## Decision

The agent qualifies the lead and guides them to a credit analysis or a site visit, following the broker's behaviour guidelines (document 04):

- **Step 1 is the agent's job.** When the client asks about price, down payment or installments, the agent does not hand off. It explains that the amount depends on what Caixa approves for the client's profile and invites them to the analysis or a visit.
- **Hard locks.** The agent never (1) states a final price, a discount or a payment term with a number; (2) promises credit approval or an amount Caixa will release; (3) gives a construction delivery date; (4) says anything that sets a contractual expectation.

It also never shares floor plans or sizes.

Stop rule: if the agent breaks a hard lock during the pilot, it is switched off immediately.

## Consequences

- The outbound guardrail ([`app/guardrails.py`](../../app/guardrails.py)) runs outside the LLM and blocks only the hard locks: amounts (R$, "mil", "reais"), discounts, a down payment or installment with a number or percentage, approval and financing promises ("vai ser aprovado", "consegue financiar", "a Caixa libera"), delivery dates, and offering the price table. A word such as "valor", "preço" or "parcela" on its own never blocks.
- A blocked draft is swapped for the bridge message and the broker is alerted ([ADR 0005](0005-hand-off-with-bridge-message.md)).
- Lock 4 (contractual expectation) cannot be caught fully by patterns. The guardrail covers its concrete forms (promises, dates, the price table); the agent's instructions must cover the rest.
- Clients who insist on a price after step 1 are invited to a visit or handed off to the broker.
