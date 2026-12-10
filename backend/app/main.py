import hmac
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from openai import AsyncOpenAI
from pydantic import BaseModel, Field

from .agent import NLQAgent
from .config import Settings, get_settings
from .db import Database

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("nlq")

MAX_HISTORY_MESSAGES = 10


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=2000)


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=50)
    dataset: str | None = Field(default=None, max_length=64)


@dataclass
class Dataset:
    name: str
    db: Database
    agent: NLQAgent
    description: str
    schema_text: str


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    llm = AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        timeout=settings.llm_timeout_s,
    )
    datasets: dict[str, Dataset] = {}
    for name, url in settings.dataset_urls().items():
        try:
            db = await Database.connect(
                url,
                schema=settings.schema_name,
                include_glossary=settings.include_glossary,
                max_rows=settings.max_rows,
                timeout_ms=settings.statement_timeout_ms,
            )
        except Exception:  # noqa: BLE001 - one missing database should not stop the others
            log.exception("dataset %s: cannot connect, skipping it", name)
            continue
        schema_text = await db.load_schema_text()
        if not db.table_names:
            log.warning("dataset %s: no readable tables, skipping it", name)
            await db.close()
            continue
        description = await db.load_description()
        agent = NLQAgent(llm, db, settings, schema_text, description)
        datasets[name] = Dataset(name, db, agent, description, schema_text)
        log.info("dataset %s ready: %d tables", name, len(db.table_names))

    if not datasets:
        raise RuntimeError("No dataset could be loaded. Check DATABASE_URL or DATASETS.")
    app.state.datasets = datasets
    app.state.default_dataset = next(iter(datasets))
    log.info("model=%s, default dataset=%s", settings.llm_model, app.state.default_dataset)
    try:
        yield
    finally:
        for dataset in datasets.values():
            await dataset.db.close()


app = FastAPI(title="NLQ Agent", version="0.2.0", lifespan=lifespan)

_settings_for_cors = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in _settings_for_cors.cors_origins.split(",") if o.strip()],
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-API-Key"],
)


def require_api_key(
    settings: Annotated[Settings, Depends(get_settings)],
    x_api_key: Annotated[str | None, Header()] = None,
) -> None:
    """If API_KEY is configured, every /api request must send it in X-API-Key."""
    if settings.api_key is None:
        return
    if x_api_key is None or not hmac.compare_digest(x_api_key, settings.api_key):
        raise HTTPException(status_code=401, detail="Missing or invalid API key")


def get_dataset(name: str | None) -> Dataset:
    datasets: dict[str, Dataset] = app.state.datasets
    key = name or app.state.default_dataset
    if key not in datasets:
        raise HTTPException(status_code=404, detail=f"Unknown dataset '{key}'. Known: {', '.join(datasets)}")
    return datasets[key]


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/datasets", dependencies=[Depends(require_api_key)])
async def list_datasets() -> list[dict[str, object]]:
    return [
        {
            "name": d.name,
            "description": d.description,
            "tables": sorted(d.db.table_names),
            "default": d.name == app.state.default_dataset,
        }
        for d in app.state.datasets.values()
    ]


@app.get("/api/schema", dependencies=[Depends(require_api_key)])
async def schema(dataset: str | None = None) -> dict[str, str]:
    d = get_dataset(dataset)
    return {"dataset": d.name, "schema": d.schema_text}


@app.post("/api/chat", dependencies=[Depends(require_api_key)])
async def chat(request: ChatRequest) -> StreamingResponse:
    dataset = get_dataset(request.dataset)
    history = [m.model_dump() for m in request.messages][-MAX_HISTORY_MESSAGES:]
    if history[-1]["role"] != "user":
        raise HTTPException(status_code=422, detail="The last message must come from the user")

    async def events() -> AsyncIterator[str]:
        async for event in dataset.agent.run(history):
            yield f"data: {json.dumps(event, default=str)}\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
