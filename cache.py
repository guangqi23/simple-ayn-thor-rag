"""Stored answers for repeated questions. ingest.py empties it when data changes.

Questions about the same game, device and type share an answer. Any question
where those aren't certain is matched on its exact text instead.
"""

import hashlib

from psycopg.types.json import Jsonb

from retrieve import words

DEVICES = {"max", "pro", "base", "lite"}
# Words that set a question's type. Anything without them is "general", which
# covers how a game runs and what settings to use.
TYPE_WORDS = {
    "problems": {"crash", "crashes", "crashing", "issue", "issues", "problem", "problems"},
    "emulator": {"emulator"},
}
# A question is only matched by game if, apart from the title and device, it uses
# these words and the ones above. Anything else could be part of an unknown title
# ("Doom Eternal") or change what is asked.
GENERAL_WORDS = set(
    """a an and any are ayn best can could do does for fps get good handheld how i
    in is it its me my of on perform performance performs play playable playing
    recommended run running runs setting settings should the thor to use well
    what which with work working works you""".split()
)


def identify(conn, question):
    """Return (game, device, type) for a question, or None if that isn't certain."""
    asked = words(question)
    best = None  # (number of words, position, title words)
    for (game,) in conn.execute("SELECT DISTINCT game FROM reports"):
        title = words(game)
        size = len(title)
        if not title or (best and size <= best[0]):
            continue
        for start in range(len(asked) - size + 1):
            if asked[start : start + size] == title:
                best = (size, start, title)
                break
    if not best:
        return None

    size, start, title = best
    rest = set(asked[:start] + asked[start + size :])
    devices = DEVICES & rest
    known = GENERAL_WORDS.union(DEVICES, *TYPE_WORDS.values())
    if len(devices) > 1 or not rest <= known:
        return None
    kinds = [kind for kind, markers in TYPE_WORDS.items() if rest & markers]
    return " ".join(title), "".join(devices), "+".join(kinds) or "general"


def cache_key(conn, question, version):
    """Questions that should share an answer get the same key.

    `version` holds whatever else shapes an answer, such as the model and its
    instructions, so changing those stops old answers being reused.
    """
    match = identify(conn, question)
    if match:
        subject = "match\n" + "\n".join(match)
    else:
        # Ignore only case, spacing and end punctuation.
        subject = "text\n" + " ".join(question.lower().split()).rstrip("?!. ")
    return hashlib.sha256(f"{version}\n{subject}".encode()).hexdigest()


def get_cached(conn, key):
    """Return (answer, reports) stored under this key, or None."""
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
