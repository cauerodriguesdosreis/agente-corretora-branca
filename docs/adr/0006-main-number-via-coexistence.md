# 0006. Main number with WhatsApp Coexistence

- **Status:** accepted
- **Date:** 2026-12-12
- **Supersedes:** [0001](0001-coexistence-on-dedicated-number.md)

## Context

ADR 0001 put the agent on a new dedicated number, so the broker's current line would not be at risk. The broker has now decided to use her **main number** for v1. The new chip bought for the pilot is reserved for receiving the agent's alerts.

The main number is not a lead inbox. It also carries personal conversations, past clients and negotiations in progress. Until now the webhook saved every message it received, and a message the broker sent from the app (an echo) created a lead. On the main number that would store her personal life and her open deals, and the agent could answer people who are not leads.

## Decision

Connect the broker's main number to YCloud with Coexistence, and put an **eligibility lock** in front of everything the service saves ([`app/elegibilidade.py`](../../app/elegibilidade.py)).

- `AGENTE_MODO=teste` (the default): only the numbers listed in `NUMEROS_LIBERADOS` (E.164, comma-separated) are processed.
- `AGENTE_MODO=producao`: the service processes (a) the listed numbers, (b) a lead whose message carries Click-to-WhatsApp ad data (`referral` in the YCloud inbound message) and (c) numbers that already have a conversation in the database.
- A message that is not eligible gets a 200 response, so YCloud does not retry it. Nothing is saved, and the log keeps only the event type and a masked number (`+55119****8888`), never the text.
- Echoes (`whatsapp.smb.message.echoes`) only update conversations that already exist. An echo to an unknown number is ignored, and an echo never creates a lead.
- History sync and contact sync events stay ignored. The service only reads lead messages and echoes, so any other event type is dropped without being saved.

The new chip receives the agent's alerts (hand-offs and blocked drafts), which settles the alert channel left open in [ADR 0005](0005-hand-off-with-bridge-message.md).

## Consequences

- **Eligibility lock.** Personal chats, past clients and open negotiations never reach the agent or the database. The rule is checked twice: by the lock, and by the database layer, which refuses an echo for a number without a conversation even if the caller forgets to ask.
- **A lead who writes without clicking an ad is not handled by the agent in production.** The `referral` data only comes with the first message after an ad click. The next messages pass because the conversation already exists. Someone who saved the number and writes directly is answered by the broker, as today.
- **Chat history is not shared.** The broker does not share past chats when connecting the number, and the service ignores history events anyway. The agent starts every conversation with no past context.
- **Linked devices are disconnected when the number is connected.** WhatsApp Web has to be linked again. The WhatsApp app for Windows is not compatible with Coexistence, so on the computer she uses WhatsApp Web.
- **Broadcast lists become read-only.**
- **Switching the agent off does not mean disconnecting the number.** `AGENTE_MODO=teste` with an empty `NUMEROS_LIBERADOS` makes the service ignore every message. That is how the stop rule from [ADR 0003](0003-agent-boundary-no-prices-or-credit.md) is applied on the main line.
- Rollout starts in test mode, with only the team's own numbers listed.
