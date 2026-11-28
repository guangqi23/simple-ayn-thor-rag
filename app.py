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

from db import connect, create_schema  # also loads .env
from embed_reports import get_model
from generate import BACKENDS, build_prompt
from retrieve import list_games, retrieve

LLM_BACKEND = os.environ.get("LLM_BACKEND", "claude")
# The daily cap is what bounds your bill: it covers all visitors together.
DAILY_LIMIT = int(os.environ.get("DAILY_LIMIT", "50"))
PER_IP_PER_MINUTE = int(os.environ.get("PER_IP_PER_MINUTE", "5"))

log = logging.getLogger("thor-rag")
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
    with connect() as conn:
        use_daily_quota(conn)
        results = retrieve(conn, body.question)
    return StreamingResponse(
        answer_events(body.question, results),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def answer_events(question, results):
    """One JSON object per line: the reports used, then the answer in pieces."""

    def line(**event):
        return json.dumps(event) + "\n"

    yield line(
        type="reports",
        reports=[
            {"game": r["game"], "performance": r["performance"], "score": round(s, 3)}
            for s, r in results
        ],
    )
    try:
        for piece in BACKENDS[LLM_BACKEND](build_prompt(question, results)):
            yield line(type="text", text=piece)
    except Exception:
        # The response has already started, so report the failure as an event.
        # Log the detail on the server; never send it to the visitor.
        log.exception("model request failed")
        yield line(type="error", message="The model could not answer. Try again later.")
        return
    yield line(type="done")
