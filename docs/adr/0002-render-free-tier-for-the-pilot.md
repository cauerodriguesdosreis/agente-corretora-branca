# 0002. Render free tier for the pilot

- **Status:** accepted
- **Date:** 2026-12

## Context

The pilot has almost no budget, and every real spent on hosting is a real not spent on ads. Render's free web services go to sleep when idle, so the first request after a quiet period waits for the service to start again.

## Decision

Run the pilot on Render's free tier. Move to the paid Starter plan (US$7 a month) only if the restart delay hurts the first-reply target of 5 minutes.

## Consequences

- No hosting cost during the pilot.
- The first message after an idle period is slower. Meta retries webhook deliveries that fail, so message handling must be idempotent (process each message id once) to avoid duplicate replies.
- First-reply time is measured from day one, so the switch to a paid plan is a data-driven decision.
