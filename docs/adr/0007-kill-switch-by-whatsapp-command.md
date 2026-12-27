# 0007. Kill switch: a WhatsApp command, stored in the database

- **Status:** accepted
- **Date:** 2026-12-16

## Context

The pilot's stop rule says the agent is switched off if a price ever reaches a client. Until now, switching it off meant changing `AGENTE_MODO` on Render, which restarts the service, takes minutes, and needs someone at a computer with Render access. The broker is usually at a sales stand with only her phone.

## Options

1. **An environment variable on Render.** Already exists, but it needs a laptop and a redeploy. On the free tier a restart can take a minute or more, and a bad value stops the server from starting (by design), so a mistake under pressure leaves the old version answering.
2. **A row in the database, changed by a WhatsApp command.** The broker writes `PARAR AGENTE` from her phone and the next balloon already does not go out.

## Decision

Option 2. Table `controle_agente` has a single row (`id = 1`) with `agente_ligado`. The commands `PARAR AGENTE`, `LIGAR AGENTE` and `STATUS AGENTE` are handled in the webhook after the signature check and before the eligibility lock, in any mode and at any hour. They save no lead, conversation or message and never reach the LLM.

**Who may send a command:** only `ALERTA_NUMERO` (the broker) and `NUMEROS_LIBERADOS` (the people testing the agent). These numbers are already trusted by configuration, so no new secret or PIN is needed. From any other number the same text is an ordinary message, and only the exact text (after normalising case, accents, punctuation and spaces) counts: "não quero parar agente" is conversation. Echoes never count: they are the broker writing to someone else.

## Consequences

- The switch acts in seconds: the attendance checks it before calling the LLM, before a hand-off and before every balloon, including the bridge and the night welcome.
- Switched off, lead messages are still saved ([ADR 0004](0004-never-discard-a-lead.md)).
- **Waiting conversations (updated 2026-12-17).** A conversation is waiting when it is with the agent and its last message (reactions aside) is the lead's: an echo of the broker's reply or an agent reply takes it off the list, whenever the switch was turned off. Conversations already handed off are left out, since the broker got the alert, and so are numbers the mode does not let the agent answer. Oldest first, at most 10, each with the profile name, since when it waits, how many messages and a `wa.me` link; no message text.
  - `LIGAR AGENTE` lists them and the agent **catches up on its own**, one conversation every 10 s (provider rate limit), through the same path as a new message, starting with a fixed apology balloon. A lead who wrote again, a broker who replied or a new `PARAR` stops that conversation. Outside service hours this is the night welcome, as always, and the real reply comes from the morning catch-up below.
  - Only conversations whose last lead message is under 23 h old are caught up: after 24 h WhatsApp only accepts an approved template. The older ones are listed for the broker to answer.
  - `STATUS AGENTE` lists them too: switched off, all of them; switched on, only those waiting for more than 5 min (a failure, such as the provider's limit, and not the 6 s wait).
  - **The night welcome is not a reply (fixed 2026-12-17).** It used to be saved as an agent message, so a lead who wrote once at night dropped off `STATUS` and `LIGAR`. Now the welcome is ignored when deciding what was answered: "since" is the lead's first message after the last real reply. `LIGAR` catches up on these leads too, without the apology (they were told the conversation would go on in the morning); the apology is only for those who got nothing because the agent was off. The catch-up hands the model both the messages before and after the welcome as new, with the welcome in the history, so it does not introduce itself again.
  - **`LIGAR` with the agent already on (2026-12-17)** lists and catches up on the conversations waiting for more than 5 min, like `STATUS`; the newer ones are still in their own 6 s wait. The confirmation says the agent was already on.
  - A catch-up never answers a conversation twice: if a real reply was saved after the lead's last message (for example by an earlier catch-up), that conversation stops.
  - **Morning catch-up (2026-12-20).** A lead who wrote at night used to wait for a `LIGAR AGENTE` or for their own next message. Now the first signed webhook event from 06:00 on (of any type, even one the eligibility lock ignores) catches up on the waiting conversations, through the same path as `LIGAR`. The free tier has no clock running on its own, so an event is the alarm: with no event, nobody is answered.
    - Once a day: the day (São Paulo) is stored in `controle_agente.retomada_da_manha` by an `UPDATE` that only succeeds if the day is not marked yet, so two events at the same time do not answer twice. `LIGAR` inside service hours marks the day too, since it already catches up on the same people.
    - Switched off, the day is not marked and `LIGAR` catches up later.
    - Left out: numbers the mode does not let the agent answer, leads over 23 h old, and whoever wrote less than 5 min ago with their own processing inside service hours. A message from 05:58 only got the welcome, so it is caught up.
    - It runs after the task of the event that triggered it, so that lead's reply, or the confirmation of a `PARAR`, does not wait for the queue.
    - From 21:00 to 06:00, the `LIGAR` and `STATUS` texts say these leads will be answered from 06:00 on, instead of "answer them yourself".
    - Limitations: the day is marked before the replies go out, so if the server restarts in the middle, the conversations not started yet wait for `LIGAR` or `STATUS` (a reply already started is resumed, [ADR 0009](0009-resume-interrupted-replies.md)). And a `LIGAR` with the agent already on, in the first minutes after 06:00, marks the day but skips whoever wrote less than 5 min before; they show up in the next `STATUS`.
  - Limitation: a reply the broker sends outside the WhatsApp app (for example the YCloud inbox, before Coexistence) produces no echo, so that conversation still looks like it is waiting.
- A missing row counts as **off**, and the log says to run `scripts/criar_tabelas.py`: a database without the table can never leave the agent talking without a switch. Re-running the schema never turns a stopped agent back on.
- The last command's wamid is stored, so a YCloud retry neither applies nor confirms again. Only the last one is kept: a retry of an older command arriving after a newer one would apply again. YCloud only retries when it got no 2xx, so this is accepted.
- The confirmation leaves from the business number that received the command, so it lands in the same chat. Messages from the business numbers themselves (`WHATSAPP_NUMERO_EMPRESA`, `ALERTA_REMETENTE`) are always ignored, and anything else from `ALERTA_NUMERO` (not a tester) is ignored too: she is not a lead.
