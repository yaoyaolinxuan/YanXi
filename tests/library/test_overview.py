"""The home page can only read summaries from an existing local workspace."""

import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.library import drafts, experiments, frontier, init_catalog, overview, paper_store, server
from backend.library.materials import Problem
from backend.shared import jobs


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "临时 #工作区.sqlite"
    monkeypatch.setattr(init_catalog, "SEED_CSV", tmp_path / "absent.csv")
    monkeypatch.setattr(init_catalog, "load_cache", lambda: {})
    monkeypatch.setattr(frontier, "_fetch", Mock(side_effect=AssertionError("unexpected network access")))
    server.initialize_workspace(path)
    return path


def test_get_only_and_no_writes(db):
    handler = SimpleNamespace(server=SimpleNamespace(db=db))
    original = db.read_bytes()
    path = "/api/library/overview"
    status, data = server.Handler.library_route(handler, "GET", path, ["overview"], {}, {})
    assert status == 200
    assert not any(data["counts"].values())
    assert data["frontier_updated_at"] is None
    for key in ("papers", "drafts", "experiments", "frontier"):
        assert data[key] == []
    for method in ("POST", "PATCH", "DELETE"):
        with pytest.raises(Problem, match="接口不存在"):
            server.Handler.library_route(handler, method, path, ["overview"], {}, {})
    assert original == db.read_bytes()
    missing = db.with_name("missing.sqlite")
    with pytest.raises(sqlite3.OperationalError):
        overview.snapshot(missing)
    assert not missing.exists()
    frontier._fetch.assert_not_called()


def test_catalog_status_fulltext_and_resource_counts(db):
    with closing(sqlite3.connect(db)) as con, con:
        for i, state in enumerate((*init_catalog.STATUSES, "skimmed", "to_read")):
            con.execute("""INSERT INTO papers(id, short_name, title, year, venue, status, is_classic)
                           VALUES (?, 'name', ?, ?, 'venue', ?, 0)""",
                        (f"p{i}", f"Study {i}", 2025-i if i < 5 else 0, state))
        for i in (4, 5):
            digest = str(i) * 64
            con.execute("INSERT INTO paper_documents VALUES (?, 1)", (digest,))
            con.execute("INSERT INTO paper_fulltext VALUES (?, ?, '{}')", (f"p{i}", digest))
            folder = paper_store._storage(db) / digest
            folder.mkdir(parents=True)
            (folder / "paper.pdf").touch()
            if i == 5:
                (folder / "fulltext.json").touch()
        for i, pid in enumerate(("p1", "p1", "p2", "removed")):
            con.execute("""INSERT INTO materials VALUES (?,?, 'source_clip', ?, '[]', 'private', ?, '{}')""",
                        (f"m{i}", pid, json.dumps([str(i)]), f"Excerpt {i}"))
        for i in range(6):
            con.execute("""INSERT INTO components(id, name, canonical, paper_id) VALUES (?, ?, ?, 'p1')""",
                        (f"c{i}", f"Method {i}", f"method{i}"))
    result = overview.snapshot(db)
    assert result["counts"] == dict(papers=6, to_read=2, skimmed=2, deep_read=1, unread=1, fulltext=1,
                                    drafts=0, experiments=0, materials=4, components=6, active_jobs=0,
                                    ai_full=0, ai_running=0)
    assert [p["id"] for p in result["papers"]] == ["p5", "p4", "p3", "p2", "p1"]
    assert result["papers"][0]["year"] is None
    assert [p["has_fulltext"] for p in result["papers"]] == [True, False, False, False, False]
    assert "private" not in str(result)


def test_overview_tracks_only_active_fulltexts_and_separates_ai_progress(db):
    with closing(sqlite3.connect(db)) as con, con:
        for i in range(1, 4):
            pid, digest = f"p{i}", str(i) * 64
            con.execute("""INSERT INTO papers(id, short_name, title, year, venue, status, is_classic)
                           VALUES (?, ?, ?, 2026, '', 'to_read', 0)""", (pid, pid, pid))
            con.execute("INSERT INTO paper_documents VALUES (?, 1)", (digest,))
            con.execute("INSERT INTO paper_fulltext VALUES (?, ?, '{}')", (pid, digest))
            folder = paper_store._storage(db) / digest
            folder.mkdir(parents=True)
            for name in ("paper.pdf", "fulltext.json"):
                (folder / name).touch()

    init_catalog.set_trashed(db, "p3", True)
    states = Mock(return_value=({"p1": {"full": True}, "p2": {"full": True}}, {"p2"}, set()))
    result = overview.snapshot(db, reading_states=states)
    states.assert_called_once_with({"p1": "1" * 64, "p2": "2" * 64})
    counts = result["counts"]
    assert counts["papers"] == counts["to_read"] == counts["fulltext"] == 2
    assert counts["ai_full"] == counts["ai_running"] == 1
    assert [(p["id"], p["reading_running"]) for p in result["papers"]] == [("p2", True), ("p1", False)]
    init_catalog.set_trashed(db, "p3", False)
    assert overview.snapshot(db)["counts"]["fulltext"] == 3


def test_only_latest_results_local_edition_and_active_jobs(db):
    for i in range(5):
        drafts.route(db, "POST", [], {}, dict(title=f"Draft {i}", blocks=[dict(kind="text", text="private")]))
    first = experiments.route(db, "POST", [], {}, dict(
        name="First", files=[dict(name="private.csv", content="dataset,variant,score\nA,Model,1")]))[1]
    experiments.route(db, "POST", [first["id"], "versions"], {}, dict(
        name="Latest", version=1, files=[dict(name="private.csv", content="dataset,variant,score\nA,Model,2")]))
    tasks = [jobs.enqueue(db, "test", {"secret": "private"}) for _ in range(4)]
    with closing(sqlite3.connect(db)) as con, con:
        for task, state in zip(tasks, ("queued", "running", "succeeded", "failed")):
            con.execute("UPDATE job_tasks SET status=? WHERE id=?", (state, task["id"]))
    edition = dict(items=[dict(id=str(i), title=f"Article {i}", abstract="private", year=2025,
                               venue="ICML", source_name="OpenAlex") for i in range(4)],
                   fetched_at="2025-12-01T00:00:00+00:00")
    frontier._save(db, edition)
    original = db.read_bytes()
    data = overview.snapshot(db)
    assert original == db.read_bytes()
    assert data["counts"]["active_jobs"] == 2
    assert data["counts"]["experiments"] == 1
    experiment, = data["experiments"]
    assert experiment["version"] == 2 and experiment["title"] == "Latest"
    assert data["counts"]["drafts"] == 5
    assert [draft["title"] for draft in data["drafts"]] == ["Draft 4", "Draft 3", "Draft 2"]
    assert [item["id"] for item in data["frontier"]] == ["0", "1", "2"]
    assert data["frontier_updated_at"] == edition["fetched_at"]
    assert "private" not in str(data)
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("UPDATE frontier_edition SET content='bad cache'")
    assert overview.snapshot(db)["frontier"] == []
    frontier._fetch.assert_not_called()
