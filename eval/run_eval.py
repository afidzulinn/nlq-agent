"""Execution-accuracy evaluation for the NLQ agent.

For every question the script
  1. runs the reference SQL on the database,
  2. asks the running API the same question and takes the SQL of the agent's last successful
     run_sql call,
  3. runs that SQL itself on the same database (so the API's row limit does not matter), and
  4. compares the two results. Column names are ignored and numbers are rounded to 2 decimals.

Comparison per question (field "compare"): "ordered" (same rows, same order), "multiset" (same
rows, any order) or "set" (same distinct rows, any order; BIRD's rule).

    # The 10 hand-written Chinook questions
    python eval/run_eval.py --db "$CHINOOK_URL" --dataset chinook --questions eval/questions.jsonl

    # The 32 BIRD Mini-Dev questions on the Czech bank data, with BIRD's hint text added
    python eval/run_eval.py --db "$FINANCIAL_URL" --dataset financial \
        --questions eval/bird_financial.jsonl --with-evidence --out results.jsonl

    # Only check that the reference SQL runs
    python eval/run_eval.py --db "$CHINOOK_URL" --questions eval/questions.jsonl --check-reference

The rounding makes this slightly more lenient than BIRD's official scorer, and numbers from a
handful of questions have wide error bars. Report them as what they are.
"""

import argparse
import json
import sys
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path

import httpx
import psycopg

DEFAULT_QUESTIONS = Path(__file__).with_name("questions.jsonl")


def normalise(value):
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return round(float(value), 2)
    if isinstance(value, str):
        return value.strip()
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def normalise_rows(rows):
    return [tuple(normalise(v) for v in row) for row in rows]


def same_result(expected, actual, mode):
    expected, actual = normalise_rows(expected), normalise_rows(actual)
    if mode == "ordered":
        return expected == actual
    if mode == "set":
        return set(expected) == set(actual)
    return Counter(expected) == Counter(actual)


def comparison_mode(question):
    if "compare" in question:
        return question["compare"]
    return "ordered" if question.get("ordered") else "multiset"


def load_questions(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


def run_sql(conn, sql, timeout_ms=30000):
    with conn.cursor() as cur:
        cur.execute(f"SET statement_timeout = {int(timeout_ms)}")
        cur.execute(sql)
        return cur.fetchall()


def ask_agent(client, api, dataset, question, key):
    headers = {"X-API-Key": key} if key else {}
    body = {"messages": [{"role": "user", "content": question}]}
    if dataset:
        body["dataset"] = dataset
    events = []
    with client.stream("POST", f"{api}/api/chat", json=body, headers=headers) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


def last_successful_sql(events):
    """The query of the agent's last run_sql call that the server reported as successful."""
    calls = {e["id"]: e for e in events if e["type"] == "tool_call"}
    for event in reversed(events):
        if event["type"] == "tool_result" and event.get("ok") and event.get("name") == "run_sql":
            try:
                return json.loads(calls[event["id"]]["arguments"])["query"]
            except (KeyError, ValueError, TypeError):
                return None
    return None


def prompt_for(question, with_evidence):
    if with_evidence and question.get("evidence"):
        return f"{question['question']}\nHint: {question['evidence']}"
    return question["question"]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--db", required=True, help="Connection URL of the dataset's database")
    parser.add_argument("--dataset", default=None, help="Dataset name the API should use")
    parser.add_argument("--questions", default=str(DEFAULT_QUESTIONS))
    parser.add_argument("--api-key", default=None)
    parser.add_argument("--with-evidence", action="store_true", help="Append BIRD's evidence hint")
    parser.add_argument("--limit", type=int, default=None, help="Only the first N questions")
    parser.add_argument("--out", default=None, help="Write one JSON line per question here")
    parser.add_argument("--check-reference", action="store_true", help="Only run the reference SQL")
    args = parser.parse_args()

    questions = load_questions(args.questions)[: args.limit]
    results = []
    with psycopg.connect(args.db, autocommit=True) as conn, httpx.Client(timeout=600) as client:
        conn.read_only = True
        for q in questions:
            expected = run_sql(conn, q["reference_sql"])
            if args.check_reference:
                print(f"ok    {q['id']:<22} {len(expected)} row(s)")
                continue

            record = {"id": q["id"], "difficulty": q.get("difficulty")}
            started = time.perf_counter()
            try:
                events = ask_agent(client, args.api, args.dataset, prompt_for(q, args.with_evidence), args.api_key)
            except httpx.HTTPError as exc:
                record.update(verdict="request failed", detail=str(exc))
                results.append(record)
                print(f"FAIL  {q['id']:<22} request failed: {exc}")
                continue
            record["seconds"] = round(time.perf_counter() - started, 1)
            record["tool_calls"] = sum(1 for e in events if e["type"] == "tool_call")
            sql = last_successful_sql(events)
            record["agent_sql"] = sql

            if sql is None:
                record["verdict"] = "no successful query"
            else:
                try:
                    actual = run_sql(conn, sql)
                    record["verdict"] = "correct" if same_result(expected, actual, comparison_mode(q)) else "wrong result"
                except psycopg.Error as exc:
                    record.update(verdict="agent SQL failed on re-run", detail=str(exc).splitlines()[0])
            results.append(record)
            mark = "ok  " if record["verdict"] == "correct" else "FAIL"
            print(
                f"{mark}  {q['id']:<22} {record['verdict']:<20} "
                f"{record['tool_calls']} tool call(s), {record['seconds']}s"
            )

    if args.check_reference:
        return 0

    if args.out:
        Path(args.out).write_text("".join(json.dumps(r, default=str) + "\n" for r in results))

    passed = sum(r["verdict"] == "correct" for r in results)
    print(f"\nExecution accuracy: {passed}/{len(results)} = {passed / max(len(results), 1):.0%}")
    by_difficulty = {}
    for r in results:
        if r.get("difficulty"):
            total, ok = by_difficulty.get(r["difficulty"], (0, 0))
            by_difficulty[r["difficulty"]] = (total + 1, ok + (r["verdict"] == "correct"))
    for level, (total, ok) in sorted(by_difficulty.items()):
        print(f"  {level:<12} {ok}/{total}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
