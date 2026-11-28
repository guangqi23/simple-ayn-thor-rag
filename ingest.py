"""Embed every report and load it into Postgres. Rerun when the dataset changes."""

from pgvector.psycopg import register_vector
from psycopg.types.json import Jsonb

from db import connect, create_schema
from embed_reports import embed, report_to_text
from load_reports import load_chunks


def ingest(conn, chunks):
    """Replace the table's contents with these reports, in one transaction."""
    create_schema(conn)
    register_vector(conn)
    reports = [c["report"] for c in chunks]
    # Guards for unattended runs: a bad fetch must not wipe out good data.
    if not reports or any("settings" not in r for r in reports):
        raise ValueError("No settings in the data: run fetch-reports.mjs with --details")
    current = conn.execute("SELECT count(*) FROM reports").fetchone()[0]
    if len(reports) < current / 2:
        raise ValueError(
            f"Refusing to replace {current} reports with only {len(reports)}"
        )
    vectors = embed([report_to_text(r) for r in reports])
    with conn.transaction():
        conn.execute("DELETE FROM reports")
        # Stored answers describe the old data.
        conn.execute("DELETE FROM answer_cache")
        with conn.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO reports VALUES (%s, %s, %s, %s, %s, %s)",
                [
                    (r["id"], r["game"], r["system"], r["performance"], Jsonb(r), v)
                    for r, v in zip(reports, vectors)
                ],
            )
    conn.commit()
    return len(reports)


if __name__ == "__main__":
    with connect() as conn:
        print(f"Loaded {ingest(conn, load_chunks())} reports into the database")
