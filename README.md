# Branca AI Agent

A WhatsApp agent that answers and qualifies leads for **Branca Imóveis**, a real-estate broker in São Paulo, so she can spend her time on visits and qualified clients instead of first replies.

**Status (Dec 2026):** discovery and v1 spec done · FastAPI service deployed on Render · YCloud webhook with signature verification · lead messages saved in PostgreSQL behind an eligibility lock for the broker's main number · deterministic guardrails and scenario evals running in CI · agent logic in progress · **pilot: December 2026, on the broker's main number with Coexistence**

## The problem

Leads arrive on WhatsApp from Meta ads. The broker answers all of them herself and spends **3 to 6 hours a day** on first contact. During on-site sales shifts, the first reply takes about an hour or longer, and slow replies lose leads.

## What discovery changed

The first request was "an agent that sells apartments". Twelve real sales conversations showed something else: the broker sells **housing credit** (Minha Casa Minha Vida financing through Caixa), not apartments. A lead becomes a sale after a credit analysis and a site visit, never by picking a unit in chat.

So the agent's job is narrower and safer:

- qualify the lead and guide them to a **credit analysis** or a **site visit**;
- never quote a price, a discount or an installment amount, never promise credit and never share floor plans; when the client asks about price, explain that it depends on the credit analysis and invite them to it;
- never discard a lead, even one whose income does not fit today;
- treat "now is not a good time" as a reason to invite a visit, not to give up;
- sound like the broker: short, warm messages, introduced as her virtual assistant, always offering to talk to her directly.

## Scope of v1

