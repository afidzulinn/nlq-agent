import json

import psycopg

from app.agent import NLQAgent
from app.config import Settings
from app.sql_guard import UnsafeSQLError

from .fakes import FakeDB, ScriptedLLM, rows, text_chunk, tool_chunk

HISTORY = [{"role": "user", "content": "How many genres are there?"}]


def make_agent(turns, results=None, **settings):
    llm = ScriptedLLM(turns)
    db = FakeDB(results)
    agent = NLQAgent(llm, db, Settings(**settings), "genre(genre_id integer, name text)")
    return agent, llm, db


async def collect(agent, history=HISTORY):
    return [event async for event in agent.run(history)]


def kinds(events):
    return [e["type"] for e in events]


async def test_answers_without_tools():
    agent, llm, _ = make_agent([[text_chunk("Hello "), text_chunk("there.")]])
    events = await collect(agent)
    assert kinds(events) == ["token", "token", "done"]
    assert "".join(e["text"] for e in events if e["type"] == "token") == "Hello there."
    assert llm.calls[0]["messages"][0]["role"] == "system"
    assert "genre(genre_id" in llm.calls[0]["messages"][0]["content"]


async def test_database_description_goes_into_the_system_prompt():
    llm = ScriptedLLM([[text_chunk("ok")]])
    agent = NLQAgent(llm, FakeDB(), Settings(), "t(a int)", "A Czech bank.")
    await collect(agent)
    assert "About this database: A Czech bank." in llm.calls[0]["messages"][0]["content"]


FOLLOW_UP = [
    {"role": "user", "content": "How many invoices in the first period?"},
    {"role": "assistant", "content": "83 invoices."},
    {"role": "user", "content": "And in the next period?"},
]


async def test_numeric_follow_up_uses_fresh_sql_and_hides_the_discarded_answer():
    turns = [
        [text_chunk("152 invoices.")],
        [tool_chunk(call_id="new", name="run_sql", arguments='{"query":"SELECT COUNT(*) FROM invoice"}')],
        [text_chunk("80 "), text_chunk("invoices.")],
    ]
    agent, _, db = make_agent(turns, [rows(["count"], [[80]])])
    events = await collect(agent, FOLLOW_UP)
    assert db.queries == ["SELECT COUNT(*) FROM invoice"]
    assert kinds(events) == ["tool_call", "tool_result", "token", "token", "done"]
    assert "".join(e["text"] for e in events if e["type"] == "token") == "80 invoices."


async def test_repeated_unverified_followup_ends_with_an_error():
    agent, _, _ = make_agent([[text_chunk("152")], [text_chunk("152")]])
    assert kinds(await collect(agent, FOLLOW_UP)) == ["error"]


async def test_followup_can_ask_about_a_year_without_running_sql():
    agent, _, _ = make_agent([[text_chunk("Do you mean 2025?")]])
    assert kinds(await collect(agent, FOLLOW_UP)) == ["token", "done"]


async def test_run_sql_then_final_answer():
    sql = "SELECT COUNT(*) FROM genre"
    turns = [
        [tool_chunk(call_id="c1", name="run_sql", arguments=json.dumps({"query": sql}))],
        [text_chunk("There are 25 genres.")],
    ]
    agent, llm, db = make_agent(turns, [rows(["count"], [[25]])])
    events = await collect(agent)

    assert kinds(events) == ["tool_call", "tool_result", "token", "done"]
    assert db.queries == [sql]
    result = events[1]
    assert result["ok"] is True and result["rows"] == [[25]]

    second_call_messages = llm.calls[1]["messages"]
    assert second_call_messages[-2]["tool_calls"][0]["id"] == "c1"
    tool_message = second_call_messages[-1]
    assert tool_message["role"] == "tool" and tool_message["tool_call_id"] == "c1"
    assert json.loads(tool_message["content"])["rows"] == [[25]]


