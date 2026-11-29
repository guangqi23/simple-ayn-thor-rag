import re
import sys
import unicodedata
from difflib import SequenceMatcher

from pgvector.psycopg import register_vector

from db import connect
from embed_reports import embed, report_to_text


def retrieve(conn, question, top_k=3, vector=None):
    """Return the top_k (cosine similarity, report) pairs closest to the question."""
    register_vector(conn)
    query = embed([question])[0] if vector is None else vector
    # <=> is pgvector's cosine distance, so similarity is 1 minus it.
    rows = conn.execute(
        "SELECT 1 - (embedding <=> %s), report FROM reports "
        "ORDER BY embedding <=> %s LIMIT %s",
        (query, query, top_k),
    ).fetchall()
    return [(float(score), report) for score, report in rows]


def retrieve_guides(conn, question, top_k=3, vector=None):
    """Return the top_k (url, content) guide sections closest to the question."""
    register_vector(conn)
    query = embed([question])[0] if vector is None else vector
    return conn.execute(
        "SELECT url, content FROM guide_chunks ORDER BY embedding <=> %s LIMIT %s",
        (query, top_k),
    ).fetchall()


def retrieve_all(conn, question):
    """Return (reports, guide sections), embedding the question only once."""
    vector = embed([question])[0]
    return (
        retrieve(conn, question, vector=vector),
        retrieve_guides(conn, question, vector=vector),
    )


def list_games(conn, system=None, performance=None):
    """Return the distinct game names, optionally filtered by exact value."""
    rows = conn.execute(
        "SELECT DISTINCT game FROM reports "
        "WHERE (%(system)s::text IS NULL OR system = %(system)s) "
        "AND (%(performance)s::text IS NULL OR performance = %(performance)s)",
        {"system": system, "performance": performance},
    ).fetchall()
    return sorted(row[0] for row in rows)


ROMAN = "ii iii iv v vi vii viii ix x xi xii xiii xiv xv xvi".split()
NUMERALS = {numeral: str(number) for number, numeral in enumerate(ROMAN, 2)}


def words(text):
    """Lower-case words without accents or punctuation, so 'Pokémon' = 'pokemon'.

    Roman numerals become digits, so 'Final Fantasy VII' = 'final fantasy 7'.
    """
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    found = re.findall(r"[a-z0-9]+", plain.lower().replace("'", ""))
    return [NUMERALS.get(word, word) for word in found]


def similar(typed, word):
    """Allow prefixes and typos, but numbers must match exactly."""
    if typed.isdigit():
        return typed == word
    return word.startswith(typed) or SequenceMatcher(None, typed, word).ratio() >= 0.8


def closest_games(conn, name, limit=10):
    """Return up to `limit` game names closest in spelling to what was typed."""
    wanted = words(name)
    if not wanted:
        return []
    phrase = " ".join(wanted)
    scored = []
    for (game,) in conn.execute("SELECT DISTINCT game FROM reports"):
        have = words(game)
        title = " ".join(have)
        # Share of typed words found in the title.
        found = sum(any(similar(w, h) for h in have) for w in wanted) / len(wanted)
        if found >= 0.5:
            exact = title == phrase
            contains = f" {phrase} " in f" {title} "
            similarity = SequenceMatcher(None, phrase, title).ratio()
            scored.append((exact, contains, found, similarity, game))
    return [row[-1] for row in sorted(scored, reverse=True)[:limit]]


def overview(conn, system=None, performance=None, name_contains=None, limit=50):
    """Totals and a limited list of games, for questions about what is in the data."""
    params = {
        "system": system,
        "performance": performance,
        "name": name_contains,
        "limit": limit,
    }
    # Matching ignores case, since these values come from a model.
    where = (
        "FROM reports "
        "WHERE (%(system)s::text IS NULL OR lower(system) = lower(%(system)s)) "
        "AND (%(performance)s::text IS NULL "
        "OR lower(performance) = lower(%(performance)s)) "
        "AND (%(name)s::text IS NULL "
        "OR strpos(lower(game), lower(%(name)s)) > 0) "
    )
    reports, games = conn.execute(
        "SELECT count(*), count(DISTINCT game) " + where, params
    ).fetchone()

    def breakdown(column):
        return dict(
            conn.execute(
                f"SELECT {column}, count(*) {where} GROUP BY 1 ORDER BY 2 DESC", params
            ).fetchall()
        )

    # The most reported games first: all names would be too long for an answer.
    names = conn.execute(
        f"SELECT game {where} GROUP BY game ORDER BY count(*) DESC, game "
        "LIMIT %(limit)s",
        params,
    ).fetchall()
    return {
        "total_reports": reports,
        "total_games": games,
        "reports_by_system": breakdown("system"),
        "reports_by_performance": breakdown("performance"),
        "most_reported_games": [row[0] for row in names],
    }


if __name__ == "__main__":
    question = " ".join(sys.argv[1:]) or input("Question: ")
    sys.stdout.reconfigure(errors="replace")
    with connect() as conn:
        for score, report in retrieve(conn, question):
            print(f"\n--- score {score:.3f} ---")
            print(report_to_text(report)[:500])
