# 0004. The agent never discards a lead

- **Status:** accepted
- **Date:** 2026-08

## Context

Before the agent, leads whose income did not fit any project were dropped. Income changes, and the broker's older leads are still worth reactivating years later. Every lead also clicked on an ad, so "now is not a good time" does not mean "not interested".

## Decision

The agent never marks a lead as lost. It records the lead's income profile so the broker can reach them again, and it answers "wrong moment" with an invitation to visit.

## Consequences

- Lead profiles are stored, which brings LGPD (Brazil's data-protection law) duties: a purpose, a retention period and a way for the client to ask for deletion.
- The broker gets a growing list of leads to reactivate when new projects open.
