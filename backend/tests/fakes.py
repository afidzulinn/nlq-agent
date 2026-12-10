"""Test doubles: a scripted OpenAI-style client and an in-memory database."""

from types import SimpleNamespace as NS

from app.db import QueryResult


def text_chunk(text):
    return NS(choices=[NS(delta=NS(content=text, tool_calls=None))])


def tool_chunk(index=0, call_id=None, name=None, arguments=None):
    function = NS(name=name, arguments=arguments)
    part = NS(index=index, id=call_id, function=function)
    return NS(choices=[NS(delta=NS(content=None, tool_calls=[part]))])


async def _stream(chunks):
    for chunk in chunks:
        yield chunk


class ScriptedLLM:
    """Each call to create() plays back the next scripted turn (a list of chunks)."""

    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = []
        self.chat = NS(completions=NS(create=self._create))

    async def _create(self, **kwargs):
        self.calls.append(kwargs)
        # Copy the messages: the agent keeps appending to the same list.
        self.calls[-1]["messages"] = list(kwargs["messages"])
        if not self.turns:
            raise AssertionError("The agent called the LLM more often than scripted")
        turn = self.turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        return _stream(turn)


class FakeDB:
    def __init__(self, results=None):
        self.results = list(results or [])
        self.queries = []
        self.table_names = {"genre"}

    async def run_select(self, query):
        self.queries.append(query)
        outcome = self.results.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def describe_table(self, table):
        if table not in self.table_names:
            raise ValueError(f"Unknown table '{table}'. Known tables: genre")
        return {"table": table, "columns": [], "sample_columns": [], "sample_rows": []}


def rows(columns, data, truncated=False):
    return QueryResult(columns=columns, rows=data, truncated=truncated)
