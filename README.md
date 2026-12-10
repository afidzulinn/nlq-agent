# NLQ Agent: ask a database questions in plain language

A small, complete example of an LLM agent that answers questions about a PostgreSQL database.
The user types a question, the agent decides which tables to inspect, writes SQL, runs it, reads
the result (and fixes its own mistakes), then answers. The interface streams every step, so you can
see the SQL it ran and the rows it got back.

- **Backend:** FastAPI, an OpenAI-compatible LLM client, `psycopg` 3, `sqlglot`
- **LLM:** any OpenAI-compatible endpoint. The default setup uses an open-source model served by Ollama.
- **Frontend:** React + TypeScript (Vite), streaming over Server-Sent Events
- **Data:** two datasets, chosen in the UI:
  - [Chinook](https://github.com/lerocha/chinook-database), a sample music store (11 tables, MIT licence, see `db/CHINOOK-LICENSE.md`)
  - the PKDD'99 Financial ("Berka") data of a Czech bank: 8 tables, 1,056,320 transactions, 682 loans,
    with Czech codes that need a business glossary (built locally, see below)
- **Evaluation:** 10 hand-written Chinook questions and the 32 [BIRD](https://bird-bench.github.io)
  Mini-Dev questions on the bank data, scored by execution accuracy
- **Packaging:** Docker Compose (Postgres, Ollama, API, nginx) and a GitHub Actions workflow

```
 Browser (React) ──SSE──> nginx ──> FastAPI ──> agent loop ──> LLM (Ollama, OpenAI-compatible API)
                                       │            │
                                       │            └─ tools: describe_table, run_sql
                                       └─ read-only role ──> PostgreSQL (chinook, financial)
```

Design documents: [product requirements](docs/PRD.md) and [system design](docs/system-design.md).

## Quick start (Docker)

```bash
cp .env.example .env            # set both passwords
pip install pyarrow && python db/financial/build_financial.py   # optional: the bank dataset
docker compose up -d --build
docker compose exec ollama ollama pull qwen2.5:7b-instruct
open http://localhost:8080
```

The first start loads the data and creates the read-only database role. Skip the build step and the
stack starts with Chinook only. The init scripts run only on an empty volume: to add the bank data
later, `docker compose down -v` and start again. With no GPU the
7B model works but is slow (expect tens of seconds per answer). With an NVIDIA GPU, uncomment the
`deploy` block under `ollama` in `docker-compose.yml`.

## Run without Docker

```bash
# Backend (needs a Postgres with Chinook loaded: psql -f db/01_chinook.sql, then bash db/02_readonly.sh)
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
export DATASETS='{"chinook": "postgresql://nlq_readonly:<pw>@localhost:5432/chinook",
                  "financial": "postgresql://nlq_readonly:<pw>@localhost:5432/financial"}'
# or a single database: export DATABASE_URL=postgresql://nlq_readonly:<pw>@localhost:5432/chinook
export LLM_BASE_URL=http://localhost:11434/v1 LLM_MODEL=qwen2.5:7b-instruct
uvicorn app.main:app --reload

# Frontend, in another terminal
cd frontend && npm install && npm run dev      # http://localhost:5173
```

To try the UI without any model, run the stub that plays a fixed script:
`uvicorn tests.fake_llm_server:app --port 9999` and start the API with
`LLM_BASE_URL=http://localhost:9999/v1`. It is a test double, not a language model.

## The bank dataset and its glossary

`db/financial/build_financial.py` downloads the cleaned PKDD'99 tables from
[hadley/loan-application](https://github.com/hadley/loan-application) (a pinned commit, checked by
SHA-256) and writes `db/financial/financial.sql.gz`. That source has no licence file, so this repository
does not include the data itself; the script fetches it.

The data is realistic in the ways enterprise data is awkward: codes such as `PRIJEM`, `VYDAJ` and
`POPLATEK MESICNE` are Czech, district attributes are named `a2` to `a16`, and `order` is a reserved
word. The script stores the meaning of every code as `COMMENT ON TABLE/COLUMN`. The agent reads those
comments at startup and puts them in its schema prompt, so the glossary lives in the database, next to
the data, and works for any database that has comments. No code is specific to this dataset.

Table and column names match BIRD's `financial` database, so BIRD's questions run against it.

## How the agent works

`backend/app/agent.py` runs a bounded tool-calling loop (default 6 model calls):

1. The system prompt contains the database's own description and the full schema (tables, columns,
   table and column comments, primary and foreign keys), read from the database at startup, so the
   model never has to guess names or codes.
2. The model may call `describe_table` (columns plus three sample rows, useful for learning value
   formats such as country names) and `run_sql` (one SELECT).
3. Every tool result goes back to the model. SQL errors are returned as text, so the model can read
   `column "x" does not exist` and correct itself. The tests cover this recovery path.
4. The final text is streamed token by token. Text streamed before a tool call is shown as a
   "thought" step instead of the answer.

The model only sees the first 30 rows of a result (`MODEL_ROWS`), to protect its context window.
The UI receives up to `MAX_ROWS` (200).

## Safety model

Model-generated SQL is untrusted input. Three independent layers apply:

| Layer | What it does | Where |
|---|---|---|
| Static check | Parses with `sqlglot`; accepts one SELECT only; rejects DML/DDL, `SELECT INTO`, `FOR UPDATE`, `pg_*` and `lo_*` functions, system catalogs, other schemas | `app/sql_guard.py` |
| Database role | `nlq_readonly` has only `SELECT`, `default_transaction_read_only = on`, a connection limit | `db/02_readonly.sh` |
| Execution limits | Read-only transaction, `statement_timeout`, server-side cursor that fetches at most `MAX_ROWS + 1` rows | `app/db.py` |

`tests/test_db.py` checks that a `DELETE` is refused by the database itself even when the static check
is bypassed, and that a slow query is cancelled by the timeout.

## Tests

```bash
cd backend
TEST_DATABASE_URL=postgresql://nlq_readonly:<pw>@localhost:5432/chinook \
TEST_FINANCIAL_DATABASE_URL=postgresql://nlq_readonly:<pw>@localhost:5432/financial python -m pytest -q
cd ../eval && python -m pytest -q test_run_eval.py
cd ../frontend && npm test
```

- SQL guard: 32 cases (allowed and rejected queries)
- Database: truncation, JSON conversion, read-only enforcement, timeout, glossary comments in the schema prompt
- Agent loop with a scripted LLM: tool use, self-correction, invalid arguments, step limit, LLM failure
- End to end: HTTP client, FastAPI, the OpenAI SDK, a stub LLM server and Postgres, both datasets,
  and a dataset whose database is unreachable (skipped at startup)
- Evaluation script: comparison modes, rounding, picking the agent's last successful query
- Frontend: event reducer and the SSE parser (including chunks split at arbitrary points)

## Measuring accuracy

`eval/run_eval.py` computes execution accuracy. For each question it runs the reference SQL, asks the
API, takes the SQL of the agent's last successful `run_sql` call, runs that SQL itself (so the API's
row limit does not matter) and compares the two results. Column names are ignored and numbers are
rounded to 2 decimals.

