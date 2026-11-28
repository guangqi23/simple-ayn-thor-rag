import sys

from pgvector.psycopg import register_vector

from db import connect
from embed_reports import embed, report_to_text


def retrieve(conn, question, top_k=3):
    """Return the top_k (cosine similarity, report) pairs closest to the question."""
    register_vector(conn)
    query = embed([question])[0]
    # <=> is pgvector's cosine distance, so similarity is 1 minus it.
    rows = conn.execute(
        "SELECT 1 - (embedding <=> %s), report FROM reports "
        "ORDER BY embedding <=> %s LIMIT %s",
        (query, query, top_k),
    ).fetchall()
    return [(float(score), report) for score, report in rows]


def list_games(conn, system=None, performance=None):
    """Return the distinct game names, optionally filtered by exact value."""
    rows = conn.execute(
        "SELECT DISTINCT game FROM reports "
        "WHERE (%(system)s::text IS NULL OR system = %(system)s) "
        "AND (%(performance)s::text IS NULL OR performance = %(performance)s)",
        {"system": system, "performance": performance},
    ).fetchall()
    return sorted(row[0] for row in rows)


if __name__ == "__main__":
    question = " ".join(sys.argv[1:]) or input("Question: ")
    sys.stdout.reconfigure(errors="replace")
    with connect() as conn:
        for score, report in retrieve(conn, question):
            print(f"\n--- score {score:.3f} ---")
            print(report_to_text(report)[:500])