async def test_model_can_correct_a_failed_query():
    bad, good = "SELECT cnt FROM genre", "SELECT COUNT(*) FROM genre"
    turns = [
        [tool_chunk(call_id="c1", name="run_sql", arguments=json.dumps({"query": bad}))],
        [tool_chunk(call_id="c2", name="run_sql", arguments=json.dumps({"query": good}))],
        [text_chunk("25")],
    ]
    agent, llm, _ = make_agent(
        turns, [psycopg.errors.UndefinedColumn('column "cnt" does not exist'), rows(["count"], [[25]])]
    )
    events = await collect(agent)
    results = [e for e in events if e["type"] == "tool_result"]
    assert [r["ok"] for r in results] == [False, True]
    assert "cnt" in results[0]["error"]
    # The model saw the error text before its second attempt.
    tool_msg = llm.calls[1]["messages"][-1]
    assert "does not exist" in json.loads(tool_msg["content"])["error"]
    assert kinds(events)[-1] == "done"


async def test_guard_errors_are_returned_to_the_model():
    turns = [
        [tool_chunk(call_id="c1", name="run_sql", arguments=json.dumps({"query": "DROP TABLE genre"}))],
        [text_chunk("I can only read data.")],
    ]
    agent, _, _ = make_agent(turns, [UnsafeSQLError("Only SELECT queries are allowed.")])
    events = await collect(agent)
    result = next(e for e in events if e["type"] == "tool_result")
    assert result["ok"] is False and "SELECT" in result["error"]


async def test_invalid_tool_arguments_do_not_crash_the_loop():
    turns = [
        [tool_chunk(call_id="c1", name="run_sql", arguments="{not json")],
        [text_chunk("Sorry.")],
    ]
    agent, _, db = make_agent(turns)
    events = await collect(agent)
    result = next(e for e in events if e["type"] == "tool_result")
    assert result["ok"] is False and "Invalid tool arguments" in result["error"]
    assert db.queries == []


async def test_unknown_tool_is_reported():
    turns = [[tool_chunk(call_id="c1", name="drop_everything", arguments="{}")], [text_chunk("ok")]]
    agent, _, _ = make_agent(turns)
    events = await collect(agent)
    result = next(e for e in events if e["type"] == "tool_result")
    assert result["ok"] is False and "Unknown tool" in result["error"]


async def test_describe_table_tool():
    turns = [
        [tool_chunk(call_id="c1", name="describe_table", arguments='{"table": "genre"}')],
        [text_chunk("done")],
    ]
    agent, _, _ = make_agent(turns)
    events = await collect(agent)
    result = next(e for e in events if e["type"] == "tool_result")
    assert result["ok"] is True and result["table"] == "genre"


async def test_tool_call_arguments_streamed_in_pieces_are_reassembled():
    turns = [
        [
            tool_chunk(call_id="c1", name="run_sql", arguments=""),
            tool_chunk(arguments='{"query": "SELECT 1'),
            tool_chunk(arguments='"}'),
        ],
        [text_chunk("1")],
    ]
    agent, _, db = make_agent(turns, [rows(["?column?"], [[1]])])
    await collect(agent)
    assert db.queries == ["SELECT 1"]


async def test_stops_after_max_steps():
    call = [tool_chunk(call_id="c", name="run_sql", arguments='{"query": "SELECT 1"}')]
    agent, llm, _ = make_agent([call, call, call], [rows(["x"], [[1]])] * 3, max_steps=3)
    events = await collect(agent)
    assert len(llm.calls) == 3
    assert events[-1]["type"] == "error" and "3 steps" in events[-1]["message"]


async def test_model_only_sees_a_limited_number_of_rows():
    data = [[i] for i in range(100)]
    turns = [
        [tool_chunk(call_id="c1", name="run_sql", arguments='{"query": "SELECT i FROM t"}')],
        [text_chunk("ok")],
    ]
    agent, llm, _ = make_agent(turns, [rows(["i"], data, truncated=True)], model_rows=10)
    events = await collect(agent)
    ui_result = next(e for e in events if e["type"] == "tool_result")
    assert len(ui_result["rows"]) == 100  # the UI gets everything the database returned
    payload = json.loads(llm.calls[1]["messages"][-1]["content"])
    assert len(payload["rows"]) == 10 and payload["more_rows_exist"] is True


async def test_llm_failure_becomes_an_error_event():
    agent, _, _ = make_agent([ConnectionError("ollama is down")])
    events = await collect(agent)
    assert events[-1]["type"] == "error" and "ollama is down" in events[-1]["message"]
