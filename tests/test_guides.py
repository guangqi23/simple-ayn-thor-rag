"""Uses a made-up page, so no real guide text is kept in the repository."""

import pgserver
import pytest

from db import connect, create_schema
from generate import build_prompt
from ingest_guides import ingest_guides
from parse_guides import MAX_CHARS, MIN_CHARS, parse_guide
from retrieve import retrieve_all

FILLER = "This sentence pads the section out. " * 12

PAGE = f"""
<html><head><link rel="canonical" href="https://example.com/guide/">
<meta property="article:modified_time" content="2026-01-02T03:04:05"></head>
<body><nav>Site menu</nav><article><h1>Test Guide</h1><div class="jrh-post__body">
<details class="jrh-toc"><ul><li>Contents entry</li></ul></details>
<h2 id="emulators">Emulators</h2>
<h4 class="jrh-accordion-item__heading" id="ps2">Alpha - Sony PlayStation 2</h4>
<p>Use Alpha. <a href="https://example.com/alpha">Alpha guide</a></p><p>{FILLER}</p>
<h4 class="jrh-accordion-item__heading" id="switch">Beta - Nintendo Switch</h4>
<p>Use Beta.</p><p>{FILLER}</p>
<h2 id="videos">Videos only</h2><figure><iframe></iframe></figure>
<h2 id="bios">BIOS</h2><p>{FILLER}</p><p>{FILLER}</p>
<p>These systems need one:</p><h4 id="list">Systems</h4><ul><li>Saturn</li></ul>
<h2 id="wrap">Wrapping Up</h2><p>Goodbye.</p>
</div></article><p>A reader's comment</p></body></html>
"""


def chunks():
    return parse_guide(PAGE, "test")


def test_only_article_sections_are_kept():
    text = "\n".join(c["content"] for c in chunks())
    for unwanted in ["Site menu", "Contents entry", "Videos only", "Goodbye", "comment"]:
        assert unwanted not in text


def test_each_emulator_is_its_own_labelled_chunk():
    ps2 = next(c for c in chunks() if c["id"] == "test#ps2")
    assert ps2["content"].startswith(
        "Guide: Test Guide > Emulators > Alpha - Sony PlayStation 2\nAlso called: PS2\n"
    )
    assert "Beta" not in ps2["content"]
    assert ps2["links"] == ["https://example.com/alpha"]
    assert ps2["url"] == "https://example.com/guide/#ps2"
    assert ps2["modified"] == "2026-01-02"


def test_a_list_stays_with_its_lead_in():
    chunk = next(c for c in chunks() if "- Saturn" in c["content"])
    assert "These systems need one:\nSystems\n- Saturn" in chunk["content"]


def test_long_sections_are_split():
    bios = [c for c in chunks() if c["heading"] == "BIOS"]
    assert len(bios) > 1
    assert len({c["id"] for c in chunks()}) == len(chunks())
    assert all(len(c["content"]) < MAX_CHARS + MIN_CHARS + 100 for c in chunks())


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    server = pgserver.get_server(tmp_path_factory.mktemp("pg"))
    patch = pytest.MonkeyPatch()
    patch.setenv("DATABASE_URL", server.get_uri())
    yield
    patch.undo()
    server.cleanup()


def count(conn):
    return conn.execute("SELECT count(*) FROM guide_chunks").fetchone()[0]


def test_loading_twice_does_not_duplicate(database):
    with connect() as conn:
        ingest_guides(conn, chunks())
        ingest_guides(conn, chunks())
        assert count(conn) == len(chunks())


@pytest.mark.parametrize(
    "bad", [[], chunks()[:1], [{**c, "content": "word " * 400} for c in chunks()]]
)
def test_bad_loads_keep_the_old_chunks(database, bad):
    with connect() as conn:
        ingest_guides(conn, chunks())
        with pytest.raises(ValueError):
            ingest_guides(conn, bad)
        assert count(conn) == len(chunks())


def test_question_gets_guide_sections_in_the_prompt(database):
    with connect() as conn:
        create_schema(conn)
        ingest_guides(conn, chunks())
        reports, guides = retrieve_all(conn, "which emulator for PS2?")
    assert reports == [] and len(guides) == 3
    prompt = build_prompt("which emulator for PS2?", reports, guides)
    assert '<guide url="https://example.com/guide/#' in prompt
    assert "Use Alpha." in prompt
    assert prompt.endswith("Question: which emulator for PS2?")
