# NLQ Agent system design

10 Dec 2026 · Afidz Ulinnuha

## Problem and scope

The system turns a plain-language question into read-only SQL, runs it, and answers with the evidence, under the constraint that model-written SQL is untrusted input. Product requirements are in the [PRD](PRD.md); this document covers how v0.2 meets them and how it evolves.

**Core functions (this design)**

1. Answer a question by planning, running and correcting SQL in a bounded agent loop.
2. Stream each step (SQL, rows, answer tokens) to the browser as it happens.
3. Serve several datasets, each described by its own schema and glossary comments.
4. Score accuracy against reference SQL.

**Constraints that shape it**

- Read-only, always: no path from the model to a write, even through a bug in the guard.
- Bounded cost per question: at most 6 model calls, a 15 s timeout per query, at most 200 rows.
- No code change per dataset: schema and glossary are read from PostgreSQL.
- Runs self-hosted (Ollama by default), so client data need not leave the client's network.

**Out of scope:** writes, dashboards, per-user identity and audit (planned for v0.5), schemas too large for one prompt (planned), multi-region availability.

## Scale estimates

At pilot scale the LLM, not the database, sets both latency and capacity: about 3 questions are in flight at peak, each spending most of its time generating tokens. Every input below is an assumption to replace with measurements from the v0.3 baseline.

| Quantity | Estimate | Working |
| --- | --- | --- |
| Pilot users | 50 | Assumption: one client team |
| Questions per day | 1,000 | 50 users × 20 questions |
| Peak arrival rate | 0.1 questions/s | 1,000 over an 8-hour day is 0.035/s; peak taken as 3× average |
| Time per answer | 30 s | Proposed p50 target from the PRD |
| Questions in flight at peak | 3 | Little's law: 0.1/s × 30 s |
| Model calls per question | 2 to 4 | One plan-and-query call, sometimes a retry, one answer call; capped at 6 |
| Prompt size per call | about 2,000 to 3,000 tokens | Bank schema with glossary is 4,665 characters (about 1,200 tokens), plus rules, history and up to 30 result rows |
| Database connections | 3 to 5 per dataset | One per question in flight; pool maximum is 5 |
| Data size | under 100 MB | Bank data is 11.6 MB compressed, 1,056,320 transactions; Chinook is smaller |
| Audit log, once added | about 5 MB/day, 2 GB/year | 1,000 questions × about 5 KB (question, SQL, row count, answer) |

**What the numbers force:** one GPU-backed model server and one API instance are enough for a pilot; there is nothing to shard or cache yet. Capacity grows by adding model replicas, because each in-flight question holds a generation slot for most of its 30 s.

## Architecture

Four services run in Docker Compose: nginx with the built UI, the FastAPI backend, an LLM server, and PostgreSQL with one database per dataset. The backend is the only component that talks to the model or the data. Every query passes the SQL guard and a read-only role.

```mermaid
flowchart LR
    browser["Browser<br/>React + TypeScript<br/>dataset picker"]
    nginx["nginx<br/>serves the UI<br/>adds X-API-Key<br/>SSE unbuffered"]
    subgraph api["FastAPI backend"]
        registry["Dataset registry<br/>reads schema and<br/>comments at startup"]
        agent["Agent loop<br/>at most 6 model calls<br/>tools: run_sql, describe_table"]
        guard["SQL guard<br/>sqlglot: one SELECT"]
        registry --> agent --> guard
    end
    llm["LLM server<br/>Ollama by default<br/>OpenAI-compatible API"]
    pg[("PostgreSQL<br/>chinook, financial<br/>glossary comments<br/>read-only role, 15 s timeout")]
    evaluation["Evaluation (run_eval.py)<br/>asks the API, re-runs the agent's SQL<br/>compares with reference SQL"]

    browser --> nginx --> api
    agent -- "prompt + tools" --> llm
    guard --> pg
    evaluation --> api
    evaluation -- "reference SQL, then the agent's SQL" --> pg
```

