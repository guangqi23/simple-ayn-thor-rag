"""Runs against a real local Postgres (pgserver). The model call is faked."""

import json

import pgserver
import pytest
from fastapi.testclient import TestClient

import app as web
from db import connect
from ingest import ingest
from load_reports import load_chunks
from retrieve import list_games, retrieve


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
            "/ask", json={"question": "doom?"}, headers={"x-forwarded-for": f"10.0.0.{i}"}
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
