"""Natural-language-query agent: a bounded tool-calling loop over a read-only database.

The model can call two tools:
  * describe_table(table)  - columns plus a few sample rows
  * run_sql(query)         - one read-only SELECT

Errors from the database or the SQL guard go back to the model as tool results, so it can
correct its own query. The loop is capped at `max_steps` model calls.

`run()` is an async generator of plain dict events, which the API layer sends as SSE:
  token        {"text"}                      streamed model text
  tool_call    {"id", "name", "arguments"}   the model asked for a tool
  tool_result  {"id", "name", "ok", ...}     what the tool returned (rows, or an error)
  error        {"message"}                   the run failed
  done         {"steps"}                     the run finished
"""

import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any, Protocol

import psycopg

from .config import Settings
from .db import Database
from .sql_guard import UnsafeSQLError

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are a careful data analyst. You answer questions about a PostgreSQL \
database by writing SQL and reading the results.

About this database: {description}

Database schema (lines starting with -- are descriptions of the table or column above them):
{schema}

Rules:
- Use only the tables and columns listed above. Never guess column names.
- Coded values (for example status codes or words in another language) are explained in the \
column descriptions. Use the codes exactly as written there.
- Run exactly one read-only SELECT per run_sql call. Use describe_table first if you are \
unsure about the values in a column (for example country names or date formats).
- Quote identifiers that are reserved words in double quotes, for example "order".
- If run_sql returns an error, read it, fix the query and try again.
- Base every number in your answer on tool results. If a result is empty, say so. \
Do not make up data.
- Answer briefly, in the same language as the question. Mention the key numbers. \
Do not repeat the SQL; the interface already shows it.
"""

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "describe_table",
            "description": "Get the columns of one table and three sample rows.",
            "parameters": {
                "type": "object",
                "properties": {"table": {"type": "string", "description": "Table name"}},
                "required": ["table"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_sql",
            "description": "Run one read-only PostgreSQL SELECT query and return the rows.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "A single SELECT"}},
                "required": ["query"],
            },
        },
    },
]


class ChatClient(Protocol):
    """The slice of the OpenAI client that the agent uses."""

    chat: Any


class NLQAgent:
    def __init__(
        self,
        llm: ChatClient,
        db: Database,
        settings: Settings,
        schema_text: str,
        description: str = "",
    ) -> None:
        self.llm = llm
        self.db = db
        self.settings = settings
        self.system_prompt = SYSTEM_PROMPT.format(
            schema=schema_text, description=description or "No description available."
        )

    async def run(self, history: list[dict[str, str]]) -> AsyncIterator[dict[str, Any]]:
        awaiting_followup_query = any(message["role"] == "assistant" for message in history)
        system_prompt = self.system_prompt
        if awaiting_followup_query:
            system_prompt += (
                "\nUse earlier turns to resolve the metric, filters and answer format. "
                "For a follow-up asking for data, call run_sql again with the current filters "
                "and wait for its result. Ask a clarifying question if the request is ambiguous."
            )
        conversation: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            *history,
        ]
        steps = 0
        retried_ungrounded_answer = False
        try:
            while steps < self.settings.max_steps:
                steps += 1
                content, calls = "", {}
                stream = await self.llm.chat.completions.create(
                    model=self.settings.llm_model,
                    messages=conversation,
                    tools=TOOLS,
                    stream=True,
                    temperature=0,
                )
                async for chunk in stream:
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta
                    if delta.content:
                        content += delta.content
                        if not awaiting_followup_query:
                            yield {"type": "token", "text": delta.content}
                    for part in delta.tool_calls or []:
                        slot = calls.setdefault(part.index, {"id": "", "name": "", "args": ""})
                        if part.id:
                            slot["id"] = part.id
                        if part.function and part.function.name:
                            slot["name"] = part.function.name
                        if part.function and part.function.arguments:
                            slot["args"] += part.function.arguments

                # Hold a follow-up draft until we can distinguish a tool call, a clarification,
                # and a numerical claim. Never display a discarded draft as the final answer.
                if awaiting_followup_query and content:
                    if not calls and any(c.isdecimal() for c in content) and not content.rstrip().endswith("?"):
                        if retried_ungrounded_answer:
                            yield {"type": "error", "message": "The model could not verify its answer with a query."}
                            return
                        conversation[0]["content"] += "\nYour next step must call run_sql to verify the numerical result."
                        retried_ungrounded_answer = True
                        continue
                    yield {"type": "token", "text": content}
                if not calls:
                    yield {"type": "done", "steps": steps}
                    return

                tool_calls = [
                    {
                        "id": slot["id"] or f"call_{uuid.uuid4().hex[:8]}",
                        "type": "function",
                        "function": {"name": slot["name"], "arguments": slot["args"] or "{}"},
                    }
                    for _, slot in sorted(calls.items())
                ]
                conversation.append(
                    {"role": "assistant", "content": content or None, "tool_calls": tool_calls}
                )

                for call in tool_calls:
                    name = call["function"]["name"]
                    raw_args = call["function"]["arguments"]
                    yield {
                        "type": "tool_call",
                        "id": call["id"],
                        "name": name,
                        "arguments": raw_args,
                    }
                    ui_event, model_payload = await self._run_tool(call["id"], name, raw_args)
                    yield ui_event
                    if name == "run_sql" and ui_event["ok"]:
                        awaiting_followup_query = False
                    conversation.append(
                        {
                            "role": "tool",
                            "tool_call_id": call["id"],
                            "content": json.dumps(model_payload, default=str),
                        }
                    )

            yield {
                "type": "error",
                "message": f"Stopped after {self.settings.max_steps} steps without a final answer.",
            }
        except Exception as exc:  # noqa: BLE001 - surface any LLM or transport failure to the client
            log.exception("agent run failed")
            yield {"type": "error", "message": f"{type(exc).__name__}: {exc}"}

    async def _run_tool(
        self, call_id: str, name: str, raw_args: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Run one tool. Returns (event for the UI, payload for the model)."""

        def failure(message: str) -> tuple[dict[str, Any], dict[str, Any]]:
            event = {"type": "tool_result", "id": call_id, "name": name, "ok": False, "error": message}
            return event, {"error": message}

        try:
            args = json.loads(raw_args)
            if not isinstance(args, dict):
                raise ValueError("arguments must be a JSON object")
        except ValueError as exc:
            return failure(f"Invalid tool arguments: {exc}")

        try:
            if name == "run_sql":
                query = args.get("query")
                if not isinstance(query, str):
                    return failure("run_sql needs a string argument named 'query'.")
                result = await self.db.run_select(query)
                event = {
                    "type": "tool_result",
                    "id": call_id,
                    "name": name,
                    "ok": True,
                    "columns": result.columns,
                    "rows": result.rows,
                    "truncated": result.truncated,
                }
                shown = result.rows[: self.settings.model_rows]
                payload = {
                    "columns": result.columns,
                    "rows": shown,
                    "rows_returned": len(result.rows),
                    "rows_shown_to_you": len(shown),
                    "more_rows_exist": result.truncated,
                }
                return event, payload

            if name == "describe_table":
                table = args.get("table")
                if not isinstance(table, str):
                    return failure("describe_table needs a string argument named 'table'.")
                info = await self.db.describe_table(table)
                event = {"type": "tool_result", "id": call_id, "name": name, "ok": True, **info}
                return event, info

            return failure(f"Unknown tool '{name}'. Use run_sql or describe_table.")
        except UnsafeSQLError as exc:
            return failure(str(exc))
        except ValueError as exc:
            return failure(str(exc))
        except psycopg.Error as exc:
            first_line = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
            return failure(f"Database error: {first_line}")
