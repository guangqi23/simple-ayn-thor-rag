"""Fill the fetch script's settings cache from the database.

A scheduled job starts with an empty disk. Without this it would fetch the
settings of every report again, which takes over an hour.
"""

import json

from db import connect
from load_reports import DATA_FILE

CACHE_FILE = DATA_FILE.parent / "ayn-thor-settings.jsonl"


def seed_cache(conn, path=CACHE_FILE):
    """Write one {"id", "settings"} line for each stored report that has settings."""
    rows = conn.execute(
        "SELECT id, report->'settings' FROM reports "
        "WHERE jsonb_typeof(report->'settings') = 'array'"
    ).fetchall()
    path.parent.mkdir(exist_ok=True)
    # Append, so a cache already on disk is kept.
    with path.open("a", encoding="utf-8") as f:
        f.write("\n")
        for report_id, settings in rows:
            f.write(json.dumps({"id": report_id, "settings": settings}) + "\n")
    return len(rows)


if __name__ == "__main__":
    with connect() as conn:
        print(f"Took settings for {seed_cache(conn)} reports from the database")