A question enters through nginx, which adds the API key; the agent loop sends prompts to the model and every SQL it proposes through the guard; only then does it reach PostgreSQL, under a role that cannot write. The evaluation script uses the same API and checks results directly against the database.

## Agent loop

The agent is a bounded loop in which errors are data: a failed query goes back to the model as a tool result, so it can read `column "x" does not exist` and try again.

```mermaid
flowchart LR
    q["Question<br/>+ last 10 messages"] --> m["Model call<br/>schema in the prompt"]
    m --> d{"Tool call?"}
    d -- no --> a["Answer<br/>streamed, then done"]
    d -- yes --> t["Run the tool<br/>guard, then SQL"]
    t --> r["Rows or error<br/>back to the model"]
    r --> m
```

After 6 model calls without an answer, the run stops with an error event.

The system prompt carries the dataset's description, the schema with its glossary comments, and the rules (one SELECT per call, quote reserved words, no number without a tool result, answer in the question's language). `describe_table` returns columns, their comments and three sample rows; `run_sql` returns up to 200 rows to the UI but only the first 30 to the model, with a flag when more exist. Text the model streams before a tool call is shown as a thought, not as the answer.

## API

The API has one streaming endpoint for questions and three read endpoints; every `/api` call needs the `X-API-Key` header when `API_KEY` is set, and nginx adds it for the browser.

| Method and path | Request | Response |
| --- | --- | --- |
| `POST /api/chat` | `{"messages": [{"role": "user", "content": "..."}], "dataset": "financial"}`; 1 to 50 messages of up to 2,000 characters, the last from the user; `dataset` optional | `text/event-stream` of the events below; 404 for an unknown dataset, 422 for invalid input |
| `GET /api/datasets` | none | `[{"name", "description", "tables", "default"}]`, only datasets that loaded |
| `GET /api/schema?dataset=` | optional dataset name | `{"dataset", "schema"}`: the exact schema text the model sees |
| `GET /health` | none | `{"status": "ok"}`, no key needed |

**Stream events** (`data: <json>` lines, in order):

| Event | Fields | Meaning |
| --- | --- | --- |
| `token` | `text` | A piece of model text; text before a tool call is shown as a thought, after the last one as the answer |
| `tool_call` | `id`, `name`, `arguments` | The model asked for `run_sql` or `describe_table` |
| `tool_result` | `id`, `name`, `ok`, then `columns`, `rows`, `truncated` or `error` | The tool's outcome, matched to its call by `id` |
| `error` | `message` | The run failed (model unreachable, step limit reached) |
| `done` | `steps` | The run finished with an answer |

The API keeps no server-side conversation state: the client resends the last 10 messages. That makes every request independent, so any API replica can serve it.

## Data model

Each dataset is its own PostgreSQL database, and its glossary lives in that database as `COMMENT ON` text, so the data and its meaning are versioned and deployed together.

| Dataset | Tables | Largest table | Source and licence | Glossary |
| --- | --- | --- | --- | --- |
| `chinook` | 11 (music store: artists to invoices) | `playlist_track`, 8,715 rows | Chinook, MIT, committed to the repository | Database description only |
| `financial` | 8 (`client`, `account`, `disp`, `trans`, `loan`, `card`, `order`, `district`) | `trans`, 1,056,320 rows | PKDD'99 via hadley/loan-application at a pinned commit, SHA-256 checked; built locally because the copy has no licence file | Every table, plus each coded or opaque column (Czech codes, `a2` to `a16`) |

**How the glossary reaches the model.** At startup the API reads `information_schema`, `pg_constraint`, `obj_description` and `col_description`, and renders one block per table: its columns, its comment, a line per commented column, then its primary and foreign keys. The bank schema renders to 4,665 characters. A new dataset needs only a database URL and, ideally, comments.

