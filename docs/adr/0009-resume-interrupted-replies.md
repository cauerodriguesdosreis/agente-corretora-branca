# 0009. Replies are saved before they are sent, and another process resumes them

- **Status:** accepted
- **Date:** 2026-12-27

## Context

In a field test, a deploy on Render stopped the old process in the middle of the opening: 2 of the 4 messages went out, no turn was recorded and nobody picked it up. Since the agent had already spoken, the lead's next message would have gone to the model without the agent having introduced itself. In a hand-off the same accident is worse: the conversation is already with the broker, so the lead gets no bridge and she gets no alert.

## Options

1. **Finish on shutdown.** Render gives a limited time before killing the process, and a crash gives none.
2. **A queue service.** Solves it, but adds a paid piece to a pilot with almost no budget.
3. **Save the whole reply in the database before the first message, and let any process finish it.**

## Decision

Option 3. Table `respostas` holds the messages in order, the lead message that caused them (`origem_id`), how many went out (`enviados`), the hand-off reason and detail, and whether the alert went out. It covers the model's reply, the opening, the explanation, the hand-off and the night welcome. In a hand-off, the change of `conversas.estado` and the saved reply share one transaction.

A task started with the server (`app/retomada.py`) looks at the database every 30 s, only while its window is open (see below):

- **Open reply with no progress for more than 60 s:** it sends only what is missing. Running only at startup is not enough, because the new process starts before the old one dies.
- **Last lead message with no reply, no saved reply and no turn for more than 2 min:** the process died before the first message. It goes through the normal path once (`mensagens.reprocessada_em`). A failure of the LLM provider records a turn, so it is left out.

Rules:

- **One process per resume.** The reservation is an `UPDATE` that only succeeds if `retomadas` still has the value that was read. That number is also a key: a slow process that lost the reservation stops before its next message. A unique index allows one reply per lead message, so two processes cannot both answer it.
- **Messages wait** while the agent is off, outside service hours, or if the mode does not allow the number. They are **dropped** after 23 h, if the broker took over, or if the lead wrote again, because the new message gets its own reply.
- **Hand-off:** the bridge still goes out with the conversation in `corretora`, unless the broker has already written. A new lead message does not drop it, because the agent will not answer that message. The alert does not wait for any of these rules and is sent once.
- **Cut opening:** if the lead writes again, the rest of the opening goes before the new reply. If none of it went out, it is dropped and the new message gets a whole opening. If it is still being sent, the new reply waits for it.
- **Messages of the night** answered in the day belong to the morning catch-up, and those saved before the agent was switched on belong to `LIGAR AGENTE` ([ADR 0007](0007-kill-switch-by-whatsapp-command.md)).
- **The window.** Neon only suspends when nothing queries it, and its free plan has about 400 hours a month with the database on; going over would take the agent down until the next month. So the task queries the database only for 10 min after startup and for 5 min after each lead message the agent handles, each agent command (`PARAR`, `LIGAR`, `STATUS`) or each send. Outside the window it makes no query. An open reply that can go out now extends the window by 2 min at a time; one that has to wait (agent off, outside service hours, number not allowed by the mode) does not, and is seen again the next time the window opens. The window lives in memory (`app/janela.py`). `/health` neither queries the database nor opens it.
- **At most 3 attempts** per reply, so a send that always fails does not repeat forever.

## Consequences

- **A message may be repeated.** If the process dies between sending and saving, nobody knows it went out, and it is sent again. The same goes for the alert, and for a send that timed out but was delivered. Accepted: a repeated message is better than a missing one.
- A send that fails (YCloud down) is now tried again too, not only a dead process.
- An agent message counts as a reply to the message that caused it, not to whatever the lead wrote before it went out. `STATUS`, `LIGAR` and the history follow this.
- A `PARAR AGENTE` received while a live process is sending drops the rest, as before. If the process was already dead, the rest waits for `LIGAR AGENTE`.
- The tokens of a turn whose process died are lost: resuming does not write to `turnos`.
- A reply that had to wait goes out the first time the window opens after it is allowed, not at the exact moment (at 06:00, for example). Until then, it waits. The same is true while Render's free tier sleeps.
- Delivery receipts, echoes, ignored events and messages in a conversation the broker already has do not open the window, so the main number's traffic does not keep the task querying. Neon still wakes for the queries those events need themselves: whether the number has a conversation, and the once-a-day morning catch-up, which any signed event can start.
- The schema must be applied to Neon before the deploy: without the table, no reply goes out.
