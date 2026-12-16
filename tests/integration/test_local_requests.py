"""Local write boundaries for the workbench, standalone reader and internal server."""
from contextlib import closing
import sqlite3
from unittest.mock import Mock

from fastapi.testclient import TestClient
import httpx
import pymupdf
import pytest

from backend.library import figure_library, init_catalog, paper_store
from backend.reading import devserver, pipeline, store, team
from backend.shared import codex_models
from backend.workbench import create_app


PAPER = "arxiv:2301.00001"
READING = "/api/reading/papers"
LIBRARY = "/api/library/papers/" + PAPER
DRAFTS = "/api/library/drafts"
BAD_HEADERS = [
    {"Origin": "https://evil.example"},
    {"Origin": "null"},
    {"Sec-Fetch-Site": "cross-site"},
    {"Origin": "http://testserver", "Sec-Fetch-Site": "same-site"},
    {"Origin": "http://testserver:9000", "Sec-Fetch-Site": "same-origin"},
]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(codex_models, "_run", Mock(side_effect=AssertionError("Unexpected Codex call")))
    db = tmp_path / "workbench.db"
    with TestClient(create_app(db)) as session:
        init_catalog.upsert_paper(db, dict(id=PAPER, title="Example", short_name="Example", year=2024, venue="Test"))
        yield session


@pytest.mark.parametrize("headers", BAD_HEADERS)
def test_no_cross_site_operations(client, tmp_path, headers, monkeypatch):
    calls = Mock()
    calls.fetch.return_value = {"id": "task"}
    calls.scan.return_value = calls.extract.return_value = (202, {"task_id": "task"})
    calls.prepare.return_value = {"paper_id": PAPER}
    calls.review.return_value = True
    monkeypatch.setattr(paper_store, "enqueue_fetch", calls.fetch)
    monkeypatch.setattr(figure_library, "request_scan", calls.scan)
    monkeypatch.setattr(figure_library, "request_extract", calls.extract)
    monkeypatch.setattr(team, "prepare", calls.prepare)
    monkeypatch.setattr(pipeline, "start_review", calls.review)
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((60, 90), "An offline test paper.")
        files = {"file": ("test.pdf", pdf.tobytes(), "application/pdf")}
    paths = [LIBRARY + suffix for suffix in ("/fetch", "/figures", "/figures/one/extract")]
    paths += [READING + "/" + PAPER + suffix for suffix in ("/prepare", "/review")]
    before = set(tmp_path.rglob("*"))
    upload = client.post(READING, headers=headers, files=files)
    statuses = {path: client.post(path, headers=headers).status_code for path in paths}
    statuses[READING] = upload.status_code
    assert set(statuses.values()) == {403}, statuses
    assert not calls.mock_calls
    assert set(tmp_path.rglob("*")) == before
    with closing(sqlite3.connect(team.db_path)) as db:
        assert db.execute("SELECT count(*) FROM job_tasks").fetchone()[0] == 0


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_guard_precedes_routing(client, method):
    assert client.request(method, "/not-a-route", headers=BAD_HEADERS[0]).status_code == 403


def test_local_writes_and_progress(client):
    for headers in ({}, {"Sec-Fetch-Site": "none"},
                    {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}):
        assert client.post(DRAFTS, headers=headers, json={}).status_code == 201
    progress = client.get(f"{READING}/{PAPER}/progress")
    assert progress.headers["content-type"].startswith("text/event-stream")
    assert "event: done" in progress.text


def test_private_library_port(client):
    with httpx.Client(base_url=client.app.state.origin, trust_env=False) as direct:
        assert direct.get(DRAFTS).status_code == 200
        for headers in ({"Host": "evil.example"}, {"Host": "localhost:80@evil.example"}):
            response = direct.get(DRAFTS, headers=headers)
            assert response.status_code == 403
            assert set(response.json()["error"]) == {"code", "message"}
        for headers in BAD_HEADERS + [{"Host": "evil.example"}]:
            response = direct.post(DRAFTS, headers=headers, json={})
            assert response.status_code == 403
            assert set(response.json()["error"]) == {"code", "message"}
        assert direct.get(DRAFTS).json() == []
        assert direct.post(DRAFTS, headers={"Origin": str(client.app.state.origin)}, json={}).status_code == 201


def test_standalone_reader(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "ROOT", tmp_path)
    monkeypatch.setattr(store, "SEED", tmp_path / "missing.csv")
    monkeypatch.setenv("APP_DB", str(tmp_path / "app.db"))
    with TestClient(devserver.app) as client:
        for headers in BAD_HEADERS:
            assert client.post(READING, headers=headers).status_code == 403
        assert client.get(READING, headers={"Host": "evil.example"}).status_code == 400
        assert client.get(READING, headers={"Host": "localhost:8010"}).status_code == 200
        assert client.post(READING, headers={"Origin": "http://testserver"}).status_code == 422
