"""Offline checks for the reading list and the shared catalog's independent state axes."""
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pymupdf
import pytest

from backend.library import init_catalog, paper_store, server
from backend.reading import pipeline, router, store, summary, team


FIRST = "arxiv:2401.99991"
OTHER = "arxiv:2205.13504"
READING = "/api/reading/papers"


@pytest.fixture
def workbench(tmp_path):
    db = tmp_path / "test.sqlite3"
    server.initialize_workspace(db)
    team.init_team(db)
    api = FastAPI()
    api.include_router(router.router)
    for pid in (FIRST, OTHER, "arxiv:2401.99992"):
        init_catalog.upsert_paper(db, dict(id=pid, title="Article " + pid, short_name="Study", venue="Journal", year=2024))
    try:
        with TestClient(api) as client:
            yield client, db
    finally:
        team.close_team()


def upload(client, pid, version="v1"):
    with pymupdf.open() as doc:
        doc.new_page().insert_text((50, 100), f"arXiv:{pid.split(':')[1]}{version} [cs.LG] Offline article")
        result = client.post(READING, files={"file": ("sample.pdf", doc.tobytes(), "application/pdf")})
    assert result.json() == {"paper_id": pid}


def scoped(client):
    rows = client.get(READING, params={"scope": "reading"}).json()
    assert all(init_catalog.in_workbench(row) for row in rows)
    return {row["id"]: row for row in rows}


def check(client, pid, *stages, running=False, failed=False, count=0):
    row = scoped(client)[pid]
    assert row["block_count"] == count
    expected = {stage: stage in stages for stage in ("summary", "translate", "full")}
    library_paper = init_catalog.get_paper(team.db_path, pid)
    server._paper_availability(SimpleNamespace(db=team.db_path, reading_states=team.catalog_states), [library_paper])
    for item in (row, library_paper):
        assert item["reading_stages"] == expected
        assert item["reading_running"] is running
        assert item["reading_failed"] is failed
    return row


def test_reading_job_before_first_block_and_after_failure(workbench, monkeypatch):
    client, db = workbench
    init_catalog.set_paper_status(db, FIRST, "deep_read")
    assert not scoped(client)[FIRST]["has_fulltext"]
    upload(client, FIRST)
    assert check(client, FIRST)["status"] == "deep_read"
    entered, release = Event(), Event()

    def fail(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        raise RuntimeError("offline failure")

    monkeypatch.setattr(pipeline, "_process", fail)
    try:
        result = client.post(f"{READING}/{FIRST}/prepare", json={"mode": "full"})
        assert result.is_success and entered.wait(10)
        check(client, FIRST, running=True)
    finally:
        release.set()
    pipeline.JOBS[FIRST]["thread"].join(10)
    job = client.get(f"{READING}/{FIRST}/job").json()
    assert job["finished"] and "offline failure" in job["errors"][0]
    assert check(client, FIRST, failed=True)["status"] == "deep_read"


def test_current_edition_only_batched_results_and_legacy_list(workbench):
    client, db = workbench
    for pid in (FIRST, OTHER):
        upload(client, pid)
        with patch.object(pipeline, "start_upload", side_effect=lambda pid, path, install: install(False)):
            team.prepare(pid)
        block = dict(id="p1-b1", paper_id=pid, page=1, kind="text", bbox=[0, 0, 60, 60],
                     en="Offline article", zh="译文" if pid == FIRST else "", notes=[], img="")
        store.replace_blocks(pid, [block])
        store.set_summary(pid, {"paper_id": pid, "items": [{"text": "摘要"}]})
    team.mark_complete(summary.paper_dir(FIRST) / "paper.pdf")
    init_catalog.set_paper_status(db, FIRST, "to_read")
    with (patch.object(store, "stage_inputs", wraps=store.stage_inputs) as batches,
          patch.object(paper_store, "source_pdf", side_effect=AssertionError("per-paper PDF lookup"))):
        rows = scoped(client)
        batches.assert_called_once()
        assert set(batches.call_args.args[0]) == {FIRST, OTHER}
        assert rows[FIRST]["status"] == "to_read"
        legacy = {p["id"]: p for p in client.get(READING).json()}
        assert legacy[FIRST]["block_count"] == 1 and "reading_stages" not in legacy[FIRST]
        assert any(not p["has_fulltext"] for p in legacy.values())
    check(client, FIRST, "summary", "translate", "full", count=1)
    with patch.dict(pipeline.JOBS, {OTHER: {"mode": "review", "finished": False}}):
        check(client, OTHER, "summary", count=1)
    init_catalog.set_trashed(db, OTHER, True)
    assert OTHER not in scoped(client)
    upload(client, FIRST, "v2")
    with patch.dict(pipeline.JOBS, {FIRST: {"mode": "full", "finished": False}}):
        check(client, FIRST)
    source = paper_store.source_pdf(db, FIRST)
    source.rename(source.with_suffix(".missing"))
    assert not scoped(client)[FIRST]["has_fulltext"]
