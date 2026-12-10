"""A tiny OpenAI-compatible stub for trying the API and UI without a GPU or a real model.

It is NOT a language model. It pattern-matches a few phrases and plays a fixed tool-calling
script, which is enough to exercise streaming, tool calls and error recovery end to end.

    uvicorn tests.fake_llm_server:app --port 9999
    LLM_BASE_URL=http://localhost:9999/v1 uvicorn app.main:app
"""

import asyncio
import json
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

app = FastAPI(title="Fake LLM")

TOP_COUNTRIES_SQL = (
    "SELECT billing_country, ROUND(SUM(total), 2) AS revenue FROM invoice "
    "GROUP BY billing_country ORDER BY revenue DESC LIMIT 5"
)


LOAN_STATUS_SQL = "SELECT status, COUNT(*) AS loans FROM loan GROUP BY status ORDER BY status"


def sse(delta, finish=None):
    payload = {
        "id": "chatcmpl-fake",
        "object": "chat.completion.chunk",
        "model": "fake",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return f"data: {json.dumps(payload)}\n\n"


def tool_call(sql):
    return {
        "tool_calls": [
            {
                "index": 0,
                "id": f"call_{uuid.uuid4().hex[:8]}",
                "type": "function",
                "function": {"name": "run_sql", "arguments": json.dumps({"query": sql})},
            }
        ]
    }


def plan(messages):
    """Decide the next turn: ('tool', sql) or ('text', words)."""
    last = messages[-1]
    asked = next((m["content"].lower() for m in reversed(messages) if m["role"] == "user"), "")
    if last["role"] == "user":
        if "typo" in asked:
            return "tool", "SELECT billing_countr, SUM(total) FROM invoice GROUP BY 1"
        if "genre" in asked:
            return "tool", "SELECT COUNT(*) AS genres FROM genre"
        if "loan" in asked:
            return "tool", LOAN_STATUS_SQL
        return "tool", TOP_COUNTRIES_SQL
    result = json.loads(last["content"])
    if "error" in result:
        if "typo" in asked:
            return "tool", TOP_COUNTRIES_SQL
        return "text", f"The query failed: {result['error']}"
    rows = result["rows"]
    if "loan" in asked:
        return "text", "Loans by status: " + ", ".join(f"{r[0]} = {r[1]}" for r in rows) + "."
    if "genre" in asked:
        return "text", f"There are {rows[0][0]} genres in the catalogue."
    top = ", ".join(f"{r[0]} ({r[1]})" for r in rows)
    return "text", f"The top countries by revenue are: {top}."


@app.post("/v1/chat/completions")
async def completions(request: Request):
    body = await request.json()
    kind, value = plan(body["messages"])

    async def stream():
        if kind == "tool":
            yield sse(tool_call(value))
            yield sse({}, "tool_calls")
        else:
            for word in value.split(" "):
                yield sse({"content": word + " "})
                await asyncio.sleep(0.03)
            yield sse({}, "stop")
        yield "data: [DONE]\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")