| In scope | Out of scope |
| --- | --- |
| Greeting and qualification | A price, discount, down payment or installment with a number |
| Price questions, answered with step 1: the amount depends on the credit analysis | Credit promises or estimates, delivery dates |
| Regions with available projects (from the broker's spreadsheets) | Floor plans and sizes |
| Document checklist by income profile, including marriage or divorce certificates for every buyer, and joint income with anyone | CRM integration (Leadfy), planned for later |
| Visit scheduling at the sales stands, with their addresses | Post-sale (handled by the builder) |
| Hand-off to the broker | Leads outside WhatsApp; personal chats, past clients and open negotiations on the main number |

Service hours: 06:00 to 21:00 (São Paulo). Outside that window the agent only sends a welcome message. In the morning, the first webhook event from 06:00 on makes it answer whoever wrote at night, once a day ([ADR 0007](docs/adr/0007-kill-switch-by-whatsapp-command.md)).

## Guardrails and human-in-the-loop

| Trigger | The client gets | The broker gets |
| --- | --- | --- |
| Client mentions a name restriction (SPC, Serasa, debts, a CPF problem, a low score); denying one ("não tenho restrição") does not count | A bridge message: the broker handles this personally | An alert, right away |
| Client is self-employed, has informal income (app driver, odd jobs, cleaner, freelancer, own business without MEI) or proves income with a tax return | After asking whether this is a first contact, the agent asks for the documents: ID, the last three bank statements, proof of address, e-mail and, if married or divorced, the certificate. It never asks for the tax return nor mentions it | Nothing yet: the alert goes out when the documents arrive |
| Client is MEI (registered individual micro-entrepreneur) or has a CNPJ; denying it ("não sou MEI") does not count | A bridge message: each case is different, so the broker looks at it herself | An alert with the reason "MEI", right away |
| Special case: retired, pensioner, civil servant or already owns a home | A bridge message: each case is different, so the broker looks at it herself | An alert, right away |
| Client asks to talk to the broker or a person | A bridge message: the broker continues the conversation | An alert, right away |
| Client sends documents | A bridge message: received, passed to the broker | An alert, right away |
| Client picks a time and a sales stand for the visit (the LLM calls `passar_para_corretora`) | A bridge message with the day, time and stand, and that the broker confirms | An alert with the day, time and stand |
| Client asks about price a third time, gets irritated, or no visit time fits (the LLM calls `passar_para_corretora`) | A bridge message for that reason | An alert, right away |
| Client asks about price, down payment or installments (step 1) | The agent answers: the amount depends on what Caixa approves for their profile, so the first step is a credit analysis or a visit | Nothing: step 1 is the agent's job, not a hand-off |
| The LLM drafts a reply that breaks a hard lock: a final price, discount or payment term with a number; a promise of credit approval or of what Caixa releases; a construction delivery date; anything that sets a contractual expectation, such as offering the price table | The draft is never sent; the bridge message goes instead | An alert, right away |

Only the hard locks from the broker's behaviour guidelines (document 04) block a reply. Words such as "valor", "preço" or "parcela" never block on their own: the agent needs them for step 1 ([ADR 0003](docs/adr/0003-agent-boundary-no-prices-or-credit.md)).

The client is never left in silence and never gets a refusal. Bridge messages are fixed texts written with the broker, in her tone, not generated by the LLM: one block per reason in [`app/prompts/pontes.md`](app/prompts/pontes.md), checked against the hard locks at startup. The conversation is handed off first (reason saved in `conversas.motivo_passagem`), then the bridge goes out, then the alert. After a hand-off the agent pauses that conversation, so it never talks over her ([ADR 0005](docs/adr/0005-hand-off-with-bridge-message.md)).

These rules live in [`app/guardrails.py`](app/guardrails.py) and run **outside the LLM**, so a bad generation cannot break them. The LLM decides how to talk; the guardrails decide what must never be said and when a person takes over. If a price ever reaches a client anyway, the agent is switched off with `PARAR AGENTE`: that is the pilot's stop rule.

## Architecture

Target architecture for the pilot, built step by step:

```mermaid
flowchart LR
    Lead([Lead on WhatsApp]) --> WA[Broker's main number<br/>WhatsApp Coexistence]
    WA -->|webhook| API[FastAPI on Render]
    API -->|PARAR / LIGAR / STATUS AGENTE| KS[(Kill switch<br/>controle_agente)]
    API --> EL{Eligibility<br/>lock}
    EL -->|not eligible| Drop[Ignored:<br/>nothing saved]
    EL -->|eligible| IN{Inbound<br/>guardrail}
    IN -->|hand-off| Alert([Bridge message to the lead,<br/>alert to the broker])
    IN -->|continue| LLM[LLM with tool calling<br/>OpenAI-compatible provider]
    LLM -->|consultar_regioes| Sheets[(Broker's spreadsheets:<br/>regions, sales-stand schedule,<br/>documents by income)]
    LLM -->|passar_para_corretora| Alert
    LLM -->|registrar_lead| DB
    LLM --> OUT{Outbound<br/>guardrail}
    OUT -->|allowed| WA
    OUT -->|blocked| Alert
    API <--> DB[(PostgreSQL on Neon<br/>conversation state)]
```

- **Channel:** WhatsApp Cloud API through a BSP (YCloud), with Coexistence on the broker's **main number**, so she keeps answering in the WhatsApp Business app and in WhatsApp Web ([ADR 0006](docs/adr/0006-main-number-via-coexistence.md)).
- **Eligibility lock:** the main number also carries personal chats, past clients and open negotiations. Before anything is saved, [`app/elegibilidade.py`](app/elegibilidade.py) decides whether the agent may touch a message. In `teste` mode only the numbers in `NUMEROS_LIBERADOS` pass; in `producao` mode, leads from a Click-to-WhatsApp ad and numbers that already have a conversation pass too. Everything else gets a 200, is not saved, and leaves only the event type and a masked number in the log. The broker's own replies from the app (echoes) only update existing conversations, and history and contact sync events are ignored.
- **Kill switch:** the broker (`ALERTA_NUMERO`) or a tester (`NUMEROS_LIBERADOS`) sends `PARAR AGENTE`, `LIGAR AGENTE` or `STATUS AGENTE` on WhatsApp, in any mode and at any hour. The state lives in the `controle_agente` table, not in a Render variable, so it acts on the next balloon without a redeploy. Switched off, lead messages are still saved and nothing is sent; switching on lists the conversations nobody answered, with a `wa.me` link each, and the agent catches up on those within WhatsApp's 24 h window, starting with an apology; `STATUS AGENTE` shows the same list ([ADR 0007](docs/adr/0007-kill-switch-by-whatsapp-command.md)).
- **Lead record:** the `registrar_lead` tool fills in what the lead tells along the way: stage, whether the income is joint, kind of job, gross income, where they live and where they want to live. Closed lists, a numeric and bounded income, and no field for ID numbers. The tool only validates; the code saves the fields sent and nothing else, and a database failure never holds back the reply. The lead's status (`ativo`, `escalado`, `nutricao`) is set by the code at hand-off, never by the model. A round with only this tool does not use up the two tool rounds, once per turn.
- **Metrics:** one line per turn in the log and in the `turnos` table: model, calls to the model, input and output tokens summed over the turn, model latency, tools and outcome (`respondeu`, `passou`, `limite_do_provedor`, `erro`, or `descartado` when the reply was paid for but not sent). No message text, and a masked number in the log. The `metricas_conversas` view adds it up per conversation, with estimated cost, average latency, hand-off reason and time to first reply counted only from 06:00 to 21:00. A failure here never holds back the reply.
- **Alerts:** every hand-off sends the broker the lead's number, the reason and, for a visit, the day, time and stand ([`app/alerta.py`](app/alerta.py)). `ALERTA_NUMERO` receives them and `ALERTA_REMETENTE` sends them (default `WHATSAPP_NUMERO_EMPRESA`). In `producao` mode `ALERTA_NUMERO` is required: missing or empty, the server does not start; in `teste` and `observacao` it is optional and the startup log warns. A free-text WhatsApp message only arrives if the receiving number wrote to the sender in the last 24 hours.
- **Service:** Python and FastAPI, deployed on Render.
- **Model:** LLM with tool calling through any provider with an OpenAI-compatible Chat Completions API, set by environment variables.
- **Source of truth:** the broker's own spreadsheets in Google Drive. She never has to learn a new tool. With `PLANILHAS_ATIVAS=true` the agent reads regions, documents, the stand schedule and addresses from them through a read-only service account, cached for 10 minutes; if Google fails or a sheet comes back invalid, it keeps the last good version, or the CSVs in `app/dados/` ([ADR 0008](docs/adr/0008-google-sheets-as-data-source.md)).

## Success metrics

| Metric | Baseline | Target |
| --- | --- | --- |
| Time to first reply (06:00–21:00) | ~1 h, longer during sales shifts | 5 min or less |
| Leads that send documents or book a visit | 3–4 in 10 | at least 30% in the first month |
| Broker's hours on first contact | 3–6 h/day | half |
| Sales that came through the agent | not tracked | reported monthly |

Baselines are the broker's own estimates, taken before the pilot.

## Key decisions

| # | Decision |
| --- | --- |
| [0001](docs/adr/0001-coexistence-on-dedicated-number.md) | ~~Dedicated number with WhatsApp Coexistence through YCloud~~ (superseded by 0006) |
| [0002](docs/adr/0002-render-free-tier-for-the-pilot.md) | Render free tier for the pilot |
| [0003](docs/adr/0003-agent-boundary-no-prices-or-credit.md) | The agent never quotes prices or promises credit |
| [0004](docs/adr/0004-never-discard-a-lead.md) | The agent never discards a lead |
| [0005](docs/adr/0005-hand-off-with-bridge-message.md) | Hand-off: alert the broker and send a bridge message, never silence |
| [0006](docs/adr/0006-main-number-via-coexistence.md) | Main number with Coexistence, behind an eligibility lock; the new chip receives alerts |
| [0007](docs/adr/0007-kill-switch-by-whatsapp-command.md) | Kill switch by WhatsApp command, stored in the database |
| [0008](docs/adr/0008-google-sheets-as-data-source.md) | The broker's Google Sheets as the data source, with a cache and the CSVs as reserve |

## Quality: tests and evals

- **Guardrail tests** ([`tests/test_guardrails.py`](tests/test_guardrails.py)): the stop rule, the hand-off triggers and the service hours, including cases that must *not* trigger (asking which documents are needed is not the same as sending them).
- **Webhook tests** ([`tests/test_webhook.py`](tests/test_webhook.py)): the YCloud signature check (valid, wrong secret, changed body, expired timestamp, malformed header) and the `/webhook/ycloud` route.
- **Eligibility tests** ([`tests/test_elegibilidade.py`](tests/test_elegibilidade.py), plus route tests in the webhook file): test mode blocks numbers outside the list, production accepts ad leads and refuses numbers with no ad and no conversation, an echo never creates a lead, history events are ignored, and the log never holds message text or a full number.
- **Privacy tests** ([`tests/test_privacidade.py`](tests/test_privacidade.py), plus cases in the event, agent, webhook and database files): the three CPF formats are removed, a phone number with area code stays, and the CPF reaches neither the database, the model nor the log.
- **Database tests** ([`tests/test_repositorio.py`](tests/test_repositorio.py)): the same rules against a real PostgreSQL: duplicate events, the broker's reply pausing the agent, and nothing saved for a message that is not eligible.
- **Scenario evals** ([`evals/scenarios.yaml`](evals/scenarios.yaml)): conversations first written from the spec, before the agent logic, and extended with field tests. Every run checks that the scenarios agree with the guardrails; with `LLM_API_KEY` set, the same file grades the last reply of the real agent.
- **Spreadsheet tests** ([`tests/test_planilhas.py`](tests/test_planilhas.py)): without network. A valid sheet, an extra column, a missing column, a value outside a list, a stand without an address, Google down with and without a cache, the 10-minute cache, and startup with `PLANILHAS_ATIVAS` off and with a bad key.
- **CI:** every push and pull request runs all of them on GitHub Actions, with a PostgreSQL service for the database tests.

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
fastapi dev app/main.py   # http://127.0.0.1:8000/health
pytest -v

# database tests (skipped without DATABASE_URL_TEST)
docker compose up -d
DATABASE_URL_TEST=postgresql://postgres:postgres@localhost:5433/agente_teste pytest -v
```

The server needs `YCLOUD_WEBHOOK_SECRET`, `DATABASE_URL`, `LLM_BASE_URL` (the OpenAI-compatible base URL, `https://`), `LLM_API_KEY`, `LLM_MODEL`, `YCLOUD_API_KEY` and `WHATSAPP_NUMERO_EMPRESA` (the main number, E.164). `AGENTE_MODO` and `NUMEROS_LIBERADOS` (comma-separated E.164 numbers, such as `+5511999998888`) control who is saved and who gets a reply:

| `AGENTE_MODO` | Saved | Gets a reply |
| --- | --- | --- |
| `teste` (default) | listed numbers | listed numbers |
| `observacao` | listed numbers, ad leads, existing conversations | listed numbers |
| `producao` | listed numbers, ad leads, existing conversations | everyone saved |

`ALERTA_NUMERO` and `ALERTA_REMETENTE` (optional, E.164) set the hand-off alert; without `ALERTA_NUMERO`, or with both equal, no alert is sent and the log says so. `LLM_MAX_HISTORY_MESSAGES` (default 30) caps how many earlier messages go to the model; the system prompt always goes. `LLM_REASONING_EFFORT` (optional, such as `medium`) is sent as `reasoning_effort` for models that reason before answering; their reasoning counts against the 500-token output cap. `LLM_PRICE_INPUT_PER_MILLION` and `LLM_PRICE_OUTPUT_PER_MILLION` (optional, both or neither) price the tokens for the estimated cost; without them the cost stays empty. `PLANILHAS_ATIVAS` (default `false`) switches the data source to the broker's spreadsheets; with `true`, `GOOGLE_SERVICE_ACCOUNT_JSON` (the service account's whole JSON key) is required, and `PLANILHA_REGIOES_ID`, `PLANILHA_PLANTAO_ID` and `PLANILHA_DOCUMENTOS_ID` override the default spreadsheet IDs. `python scripts/comparar_planilhas.py` shows what differs between the sheets and the CSVs before switching on. See `.env.example`. A missing or invalid value stops the server from starting. The agent evals in `tests/test_evals.py` call the real model and run only when `LLM_API_KEY` is set. `scripts/smoke_llm.py` checks the provider and tool calling without touching the database or WhatsApp. Create the tables with `python scripts/criar_tabelas.py`.

