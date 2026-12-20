# 0008. The broker's Google Sheets as the data source, with a cache and the CSVs as reserve

- **Status:** accepted
- **Date:** 2026-12-20

## Context

Regions, documents, the sales-stand schedule and the stand addresses lived in CSV files in the repository (`app/dados/`), copied by hand from the broker's spreadsheets. Every change she made needed a commit and a deploy, and the copies could drift: on 2026-12-20 the `Documentos` sheet still had the marriage certificates only for joint income, while the CSV already had them for every buyer. The README promises that the broker never has to learn a new tool; the spreadsheets are that tool.

## Options

1. **Keep the CSVs** and copy by hand. No new dependency, but the broker waits for a deploy and the copies drift.
2. **Read the sheets on every reply.** Always fresh, but every reply waits on Google, and a Google outage silences the agent.
3. **Read the sheets with a cache and a reserve.** Fresh within minutes, one read per ten minutes, and a failure never reaches the client.

## Decision

Option 3, behind `PLANILHAS_ATIVAS` (default `false`).

- **Access.** A Google Cloud service account with the `spreadsheets.readonly` scope, its JSON key in `GOOGLE_SERVICE_ACCOUNT_JSON` (never in the repository nor in the log). The broker shares each spreadsheet with the account's e-mail as a viewer. One new direct dependency, `google-auth`, to sign the token; the reads use `httpx`, already in the project, one `values:batchGet` per spreadsheet.
- **Same validation as the CSVs** (`app/fonte_dados.py`): the columns in `COLUNAS`, the closed lists (`dia_semana`; `tipo_renda` with `Composicao`) and every stand in the schedule with an address. Extra columns are dropped before anything reads them, so the `observacao` notes in the `Agenda` tab never reach the model. A missing column or a value outside a list invalidates that data set only. The schedule and the addresses are checked together: if they do not match, both stay on the last good pair.
- **Cache in memory for 10 minutes.** After a failure, the next try is one minute later, not on every reply, because with Google down each try is a timeout while a client waits.
- **Failure.** A data set that cannot be read, or comes back invalid, keeps the last good version: the previous sheet read or, with no cache yet, the CSV. The log says which data set and why (`HTTP 403`, `ConnectTimeout`, missing column, line number), never cell contents.
- **Startup.** With `PLANILHAS_ATIVAS=true`, a missing or invalid key stops the server, like the other variables, so Render keeps the previous version. Google being down at startup does not: the CSVs answer until the next read.
- **The CSVs stay** in the repository as the reserve and for the tests. `scripts/comparar_planilhas.py` shows, line by line, what differs between the sheets and the CSVs.

## Consequences

- The broker's changes reach the agent within 10 minutes, without a deploy, while `PLANILHAS_ATIVAS=true`.
- A wrong edit in a sheet (a renamed column, "Terca" without the accent) does not break the agent: that data set stays on the previous version and the log says why. She will not see the error herself; someone has to read the log or run the comparison script.
- The offered visit times are still fixed in the code (`HORARIOS_POR_PERIODO`): the sheet decides which days and periods have a stand and where, not the two times offered. Changing a window to "10h às 12h" does not move the 9h offer.
- `ativo` and `lancamento_ativo` are not a closed list: anything other than "sim" means no, as with the CSVs. A typo there hides a day or a region without an error in the log.
- The CSVs become a reserve that can grow stale; the comparison script is how to keep them close.
- A new failure mode outside the code: the spreadsheet unshared from the service account shows up as `HTTP 403` in the log and the agent keeps the last good data until the process restarts.
