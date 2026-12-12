# 0001. Dedicated number with WhatsApp Coexistence through YCloud

- **Status:** superseded by [0006](0006-main-number-via-coexistence.md)
- **Date:** 2026-12-03

## Context

The broker uses the WhatsApp app and WhatsApp Web all day and will not learn any new tool. She must keep control of the number the agent uses. Her current line has five years of past leads and must not be put at risk.

## Options

1. A separate inbox for the agent's conversations (she would need a new tool).
2. Coexistence through 360dialog (about R$300 a month).
3. Coexistence through YCloud, starting on the free plan.
4. Cloud API without Coexistence (she could no longer use the app on that number).

## Decision

A new dedicated number with Coexistence through YCloud's free plan. The Cloud API without Coexistence stays as plan B.

## Consequences

- The broker keeps working in the app she knows and can take over any conversation.
- The pilot costs nothing in BSP fees.
- The project depends on a BSP; the free plan's limits must be checked before scaling.
