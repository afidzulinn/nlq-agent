"""Regenerate eval/bird_financial.jsonl from the BIRD Mini-Dev repository.

The 32 Mini-Dev questions on the `financial` database are the PKDD'99 Czech bank data that
db/financial/build_financial.py loads. BIRD ships the gold SQL in SQLite dialect; this script
transpiles it to PostgreSQL with sqlglot, applies a few hand fixes where the transpiled SQL does
not run, and checks that every query runs on the local database.

    git clone --depth 1 https://github.com/bird-bench/mini_dev /tmp/mini_dev
    python eval/build_bird_financial.py /tmp/mini_dev "$FINANCIAL_DATABASE_URL"

BIRD is licensed CC BY-SA 4.0 (https://bird-bench.github.io). The generated file is a derivative
and carries the same licence; see eval/BIRD-NOTICE.md.
"""

import json
import re
import sys
from pathlib import Path

import psycopg
import sqlglot

OUT = Path(__file__).with_name("bird_financial.jsonl")

# PostgreSQL has no SUM(boolean); count matches explicitly.
_SUM_BOOL = re.compile(r"SUM\((\w+\.\w+|\w+) = ('[^']*')\)")

# Hand fixes for queries whose transpiled form still fails on PostgreSQL.
FIXES = {
    129: lambda sql: sql.replace("T3.date LIKE '1996-01%'", "CAST(T3.date AS TEXT) LIKE '1996-01%'"),
    194: lambda sql: sql.replace(
        "TO_CHAR(CAST(CURRENT_TIMESTAMP AS TIMESTAMP), 'YYYY') - TO_CHAR(CAST(T3.birth_date AS TIMESTAMP), 'YYYY')",
        "EXTRACT(YEAR FROM CURRENT_DATE) - EXTRACT(YEAR FROM T3.birth_date)",
    ),
}


def to_postgres(question_id: int, sqlite_sql: str) -> tuple[str, bool]:
    pg = sqlglot.transpile(sqlite_sql, read="sqlite", write="postgres")[0]
    fixed = _SUM_BOOL.sub(r"SUM(CASE WHEN \1 = \2 THEN 1 ELSE 0 END)", pg)
    if question_id in FIXES:
        fixed = FIXES[question_id](fixed)
    return fixed, fixed != pg


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    repo, db_url = Path(sys.argv[1]), sys.argv[2]
    source = repo / "finetuning" / "inference" / "mini_dev_prompt.jsonl"
    items = [json.loads(line) for line in source.read_text().splitlines() if line.strip()]
    items = [i for i in items if i["db_id"] == "financial"]

    records = []
    with psycopg.connect(db_url, autocommit=True) as conn:
        for item in items:
            pg_sql, edited = to_postgres(item["question_id"], item["SQL"])
            with conn.cursor() as cur:
                cur.execute("SET statement_timeout = '30s'")
                cur.execute(pg_sql)  # raises if the reference query does not run
                n_rows = len(cur.fetchall())
            records.append(
                {
                    "id": f"bird_{item['question_id']}",
                    "question": item["question"],
                    "evidence": item["evidence"],
                    "difficulty": item["difficulty"],
                    "compare": "set",  # BIRD's execution accuracy compares result sets
                    "reference_sql": pg_sql,
                    "reference_sql_sqlite": item["SQL"],
                    "hand_fixed": edited,
                    "reference_rows": n_rows,
                }
            )
            print(f"ok  bird_{item['question_id']:<5} {item['difficulty']:<12} {n_rows} row(s)")

    OUT.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))
    print(f"wrote {len(records)} questions to {OUT}")


if __name__ == "__main__":
    main()
