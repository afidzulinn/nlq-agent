# BIRD questions

`bird_financial.jsonl` contains the 32 questions on the `financial` database from the
BIRD Mini-Dev set (https://github.com/bird-bench/mini_dev, https://bird-bench.github.io),
by Li et al., "Can LLM Already Serve as A Database Interface? A BIg Bench for Large-Scale
Database Grounded Text-to-SQLs" (NeurIPS 2023).

BIRD is licensed under CC BY-SA 4.0 (https://creativecommons.org/licenses/by-sa/4.0/).
This file is a derivative work under the same licence. Changes made here:

- the gold SQL was transpiled from SQLite to PostgreSQL with sqlglot (`reference_sql`;
  the original is kept in `reference_sql_sqlite`);
- six queries were edited by hand so they run on PostgreSQL (`hand_fixed: true`):
  `SUM(boolean)` rewritten as `SUM(CASE ... END)`, a `LIKE` on a date column cast to text,
  and a year difference rewritten with `EXTRACT`.

The data these questions run on is loaded by `db/financial/build_financial.py`. It comes from a
different copy of the PKDD'99 dataset than the one BIRD ships, so scores here are not directly
comparable with the BIRD leaderboard.
