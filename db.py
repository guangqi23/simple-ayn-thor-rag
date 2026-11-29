"""Postgres + pgvector storage. Set DATABASE_URL in the environment or in .env."""

import os

import psycopg
from dotenv import load_dotenv
from pgvector.psycopg import register_vector

load_dotenv()

SCHEMA = [
    "CREATE EXTENSION IF NOT EXISTS vector",
    """CREATE TABLE IF NOT EXISTS reports (
        id text PRIMARY KEY,
        game text NOT NULL,
        system text,
        performance text,
        report jsonb NOT NULL,
        embedding vector(384) NOT NULL
    )""",
    # Sections of setup guides, kept apart so the daily report refresh leaves them.
    """CREATE TABLE IF NOT EXISTS guide_chunks (
        id text PRIMARY KEY,
        source text NOT NULL,
        url text,
        heading text NOT NULL,
        content text NOT NULL,
        links jsonb NOT NULL,
        modified date,
        embedding vector(384) NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS daily_usage (
        day date PRIMARY KEY,
        requests integer NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS answer_cache (
        key text PRIMARY KEY,
        answer text NOT NULL,
        reports jsonb NOT NULL
    )""",
]


def connect():
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set (see .env.example)")
    return psycopg.connect(url, connect_timeout=10)


def create_schema(conn):
    for statement in SCHEMA:
        conn.execute(statement)
    conn.commit()
