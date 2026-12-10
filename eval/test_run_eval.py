import json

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
