"""Public web API. Run locally with: uvicorn app:app --reload"""

import json
import logging
import os
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from cache import cache_key, get_cached, save_answer
from db import connect, create_schema  # also loads .env
from embed_reports import get_model
from generate import (
    BACKENDS,
    CLAUDE_MODEL,
    OLLAMA_MODEL,
    SYSTEM_PROMPT,
    Incomplete,
    build_prompt,
)
from retrieve import list_games, retrieve_all

LLM_BACKEND = os.environ.get("LLM_BACKEND", "claude")
# The daily cap is what bounds your bill: it covers all visitors together.
DAILY_LIMIT = int(os.environ.get("DAILY_LIMIT", "50"))
PER_IP_PER_MINUTE = int(os.environ.get("PER_IP_PER_MINUTE", "5"))

MODEL = {"claude": CLAUDE_MODEL, "ollama": OLLAMA_MODEL}

# Uvicorn's logger, so that info messages show up in the server log.
log = logging.getLogger("uvicorn.error")
PAGE = Path(__file__).parent / "static" / "index.html"
recent_requests = defaultdict(deque)


@asynccontextmanager
async def lifespan(app):
    if LLM_BACKEND not in BACKENDS:
        raise RuntimeError(f"LLM_BACKEND must be one of {sorted(BACKENDS)}")
    with connect() as conn:
        create_schema(conn)
    get_model()  # load now so the first visitor does not wait for it

    yield


app = FastAPI(title="AYN Thor reports", lifespan=lifespan)


class Question(BaseModel):
    question: str = Field(min_length=3, max_length=500)


def check_ip_limit(request):
    """Best effort: kept in memory, and a client can fake the forwarded address."""
    forwarded = request.headers.get("x-forwarded-for", "")
    ip = forwarded.split(",")[0].strip() or request.client.host
    now = time.monotonic()
    if len(recent_requests) > 10_000:
        recent_requests.clear()
    times = recent_requests[ip]
    while times and now - times[0] > 60:
        times.popleft()
    if len(times) >= PER_IP_PER_MINUTE:
        raise HTTPException(429, "Too many questions. Try again in a minute.")
    times.append(now)


def use_daily_quota(conn):
    """Count this request in the database, so restarts don't reset the cap."""
    row = conn.execute(
        "INSERT INTO daily_usage AS u (day, requests) "
        "VALUES ((now() AT TIME ZONE 'utc')::date, 1) "
        "ON CONFLICT (day) DO UPDATE SET requests = u.requests + 1 "
        "WHERE u.requests < %s RETURNING requests",
        (DAILY_LIMIT,),
    ).fetchone()
    conn.commit()
    if row is None or DAILY_LIMIT < 1:
        raise HTTPException(429, "Today's question limit has been reached.")


@app.get("/")
def page():
    return FileResponse(PAGE)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/games")
def games(system: str | None = None, performance: str | None = None):
    with connect() as conn:
        return {"games": list_games(conn, system, performance)}


@app.post("/ask")
def ask(body: Question, request: Request):
    check_ip_limit(request)
    version = f"{MODEL[LLM_BACKEND]}\n{SYSTEM_PROMPT}"
    with connect() as conn:
        key = cache_key(conn, body.question, version)
        cached = get_cached(conn, key)
        if cached:
            # Costs nothing, so it doesn't count against the daily limit.
            log.info("answer cache hit")
            answer, reports = cached
            return stream_response(cached_events(answer, reports))
        log.info("answer cache miss")
        use_daily_quota(conn)
        results, guides = retrieve_all(conn, body.question)
    return stream_response(answer_events(key, body.question, results, guides))


def stream_response(events):
    return StreamingResponse(
        events,
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def line(**event):
    """Events are sent as one JSON object per line."""
    return json.dumps(event) + "\n"


def cached_events(answer, reports):
    yield line(type="reports", reports=reports)
    yield line(type="text", text=answer)
    yield line(type="done")


def answer_events(key, question, results, guides):
    """The reports used, then the answer in pieces. Complete answers are stored."""
    reports = [
        {"game": r["game"], "performance": r["performance"], "score": round(s, 3)}
        for s, r in results
    ]
    yield line(type="reports", reports=reports)
    pieces = []
    try:
        for piece in BACKENDS[LLM_BACKEND](build_prompt(question, results, guides)):
            pieces.append(piece)
            yield line(type="text", text=piece)
    except Exception:
        # The response has already started, so report the failure as an event.
        # Log the detail on the server; never send it to the visitor.
        log.exception("model request failed")
        yield line(type="error", message="The model could not answer. Try again later.")
        return

    answer = "".join(pieces)
    if answer.strip() and not any(isinstance(p, Incomplete) for p in pieces):
        try:
            with connect() as conn:
                save_answer(conn, key, answer, reports)
        except Exception:
            # The visitor already has the answer, so only note the failure.
            log.exception("could not cache the answer")
    yield line(type="done")
