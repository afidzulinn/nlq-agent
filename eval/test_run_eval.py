import json
from types import SimpleNamespace

import pytest

import run_eval
from run_eval import last_successful_sql, prompt_for, same_result


def test_comparison_modes():
    expected = [("a", 1), ("b", 2), ("b", 2)]
    assert same_result(expected, [("b", 2), ("a", 1), ("b", 2)], "multiset")
    assert not same_result(expected, [("b", 2), ("a", 1)], "multiset")
    assert same_result(expected, [("b", 2), ("a", 1)], "set")
    assert not same_result(expected, [("b", 2), ("a", 1), ("b", 2)], "ordered")


def test_numbers_are_rounded_to_two_decimals():
    assert same_result([(39.999998,)], [(40.0,)], "set")
    assert not same_result([(39.9,)], [(40.0,)], "set")


def test_takes_the_last_successful_query():
    events = [
        {"type": "tool_call", "id": "1", "name": "run_sql", "arguments": json.dumps({"query": "bad"})},
        {"type": "tool_result", "id": "1", "name": "run_sql", "ok": False, "error": "x"},
        {"type": "tool_call", "id": "2", "name": "run_sql", "arguments": json.dumps({"query": "good"})},
        {"type": "tool_result", "id": "2", "name": "run_sql", "ok": True, "rows": []},
        {"type": "tool_call", "id": "3", "name": "run_sql", "arguments": json.dumps({"query": "worse"})},
        {"type": "tool_result", "id": "3", "name": "run_sql", "ok": False, "error": "y"},
    ]
    assert last_successful_sql(events) == "good"
    assert last_successful_sql([]) is None


def test_evidence_is_appended_only_when_asked():
    q = {"question": "How many?", "evidence": "A3 is the region"}
    assert prompt_for(q, False) == "How many?"
    assert prompt_for(q, True) == "How many?\nHint: A3 is the region"


@pytest.mark.parametrize(("ending", "completed", "verdict"), [
    ([{"type": "token", "text": "24 faktur"}, {"type": "done"}], True, "wrong answer"),
    ([{"type": "token", "text": "42 dolar"}, {"type": "done"}], True, "wrong answer"),
    ([{"type": "token", "text": "42 faktur."}, {"type": "done"}], True, "correct"),
    ([{"type": "token", "text": "42 faktur"}], False, "incomplete"),
    ([{"type": "done"}], False, "incomplete"),
    ([{"type": "error", "message": "step limit"}], False, "incomplete"),
])
def test_correct_sql_and_independent_final_answer(monkeypatch, ending, completed, verdict):
    events = [
        {"type": "token", "text": "I will check."},
        {"type": "tool_call", "id": "1", "name": "run_sql", "arguments": '{"query":"SELECT 42"}'},
        {"type": "tool_result", "id": "1", "name": "run_sql", "ok": True},
        *ending,
    ]
    sent = []
    def ask(client, api, dataset, messages, key):
        sent.extend(messages)
        return events
    monkeypatch.setattr(run_eval, "ask_agent", ask)
    monkeypatch.setattr(run_eval, "run_sql", lambda conn, sql: [(42,)])
    args = SimpleNamespace(api="local", dataset="chinook", api_key=None, with_evidence=False)
    prior = [{"role": "user", "content": "2024?"}, {"role": "assistant", "content": "83 faktur"}]
    question = {"id": "next", "question": "2025?", "answer_template": "{0} faktur"}
    record, history = run_eval.evaluate_question(None, None, args, question, [(42,)], prior)
    assert sent == prior + [{"role": "user", "content": "2025?"}]
    assert record["verdict"] == "correct"
    assert record["completed"] is completed and record["answer_verdict"] == verdict
    assert "I will check" not in record["answer"]
    if completed:
        assert history[-1] == {"role": "assistant", "content": record["answer"]}
    else:
        assert history is None