| Question set | Questions | Compared as | Source |
|---|---|---|---|
| `eval/questions.jsonl` | 10, Chinook | ordered or multiset, per question | written for this project |
| `eval/bird_financial.jsonl` | 32, bank data (3 simple, 22 moderate, 7 challenging) | set, as BIRD does | BIRD Mini-Dev, CC BY-SA 4.0, see `eval/BIRD-NOTICE.md` |

```bash
python eval/run_eval.py --db "$CHINOOK_URL" --dataset chinook --questions eval/questions.jsonl
python eval/run_eval.py --db "$FINANCIAL_URL" --dataset financial \
    --questions eval/bird_financial.jsonl --with-evidence --out results.jsonl
python eval/run_eval.py --db "$FINANCIAL_URL" --questions eval/bird_financial.jsonl --check-reference
```

`--with-evidence` appends BIRD's hint text to each question, which is BIRD's standard setting. Run it
both with and without: the gap shows how much the glossary comments do on their own.

BIRD ships its gold SQL for SQLite. `eval/build_bird_financial.py` transpiled it to PostgreSQL with
sqlglot and six queries were fixed by hand; all 32 run on the local data. The data comes from a
different copy of PKDD'99 than BIRD's, and the rounding is more lenient than BIRD's scorer, so
**scores here are not comparable with the BIRD leaderboard.**

**No real-model score is published here.** The repository was built and tested without access to a GPU
or a downloaded model, so the numbers for your chosen model are yours to measure. With 32 questions,
one question is 3 percentage points; report the count, not just the percentage.

## Known limitations

- **Model quality decides accuracy.** Small open-source models (7B) often fail on multi-join questions
  or tool-calling format. Try a larger model or `LLM_MODEL` with strong tool support.
- **The whole schema goes into the prompt.** That is fine for 8 to 11 tables (the bank schema with its
  glossary is about 4,700 characters). A warehouse with hundreds of tables needs schema retrieval
  (embeddings over table and column descriptions) first.
- **The glossary covers codes, not business definitions.** Terms like "active customer" or
  "non-performing loan" still need agreed definitions before anyone should trust the numbers.
- **Authentication is minimal.** `API_KEY` is a shared secret, and nginx adds it for every browser
  visitor, so it only protects the backend from direct access. Put real user authentication
  (SSO, OAuth) in front before exposing this.
- **No rate limiting, audit log or per-user quotas.**
- **Conversation memory is stateless:** the client resends the last 10 messages.
- **The Docker setup was written and syntax-checked but not built in the environment where this code
  was produced** (no Docker daemon there). Expect to fix small issues on first run.

## Layout

```
backend/    FastAPI app (app/), tests (tests/), Dockerfile
frontend/   React UI (src/), nginx template, Dockerfile
db/         Chinook SQL, read-only role script, licence; financial/ builds the bank data
eval/       Question sets with reference SQL, the scoring script and its tests
docs/       PRD.md (product requirements) and system-design.md (architecture, trade-offs, failure modes)
```
