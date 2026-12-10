# NLQ Agent PRD

10 Dec 2026 · Afidz Ulinnuha

## Summary

NLQ Agent lets a business user ask a relational database a question in plain language and get an answer, the SQL that produced it, and the rows behind it. It targets the gap between people who own business questions and the few analysts who can write SQL against a schema full of codes and joins.

Version 0.2 is a working portfolio project: a FastAPI backend with a tool-calling agent, a React UI that streams every step, two PostgreSQL datasets (Chinook and the PKDD'99 Czech bank data), a read-only safety model, and an execution-accuracy harness with 32 BIRD Mini-Dev questions. It has 82 automated tests. It has not yet been run against a real LLM, built in Docker, or deployed to a cloud.

## Users and use cases

The primary user is a business stakeholder who knows the question but not the schema. The secondary users are the analysts and consultants who set the system up for a client and must be able to defend its answers.

| User | Example question | What they need from the answer |
| --- | --- | --- |
| Bank risk or credit analyst | "Which region has the highest share of loans in arrears?" | A number they can trust, and the definition behind it |
| Branch or product manager | "Berapa nasabah perempuan yang punya kartu gold?" | An answer in their own language, without learning SQL |
| Data or AI consultant (deploys it for a client) | "Why did it return 13 and not 14?" | The exact SQL and rows, to verify and explain |
| Data owner or IT security | "Can this change or leak data?" | Proof that it is read-only and bounded |

The two datasets stand in for these settings: Chinook for a retail sales schema, and the Czech bank data for a financial-services schema with coded values and an awkward data model.

## Goals and non-goals

**Goals**

1. Answer single-turn and short follow-up questions on a relational database correctly, and show the evidence (SQL and rows) for every answer.
2. Never change data, and never let one question exhaust the database.
3. Work on a new schema without code changes: the schema and its business glossary are read from the database.
4. Measure accuracy with a repeatable, public method, so claims about the system can be checked.

**Non-goals for this version**

- Writing to the database, or any action beyond SELECT.
- Dashboards, charts or scheduled reports.
- Per-user authentication, row-level security and audit logging. These are required before a real client deployment, and are listed under releases.
- Schemas with hundreds of tables. The whole schema goes into the prompt, which fits 8 to 11 tables.
- Agreed business metric definitions ("active customer", "non-performing loan"). The glossary explains codes, not policy.

## Functional requirements

Nine of the twelve requirements are built; the three open ones are needed before a client pilot.

| ID | Requirement | Priority | Status |
| --- | --- | --- | --- |
| F1 | Accept a question in plain language (English or Indonesian) and answer in the same language | Must | Done |
| F2 | Generate and run read-only SQL against the selected dataset, retrying after a database error | Must | Done |
| F3 | Show the SQL and the result rows for every step, streamed as they happen | Must | Done |
| F4 | Refuse anything other than a single SELECT, with a reason the model can act on | Must | Done |
| F5 | Read the schema, table and column comments (the glossary) from the database at startup | Must | Done |
| F6 | Let the user pick a dataset; skip a dataset whose database is unreachable | Must | Done |
| F7 | Keep short conversational context (last 10 messages) for follow-up questions | Should | Done |
| F8 | Let the user stop a running answer | Should | Done |
| F9 | Score execution accuracy on a question set, per difficulty level | Should | Done |
| F10 | Per-user sign-in (SSO or OAuth) and an audit log of every question and query | Must | Planned |
| F11 | Run on a managed cloud (Azure preferred) with secrets outside the code | Should | Planned |
| F12 | Retrieve only the relevant tables for large schemas (embedding search over the glossary) | Could | Not started |

## Non-functional requirements

Safety limits are fixed in configuration today; latency and availability targets are proposals until a real model has been measured.

| Area | Requirement | Current setting or evidence |
| --- | --- | --- |
| Safety | No statement other than one SELECT reaches the database | sqlglot guard, 32 test cases |
| Safety | Writes fail even if the guard is bypassed | SELECT-only role with read-only transactions, tested |
| Safety | One query cannot hold the database | 15 s statement timeout; at most 200 rows fetched |
| Cost and context | Bounded model usage per question | At most 6 model calls; the model sees at most 30 rows per result |
| Input limits | Bounded request size | Message up to 2,000 characters; last 10 messages kept |
| Latency (proposed) | First visible step within 5 s; full answer within 30 s at p50 | Not measured; depends on model size and GPU |
| Availability (proposed) | 99.5% during a pilot, single region | Not measured; one instance per service today |
| Portability | New schema without code changes | Schema, comments and description read at startup |
| Transparency | Every number in an answer is traceable to a query result | SQL and rows streamed to the UI; prompt forbids unsupported numbers |

## Success metrics

No metric has a measured value yet: the first step of the next release is a baseline run with a real model, and targets are set from it.

| Metric | Definition | How it is measured | Target |
| --- | --- | --- | --- |
| Execution accuracy, bank data | Questions whose agent result equals the reference result (as a set), out of 32 | `eval/run_eval.py` on `eval/bird_financial.jsonl` | Set after baseline; report as a count, e.g. 19/32 |
| Execution accuracy by difficulty | Same, split into simple (3), moderate (22), challenging (7) | Same run | Report only; samples are too small for targets |
| Glossary uplift | Accuracy with BIRD's hint text minus accuracy without it | Two runs, with and without `--with-evidence` | A smaller gap means the database comments carry the knowledge |
| Execution accuracy, Chinook | Same metric on the 10 hand-written questions | `eval/questions.jsonl` | 10/10 before any release |
| Self-correction rate | Questions where a failed query was followed by a correct one | `tool_calls` and verdicts in the `--out` file | Report only |
| Latency | Seconds from question to final answer, p50 and p90 | `seconds` in the `--out` file | Proposed: p50 under 30 s |
| Safety incidents | Writes, guard bypasses or runaway queries | Database logs and the test suite | Zero |

One question on the bank set is about 3 percentage points, so a change of one or two questions between runs is noise, not progress. Scores are not comparable with the BIRD leaderboard: the data is a different copy of PKDD'99 and the scorer rounds numbers to 2 decimals.

## Releases

Two releases have shipped; each next release starts only when the previous one meets its exit criterion.

| Release | Scope | Exit criterion | Status |
| --- | --- | --- | --- |
| v0.1 | Agent loop, read-only guard, Chinook, React streaming UI, Docker Compose, 10-question eval | Tests pass end to end with a stub LLM | Shipped 7 Dec 2026 |
| v0.2 | Czech bank dataset, glossary in database comments, dataset picker, BIRD evaluation (32 questions) | All 32 reference queries run on PostgreSQL | Shipped 10 Dec 2026 |
| v0.3 Baseline | Run with a real open-source model; build and run the Docker stack; publish the first scores | Scores recorded with and without hints; Docker stack runs from a clean checkout | Next |
| v0.4 Cloud | Deploy to Azure (container hosting, managed PostgreSQL, secrets in a vault); CI deploys on merge | Public demo URL; no secret in the repository | Planned |
| v0.5 Pilot-ready | Per-user sign-in, audit log, rate limits; schema retrieval for large schemas | Security review checklist passes | Planned |

## Risks and open questions

The largest risk is accuracy: a confident wrong number is worse than no answer, and it has not been measured yet.

| Risk | Effect | Mitigation |
| --- | --- | --- |
| A small open-source model writes wrong SQL on multi-join questions | Plausible but wrong numbers | Show SQL and rows on every answer; measure on BIRD before any demo; try a larger model if the baseline is weak |
| The model fills gaps with guessed definitions ("in debt" = status D, or B and D?) | Answers that differ from the bank's own reports | Glossary comments; agreed metric definitions per client before a pilot |
| Licence of the Berka data copy is unclear | The data cannot be redistributed in the repository | Data is downloaded at build time, not committed; confirm terms before a public demo |
| Questions and results may contain customer data | Data leaves the client's boundary if a hosted LLM is used | Self-hosted model by default; a hosted model only with the client's approval |
| Shared API key, no per-user identity | Anyone with the UI can query every dataset | Per-user sign-in and audit log in v0.5, before any client data |

**Open questions**

- [ ] Which model to use for the baseline (size, and whether a hosted model such as Azure OpenAI is acceptable for the demo)?
- [ ] What accuracy on the bank set is good enough to show a client, given the result is always shown with its SQL?
- [ ] Should the demo answer in Indonesian by default for Indonesian clients?
