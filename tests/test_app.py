"""Runs against a real local Postgres (pgserver). The model call is faked."""

import json
from types import SimpleNamespace

import anthropic
import pgserver
import pytest
from fastapi.testclient import TestClient

import app as web
from cache import cache_key
from db import connect
from generate import Incomplete, stream_claude
from ingest import ingest
from load_reports import load_chunks
from retrieve import closest_games, list_games, overview, retrieve
from seed_cache import seed_cache


def report(id, game, system, performance, notes):
    return {
        "id": id, "game": game, "system": system, "device": "AYN Thor Max",
        "emulator": "Eden", "performance": performance, "notes": notes,
        "settings": [
            {"name": "emulator_version", "label": "Emulator Version", "displayValue": "0.2.1"}
        ],
    }


REPORTS = [
    report("1", "LEGO Jurassic World", "Nintendo Switch", "Perfect", "50-60fps"),
    report("2", "Planet Coaster 2", "Microsoft Windows", "Ingame", "textures missing"),
    report("3", "Doom", "Microsoft Windows", "Great", "25-45 fps"),
]


@pytest.fixture(scope="module", autouse=True)
def database(tmp_path_factory):
    server = pgserver.get_server(tmp_path_factory.mktemp("pg"))
    patch = pytest.MonkeyPatch()
    patch.setenv("DATABASE_URL", server.get_uri())
    with connect() as conn:
        ingest(conn, [{"report": r} for r in REPORTS])
    yield
    patch.undo()
    server.cleanup()


@pytest.fixture
def client(monkeypatch):
    with connect() as conn:
        conn.execute("DELETE FROM daily_usage")
        conn.execute("DELETE FROM answer_cache")
    web.recent_requests.clear()
    monkeypatch.setitem(web.BACKENDS, "claude", lambda prompt: iter(["fake ", "answer"]))
    monkeypatch.setattr(web, "LLM_BACKEND", "claude")
    with TestClient(web.app) as test_client:
        yield test_client


def ask(client, question="how does LEGO Jurassic World run?"):
    return client.post("/ask", json={"question": question})


def events(response):
    return [json.loads(line) for line in response.text.splitlines()]


def test_search_finds_the_right_report():
    with connect() as conn:
        assert retrieve(conn, "textures will not load")[0][1]["game"] == "Planet Coaster 2"


def test_list_games_filters():
    with connect() as conn:
        assert len(list_games(conn)) == 3
        assert list_games(conn, system="Microsoft Windows", performance="Great") == ["Doom"]


def test_ingest_twice_does_not_duplicate():
    with connect() as conn:
        ingest(conn, [{"report": r} for r in REPORTS])
        assert conn.execute("SELECT count(*) FROM reports").fetchone()[0] == 3


def test_ask_streams_sources_then_answer(client):
    first, *middle, last = events(ask(client))
    assert first["reports"][0]["game"] == "LEGO Jurassic World"
    assert [e["text"] for e in middle] == ["fake ", "answer"]
    assert last == {"type": "done"}


def test_page_is_served(client):
    assert "<form" in client.get("/").text


@pytest.mark.parametrize(
    "bad", [[], [{k: v for k, v in REPORTS[0].items() if k != "settings"}], REPORTS[:1]]
)
def test_ingest_refuses_to_wipe_good_data(bad):
    with connect() as conn:
        with pytest.raises(ValueError):
            ingest(conn, [{"report": r} for r in bad])
        assert conn.execute("SELECT count(*) FROM reports").fetchone()[0] == 3


def test_long_question_is_rejected(client):
    assert ask(client, "x" * 501).status_code == 422


def test_per_ip_limit(client, monkeypatch):
    monkeypatch.setattr(web, "PER_IP_PER_MINUTE", 2)
    assert [ask(client).status_code for _ in range(3)] == [200, 200, 429]


def test_daily_limit_applies_to_everyone(client, monkeypatch):
    monkeypatch.setattr(web, "DAILY_LIMIT", 2)
    codes = [
        client.post(
            "/ask", json={"question": f"doom {i}?"}, headers={"x-forwarded-for": f"10.0.0.{i}"}
        ).status_code
        for i in range(3)
    ]
    assert codes == [200, 200, 429]


def test_model_errors_are_not_leaked(client, monkeypatch):
    def fail(prompt):
        yield "partial"
        raise RuntimeError("secret detail")

    monkeypatch.setitem(web.BACKENDS, "claude", fail)
    response = ask(client)
    assert events(response)[-1]["type"] == "error"
    assert "secret detail" not in response.text


def test_games_endpoint(client):
    games = client.get("/games", params={"performance": "Perfect"}).json()["games"]
    assert games == ["LEGO Jurassic World"]


def test_overview_counts_and_filters():
    with connect() as conn:
        everything = overview(conn)
        windows = overview(conn, system="microsoft windows", name_contains="doo")
    assert (everything["total_reports"], everything["total_games"]) == (3, 3)
    assert everything["reports_by_system"]["Microsoft Windows"] == 2
    assert windows["most_reported_games"] == ["Doom"]