## Roadmap

- [x] Discovery: 12 real conversations analyzed, v1 spec written (15 sections)
- [x] Meta app created and a test message sent through the Cloud API
- [x] FastAPI service deployed on Render
- [x] Deterministic guardrails and scenario evals in CI
- [x] YCloud webhook with HMAC signature verification
- [x] Message intake: lead messages and the broker's app messages saved in PostgreSQL; the broker's reply pauses the agent
- [x] Eligibility lock for the broker's main number (test and production modes)
- [x] Message handling: inbound guardrail, LLM, outbound guardrail, reply (bridge messages still to come)
- [x] LLM with tool calling for regions, documents and sales-stand hours
- [ ] Visit scheduling
- [ ] Pilot on the broker's main number with Coexistence (December 2026)
- [x] Lead record filled in by the model (`registrar_lead`) and per-turn metrics (`turnos`, `metricas_conversas`)
- [ ] Monthly metrics report for the broker

Rollout plan ([ADR 0006](docs/adr/0006-main-number-via-coexistence.md)):

1. **Connect** the main number to YCloud with Coexistence, with the service in `AGENTE_MODO=teste` and only the team's own numbers in `NUMEROS_LIBERADOS`. Do not share chat history. Connecting disconnects the linked devices: link WhatsApp Web again (the WhatsApp app for Windows is not compatible), and expect broadcast lists to become read-only.
2. **Test** from the listed numbers. Every other chat shows up in the Render logs only as `Evento não elegível` with a masked number, and nothing from it reaches the database.
3. **Go live** with `AGENTE_MODO=producao`: the agent takes leads from Click-to-WhatsApp ads and the conversations it already has. Personal chats, past clients and open negotiations stay with the broker.
4. **Switch off** at any time with `AGENTE_MODO=teste` and an empty `NUMEROS_LIBERADOS`: the service ignores every message, and the number stays connected.

## Privacy

No real client data lives in this repository; every conversation in the tests and evals is synthetic. On the broker's main number, a message from anyone who is not a listed number, an ad lead or an existing conversation is never stored: the eligibility lock drops it before the database, and the log keeps only a masked number. Documents the leads send (ID, payslips, bank statements) are never downloaded: the service keeps only the message type and caption, and the file stays in WhatsApp for the broker. A CPF (the Brazilian taxpayer number) typed in a message or caption is replaced with `[CPF removido]` before the message is saved and before the conversation goes to the model ([`app/privacidade.py`](app/privacidade.py)): the credit analysis is the broker's, so the agent never needs it. Eleven digits in a row count as a CPF only when its check digits match, so phone numbers stay. The business name appears with the broker's permission.