**Compatibility with BIRD.** Table and column names match BIRD's `financial` database, so BIRD's gold SQL runs after transpiling from SQLite; 6 of the 32 queries needed a hand fix. District columns are stored in lower case (`a3`), so BIRD's unquoted `A3` resolves.

**Evaluation data** lives in the repository as JSON lines: `eval/questions.jsonl` (10 Chinook questions) and `eval/bird_financial.jsonl` (32 BIRD questions with their evidence text, PostgreSQL and original SQLite gold SQL, difficulty and comparison mode).

## Security model

Model-written SQL is treated like user input from the internet: three independent layers stand between it and the data, and any one of them alone stops a write.

| Layer | Mechanism | Stops | Tested by |
| --- | --- | --- | --- |
| 1. Static guard (`app/sql_guard.py`) | Parse with sqlglot; allow exactly one `SELECT`/`WITH`/`UNION`; reject DML, DDL, `SELECT INTO`, `FOR UPDATE`, `pg_*` and `lo_*` functions, system catalogs, other schemas, queries over 4,000 characters | Obvious misuse, early, with an error message the model can act on | 32 guard cases |
| 2. Database role (`db/02_readonly.sh`) | `nlq_readonly` has `SELECT` only, `default_transaction_read_only = on`, a 10-connection limit, no `CREATE` on `public` | A write that slips past the parser | `DELETE` sent past the guard is refused by PostgreSQL |
| 3. Execution limits (`app/db.py`) | Read-only transaction, `statement_timeout` 15 s, server-side cursor fetching at most 201 rows | A query that would hold the database or flood memory | `pg_sleep(5)` cancelled at a 2 s limit in tests |

**Around the data path:** the API key is added by nginx so it never ships in the JavaScript bundle; CORS is limited to the UI origin; the model sees at most 30 rows per result; the default model runs on the client's own hardware.

**Known gaps:** one shared key means no per-user identity, no audit trail and no row-level restrictions. A read-only role still reads every table it is granted, so sensitive columns must be left out of the grant or masked in a view before real customer data is connected.

## Key decisions and trade-offs

The design's breaking point is schema size: putting the whole schema and glossary in every prompt is simple and accurate up to a few dozen tables, then stops fitting.

| Decision | Solves | Worsens | Change it when |
| --- | --- | --- | --- |
| Tool-calling agent loop instead of one-shot text-to-SQL | Recovers from its own SQL errors; can inspect values before querying | 2 to 4 model calls per question: slower and costlier | Latency budget is under about 5 s, or the model is reliable in one shot |
| Whole schema and glossary in the system prompt | No retrieval step to get wrong; every name is visible | Prompt grows with every table; tokens paid on every call | More than about 30 tables, or prompts beyond a few thousand tokens: add embedding retrieval over table and column comments |
| Glossary as `COMMENT ON` in the database | Meaning ships with the data; no code per dataset; works with any SQL client | Comments must be maintained by whoever owns the schema | Business definitions need review and versioning beyond what comments give: move to a semantic layer |
| OpenAI-compatible client, Ollama by default | Swap self-hosted and hosted models (Azure OpenAI, vLLM) by configuration | Lowest common denominator of features; small local models are weaker | A specific provider's features (structured outputs, caching) are needed |
| Server-sent events, one-way | Simple streaming through nginx with buffering off; plain HTTP | No mid-run messages from the client except closing the connection | Users need to steer a running agent |
| Stateless API, client resends history | Any replica serves any request; nothing to store or expire | History travels on every call; capped at 10 messages | Long sessions, or audit needs the server to own the conversation |
| One database per dataset, a pool each | Isolation; a missing dataset is skipped, not fatal | One pool per dataset per replica: connections grow as datasets × replicas | Tens of datasets: put PgBouncer in front |
| Execution accuracy as the metric | Judges the result, not the SQL text; matches BIRD | Two different queries that return the same rows by chance both pass | Wrong-but-equal results show up in review: add result-shape checks or a human review sample |