def test_claude_can_call_list_games(monkeypatch):
    """A fake Claude asks for the tool, then answers."""
    call = SimpleNamespace(
        type="tool_use",
        id="t1",
        name="list_games",
        input={"system": None, "performance": None, "name_contains": None},
    )
    replies = [
        SimpleNamespace(stop_reason="tool_use", content=[call]),
        SimpleNamespace(stop_reason="end_turn", content=[]),
    ]
    sent = []

    class Stream:
        def __init__(self, **request):
            sent.append(list(request["messages"]))
            self.reply = replies[len(sent) - 1]
            self.text_stream = ["3 games"] if len(sent) == 2 else []

        def __enter__(self):
            return self

        def __exit__(self, *error):
            return False

        def get_final_message(self):
            return self.reply

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=Stream)))
    monkeypatch.setattr(anthropic, "Anthropic", lambda: client)

    assert "".join(stream_claude("what games do you have?")) == "3 games"
    result = sent[1][-1]["content"][0]
    assert result["tool_use_id"] == "t1"
    assert json.loads(result["content"])["total_games"] == 3


@pytest.mark.parametrize(
    "typed, first",
    [("lego", "LEGO Jurassic World"), ("planet coster", "Planet Coaster 2"), ("DOOM", "Doom")],
)
def test_closest_games_handles_partial_names_and_typos(typed, first):
    with connect() as conn:
        assert closest_games(conn, typed)[0] == first


def test_closest_games_returns_nothing_for_nonsense():
    with connect() as conn:
        assert closest_games(conn, "qqqq zzzz") == []
        assert closest_games(conn, "???") == []


def test_seed_cache_writes_stored_settings(tmp_path):
    path = tmp_path / "data" / "cache.jsonl"
    with connect() as conn:
        assert seed_cache(conn, path) == 3
    entries = [json.loads(line) for line in path.read_text().splitlines() if line]
    assert {e["id"] for e in entries} == {"1", "2", "3"}
    assert entries[0]["settings"][0]["name"] == "emulator_version"


def counting_model(monkeypatch, pieces):
    calls = []

    def model(prompt):
        calls.append(prompt)
        yield from pieces

    monkeypatch.setitem(web.BACKENDS, "claude", model)
    return calls


def used_today():
    with connect() as conn:
        return conn.execute("SELECT coalesce(sum(requests), 0) FROM daily_usage").fetchone()[0]


def test_repeat_question_is_served_from_cache(client, monkeypatch):
    calls = counting_model(monkeypatch, ["stored ", "answer"])
    first = events(ask(client, "How does Doom run?"))
    second = events(ask(client, "  how does   DOOM run "))
    assert len(calls) == 1 and used_today() == 1
    assert second[0] == first[0]
    assert second[1] == {"type": "text", "text": "stored answer"}
    assert second[-1] == {"type": "done"}


def test_cached_answers_still_work_after_the_daily_limit(client, monkeypatch):
    monkeypatch.setattr(web, "DAILY_LIMIT", 1)
    assert ask(client, "doom one").status_code == 200
    assert ask(client, "doom one").status_code == 200
    assert ask(client, "doom two").status_code == 429


@pytest.mark.parametrize("pieces", [["half", Incomplete(" (cut off)")], [""]])
def test_incomplete_answers_are_not_cached(client, monkeypatch, pieces):
    calls = counting_model(monkeypatch, pieces)
    ask(client)
    ask(client)
    assert len(calls) == 2


def test_failed_answers_are_not_cached(client, monkeypatch):
    def fail(prompt):
        yield "partial"
        raise RuntimeError("boom")

    monkeypatch.setitem(web.BACKENDS, "claude", fail)
    ask(client)
    calls = counting_model(monkeypatch, ["good"])
    ask(client)
    assert len(calls) == 1


def test_new_data_empties_the_cache(client, monkeypatch):
    calls = counting_model(monkeypatch, ["answer"])
    ask(client)
    with connect() as conn:
        ingest(conn, [{"report": r} for r in REPORTS])
    ask(client)
    assert len(calls) == 2


@pytest.mark.parametrize(
    "first, second, model_calls",
    [
        # Same game, device and type: reused.
        ("how does doom run", "doom performance", 1),
        ("how does doom run", "how is doom on thor", 1),
        ("how does doom run", "best settings for doom", 1),
        ("does doom crash", "any issues with doom", 1),
        # A different game, device, type or an unknown title: not reused.
        ("how does doom run", "how does planet coaster 2 run", 2),
        ("how does doom run on thor max", "how does doom run on thor lite", 2),
        ("how does doom run", "does doom crash", 2),
        ("how does doom run", "which emulator for doom", 2),
        ("how does doom run", "how does doom eternal run", 2),
        ("how does doom run", "how does doom 3 run", 2),
        ("how does doom run", "how does doom not run", 2),
    ],
)
def test_which_questions_share_an_answer(client, monkeypatch, first, second, model_calls):
    calls = counting_model(monkeypatch, ["answer"])
    assert events(ask(client, first))[-1] == {"type": "done"}
    assert events(ask(client, second))[-1] == {"type": "done"}
    assert len(calls) == model_calls == used_today()


def test_cache_key_depends_on_the_model():
    with connect() as conn:
        assert cache_key(conn, "doom", "model-a") != cache_key(conn, "doom", "model-b")
        assert cache_key(conn, "persona 4", "m") != cache_key(conn, "persona 5", "m")
