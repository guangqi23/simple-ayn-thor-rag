"""Stored answers for repeated questions. ingest.py empties it when data changes."""

import hashlib

from psycopg.types.json import Jsonb


def cache_key(question, version):
    """Same question, ignoring case, spacing and end punctuation, gives the same key.

    `version` holds whatever else shapes an answer, such as the model and its
    instructions, so changing those stops old answers being reused.
    """
    text = " ".join(question.lower().split()).rstrip("?!. ")
    return hashlib.sha256(f"{version}\n{text}".encode()).hexdigest()


def get_cached(conn, key):
    """Return (answer, reports), or None if this question isn't stored."""
    return conn.execute(
        "SELECT answer, reports FROM answer_cache WHERE key = %s", (key,)
    ).fetchone()


def save_answer(conn, key, answer, reports):
    conn.execute(
        "INSERT INTO answer_cache (key, answer, reports) VALUES (%s, %s, %s) "
        "ON CONFLICT (key) DO NOTHING",
        (key, answer, Jsonb(reports)),
    )
    conn.commit()