## Failure modes and degradation

The most dangerous failure is silent: a well-formed query that answers a different question. Every other failure below ends in a visible error, and nothing retries automatically, so an outage cannot be amplified by retries.

| Failure | What happens now | What the user sees | Next improvement |
| --- | --- | --- | --- |
| Plausible but wrong SQL | Nothing detects it | A confident answer, with its SQL and rows shown | Measure on BIRD; show the glossary terms used; flag answers built on an empty or truncated result |
| Model server down or slow | Call fails or hits the 120 s client timeout; the run ends with an `error` event | Error message in the answer bubble | Health check on the model at startup; a second model replica |
| Model never stops calling tools | Stopped after 6 model calls | "Stopped after 6 steps" | Report the last successful result instead of only an error |
| Malformed tool arguments or unknown tool | Returned to the model as a tool error | A red step, then usually a corrected one | None needed |
| Slow or huge query | Cancelled at 15 s, or cut at 200 rows; the error or `truncated` flag goes back to the model | A red step, or a "row limit" note under the table | Ask the model for aggregates when it hits the limit |
| Database down at startup | That dataset is skipped; others load | The dataset is missing from the picker | Retry loading in the background |
| Database down while running | Query error returned to the model as a tool error | The model reports it cannot reach the data | Circuit breaker per dataset |
| User presses Stop | The browser aborts the stream | "Stopped." | Confirm the server cancels the model call too (not yet verified) |

**Single points of failure in the pilot setup:** one API instance, one model server and one PostgreSQL server. That is accepted for a pilot with a 99.5% target; the cloud deployment below removes the first and the last.

## Scale evolution and target deployment

Growth hits model capacity first, then schema size, then connection count; the database itself stays small for a long time.

| Stage | Load | What breaks first | Change | Signal to act on |
| --- | --- | --- | --- | --- |
| Pilot (now) | 1,000 questions/day, about 3 in flight | Nothing at this size | One instance of each service | Baseline p50 and accuracy recorded |
| 10× | 10,000/day, about 30 in flight | Model generation slots; answers queue behind each other | Several model replicas behind the OpenAI-compatible endpoint (vLLM batches well); 2 or more API replicas | p90 latency over 60 s, or GPU saturated |
| More datasets or a warehouse | Tens of datasets, hundreds of tables | Prompt size; connection count (datasets × replicas × 5) | Embedding retrieval over table and column comments; PgBouncer; read replicas for heavy datasets | Schema text over a few thousand tokens; connection limit warnings |
| 100× | 100,000/day | Cost per question | Cache answers to repeated questions per dataset version; route simple questions to a smaller model | Model cost per question rising faster than usage |

**Target cloud deployment (v0.4, Azure preferred).** The mapping below keeps the code unchanged; only configuration differs. Service choices and regional GPU availability need verification before committing.

| Component | Local (v0.2) | Azure target |
| --- | --- | --- |
| UI and API | nginx and FastAPI containers in Docker Compose | Azure Container Apps, 2 or more API replicas |
| PostgreSQL | `postgres:16` container | Azure Database for PostgreSQL Flexible Server |
| Model | Ollama container | Azure OpenAI (if the client allows a hosted model), or vLLM on a GPU container or VM |
| Secrets | `.env` file | Azure Key Vault, read through managed identity |
| Delivery | GitHub Actions runs tests | GitHub Actions builds images and deploys on merge |

## Open questions

- [ ] Does a stopped browser request cancel the in-flight model call on the server, or does generation run on? Needs a test.
- [ ] Which baseline model fits the latency budget on available hardware, and does it support tool calling reliably through Ollama?
- [ ] Is a hosted model (Azure OpenAI) acceptable for the demo, given questions and result rows leave the network?
- [ ] Should answers built on a truncated or empty result carry a visible warning, enforced in code rather than in the prompt?
- [ ] Who owns the glossary comments in a client deployment, and how are changes reviewed?
