"""Evaluate the SQL and final response of the NLQ agent.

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

    # Run bilingual conversations and check the final number and unit
    python eval/run_eval.py --db "$CHINOOK_URL" --dataset chinook --questions eval/conversations.jsonl

    # Only check that the reference SQL runs
    python eval/run_eval.py --db "$CHINOOK_URL" --questions eval/questions.jsonl --check-reference

The rounding makes this slightly more lenient than BIRD's official scorer, and numbers from a
handful of questions have wide error bars. Report them as what they are.
"""

import argparse
import json
import math
import os
import sys
import time
from collections import Counter
from contextlib import nullcontext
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
    questions = [json.loads(line) for line in Path(path).read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    seen = set()
    for question in questions:
        if question["id"] in seen:
            raise ValueError(f"Duplicate question ID: {question['id']}")
        parent = question.get("follow_up_to")
        if parent is not None and parent not in seen:
            raise ValueError(f"{question['id']} refers to an unknown earlier question: {parent}")
        seen.add(question["id"])
    return questions


def run_sql(conn, sql, timeout_ms=30000):
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute(f"SET LOCAL statement_timeout = {int(timeout_ms)}")
        cur.execute(sql)
        return cur.fetchall()


def ask_agent(client, api, dataset, messages, key):
    headers = {"X-API-Key": key} if key else {}
    body = {"messages": messages}
    if dataset:
        body["dataset"] = dataset
    with client.stream("POST", f"{api}/api/chat", json=body, headers=headers) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if line.startswith("data: "):
                yield json.loads(line[6:])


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


def final_answer(events):
    """Use the same answer boundary as the UI. Text before a tool call is a separate step."""
    tokens = []
    for event in events:
        if event["type"] == "token":
            tokens.append(event["text"])
        elif event["type"] == "tool_call":
            tokens.clear()
        elif event["type"] == "error":
            return "".join(tokens).strip(), event["message"] or "Agent error"
    answer = "".join(tokens).strip()
    if not events or events[-1]["type"] != "done":
        return answer, "Stream ended without a done event"
    if not answer:
        return answer, "Empty final answer"
    return answer, None


def reference_answer(template, rows):
    if len(rows) != 1:
        raise ValueError("An answer_template requires exactly one reference row")
    return template.format(*rows[0])


def canonical_answer(text):
    """The checked prompts require a whole answer in a specified format."""
    return " ".join(text.casefold().split()).removesuffix(".")


def evaluate_question(conn, client, args, question, expected, history):
    record = {
        "id": question["id"], "difficulty": question.get("difficulty"),
        "with_evidence": bool(args.with_evidence and question.get("evidence")),
        "verdict": "no successful query", "agent_sql": None,
        "completed": False, "answer": "", "answer_verdict": None,
        "tool_calls": 0, "seconds": None, "first_event_seconds": None,
    }
    template = question.get("answer_template")
    if template is not None:
        record["answer_verdict"] = "incomplete"
    if history is None:
        record["verdict"] = "missing context"
        record["detail"] = f"Previous turn {question['follow_up_to']} did not complete"
        return record, None

    messages = (history + [{"role": "user", "content": prompt_for(question, args.with_evidence)}])[-10:]
    started = time.perf_counter()
    events = []
    request_error = None
    try:
        for event in ask_agent(client, args.api, args.dataset, messages, args.api_key):
            if not events:
                record["first_event_seconds"] = round(time.perf_counter() - started, 3)
            events.append(event)
    except (httpx.HTTPError, ValueError) as exc:
        request_error = f"{type(exc).__name__}: {exc}"
        record["verdict"] = "request failed"
    record["seconds"] = round(time.perf_counter() - started, 3)
    record["tool_calls"] = sum(e["type"] == "tool_call" for e in events)
    sql = last_successful_sql(events)
    record["agent_sql"] = sql
    if sql is not None:
        try:
            actual = run_sql(conn, sql)
            record["verdict"] = "correct" if same_result(expected, actual, comparison_mode(question)) else "wrong result"
        except psycopg.Error as exc:
            record.update(verdict="agent SQL failed on re-run", sql_error=str(exc).splitlines()[0])

    answer, stream_error = final_answer(events)
    record["answer"] = answer
    if request_error or stream_error:
        record["detail"] = request_error or stream_error
        return record, None
    record["completed"] = True
    if template is not None:
        target = reference_answer(template, expected)
        record["answer_verdict"] = "correct" if canonical_answer(answer) == canonical_answer(target) else "wrong answer"
    return record, messages + [{"role": "assistant", "content": answer[:2000]}]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api", default=os.getenv("EVAL_API_URL", "http://localhost:8000"))
    parser.add_argument("--db", help="Database URL. Compose supplies it through DATASETS.")
    parser.add_argument("--dataset", default=None, help="Dataset name the API should use")
    parser.add_argument("--questions", help="JSONL file. Defaults to the selected dataset's question set.")
    parser.add_argument("--api-key", default=None)
    parser.add_argument("--with-evidence", action="store_true", help="Append BIRD's evidence hint")
    parser.add_argument("--limit", type=int, default=None, help="Only the first N questions")
    parser.add_argument("--out", help="Write JSON lines to this file, or use - for stdout")
    parser.add_argument("--check-reference", action="store_true", help="Only run the reference SQL")
    args = parser.parse_args()

    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    if not args.db:
        urls = json.loads(os.getenv("DATASETS", "{}"))
        args.dataset = args.dataset or next(iter(urls), None)
        args.db = urls.get(args.dataset)
        if not args.db:
            parser.error("Supply --db or configure a URL for the selected --dataset in DATASETS")
    default_set = DEFAULT_QUESTIONS.with_name("bird_financial.jsonl") if args.dataset == "financial" else DEFAULT_QUESTIONS
    questions = load_questions(args.questions or default_set)[: args.limit]
    if not questions:
        parser.error("The question set is empty")
    console = sys.stderr if args.out == "-" else sys.stdout
    output = nullcontext(sys.stdout if args.out == "-" else None)
    if args.out and args.out != "-" and not args.check_reference:
        output = Path(args.out).open("w", encoding="utf-8")
    results = []
    histories = {}
    with output as writer, psycopg.connect(args.db, autocommit=True) as conn, httpx.Client(timeout=600) as client:
        for q in questions:
            expected = run_sql(conn, q["reference_sql"])
            if args.check_reference:
                print(f"ok    {q['id']:<22} {len(expected)} row(s)", file=console)
                if q.get("answer_template") is not None:
                    reference_answer(q["answer_template"], expected)
                continue
            history = histories[q["follow_up_to"]] if "follow_up_to" in q else []
            record, histories[q["id"]] = evaluate_question(conn, client, args, q, expected, history)
            results.append(record)
            if writer is not None:
                print(json.dumps(record, default=str), file=writer, flush=True)
            print(f"{q['id']:<22} SQL={record['verdict']}, completed={record['completed']}, "
                  f"answer={record['answer_verdict'] or 'ungraded'}, seconds={record['seconds']}", file=console, flush=True)

    if args.check_reference:
        return 0

    passed = sum(r["verdict"] == "correct" for r in results)
    completed = [r for r in results if r["completed"]]
    graded = [r for r in results if r["answer_verdict"] is not None]
    correct_answers = sum(r["answer_verdict"] == "correct" for r in graded)
    print(f"\nExecution accuracy: {passed}/{len(results)} = {passed / len(results):.0%}", file=console)
    print(f"Completed answers: {len(completed)}/{len(results)}", file=console)
    if graded:
        print(f"Final answer matches reference: {correct_answers}/{len(graded)} format-checked questions", file=console)
    if completed:
        durations = sorted(r["seconds"] for r in completed)
        p50, p90 = (durations[math.ceil(p * len(durations)) - 1] for p in (0.5, 0.9))
        print(f"Completed request latency: p50={p50:.2f}s, p90={p90:.2f}s", file=console)
    by_difficulty = {}
    for r in results:
        if r.get("difficulty"):
            total, ok = by_difficulty.get(r["difficulty"], (0, 0))
            by_difficulty[r["difficulty"]] = (total + 1, ok + (r["verdict"] == "correct"))
    for level, (total, ok) in sorted(by_difficulty.items()):
        print(f"  {level:<12} {ok}/{total}", file=console)
    return 0 if passed == len(completed) == len(results) and correct_answers == len(graded) else 1


if __name__ == "__main__":
    sys.exit(main())
