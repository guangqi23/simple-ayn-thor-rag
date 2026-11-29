"""Embed guide sections and load them into Postgres.

Run by hand when a saved page changes: python ingest_guides.py <folder>
"""

import sys

from pgvector.psycopg import register_vector
from psycopg.types.json import Jsonb
from tokenizers import Tokenizer

from db import connect, create_schema
from embed_reports import embed, get_model
from parse_guides import parse_folder

MAX_TOKENS = 256  # The embedding model ignores anything past this.


def too_long(chunks):
    """Return the ids of chunks the embedding model would cut off."""
    # A copy, so that turning truncation off doesn't affect the model.
    tokenizer = Tokenizer.from_str(get_model().model.tokenizer.to_str())
    tokenizer.no_truncation()
    tokenizer.no_padding()
    return [c["id"] for c in chunks if len(tokenizer.encode(c["content"]).ids) > MAX_TOKENS]


def ingest_guides(conn, chunks):
    """Replace all guide chunks with these, in one transaction."""
    create_schema(conn)
    register_vector(conn)
    current = conn.execute("SELECT count(*) FROM guide_chunks").fetchone()[0]
    if not chunks or len(chunks) < current / 2:
        raise ValueError(f"Refusing to replace {current} chunks with only {len(chunks)}")
    cut_off = too_long(chunks)
    if cut_off:
        raise ValueError(f"Too long to embed in full: {', '.join(cut_off)}")
    vectors = embed([c["content"] for c in chunks])
    with conn.transaction():
        conn.execute("DELETE FROM guide_chunks")
        # Stored answers may describe the old guides.
        conn.execute("DELETE FROM answer_cache")
        with conn.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO guide_chunks "
                "(id, source, url, heading, content, links, modified, embedding) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    (
                        c["id"], c["source"], c["url"], c["heading"], c["content"],
                        Jsonb(c["links"]), c["modified"], v,
                    )
                    for c, v in zip(chunks, vectors)
                ],
            )
    conn.commit()
    return len(chunks)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python ingest_guides.py <folder of saved .html guides>")
    with connect() as conn:
        count = ingest_guides(conn, parse_folder(sys.argv[1]))
    print(f"Loaded {count} guide chunks into the database")
