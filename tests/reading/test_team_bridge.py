"""Exercise the shared catalog and clips with generated, offline PDFs."""
import hashlib
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pymupdf
import pytest

from backend.library import components, init_catalog, materials, paper_store, server
from backend.reading import pipeline, router, segment, store, team
from backend.shared import workspace


def pdf(text):
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((70, 100), text)
        return doc.tobytes()


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    db = tmp_path / "workspace.sqlite3"
    server.initialize_workspace(db)
    team.init_team(db)
    for pid in ("arxiv:2205.13504", "arxiv:2401.99991"):
        init_catalog.upsert_paper(db, dict(id=pid, title="Archive " + pid, short_name="Survey", venue="Journal", year=2024))
    processed = []

    def offline_segmentation(paper_id, path, prepare):
        prepare(False)
        blocks = segment.segment_page(path, paper_id, 1, no_llm=True)
        store.replace_blocks(paper_id, blocks)
        team.mark_complete(path)
        processed.append(paper_id)

    monkeypatch.setattr(pipeline, "start_upload", offline_segmentation)
    api = FastAPI()
    api.include_router(router.router)
    try:
        with TestClient(api) as client:
            yield client, db, processed
    finally:
        team.close_team()


def upload(client, data):
    result = client.post("/api/reading/papers", files={"file": ("example.pdf", data, "application/pdf")})
    assert result.status_code == 200, result.text
    assert set(result.json()) == {"paper_id"}
    return result.json()["paper_id"]


def upload_and_prepare(client, data):
    pid = upload(client, data)
    assert client.post("/api/reading/papers/" + pid + "/prepare").is_success
    return pid


def test_compat_upload_waits_for_explicit_prepare_even_on_repeat(bridge, monkeypatch):
    client, db, processed = bridge
    models = Mock()
    monkeypatch.setattr(team, "models", models)
    original = pdf("arXiv:2401.99991 [cs.LG] Full text without model processing.")
    pid = upload(client, original)
    assert pid == "arxiv:2401.99991"
    assert upload(client, original) == pid
    assert paper_store.source_pdf(db, pid).read_bytes() == original
    path = "/api/reading/papers/" + pid
    detail = client.get(path).json()
    assert detail["paper"]["has_fulltext"] and detail["paper"]["status"] == "to_read"
    assert detail["translation_scope"]["total_pages"] == 1
    assert detail["translation_scope"]["body_pages"] == []
    assert not any(detail["stages"].values())
    assert not detail["blocks"] and detail["summary"] is None and detail["reading_scope"] is None
    assert client.get(path + "/job").json()["started_at"] is None
    assert not processed and team.current_document(pid) is None
    assert not models.mock_calls
    assert client.post(path + "/prepare", json={"mode": "full"}).is_success
    assert processed == [pid] and client.get(path).json()["blocks"]
    assert init_catalog.get_paper(db, pid)["status"] == "to_read"


def test_resume_scope_is_stable_and_bound_to_current_pdf_and_paper(bridge):
    client, db, _ = bridge
    pid = upload_and_prepare(client, pdf("arXiv:2205.13504 [cs.LG] Original text on page one."))
    assert pid == "arxiv:2205.13504"
    initial = init_catalog.get_paper(db, pid)["status"]
    url = "/api/reading/papers/" + pid
    token = client.get(url).json()["reading_scope"]
    assert token and str(db.parent) not in token
    assert client.get(url).json()["reading_scope"] == token
    other = upload_and_prepare(client, pdf("A different paper."))
    assert client.get("/api/reading/papers/" + other).json()["reading_scope"] != token
    assert upload_and_prepare(client, pdf("arXiv:2205.13504 [cs.LG] A new version.")) == pid
    assert client.get(url).json()["reading_scope"] not in (token, None)
    assert init_catalog.get_paper(db, pid)["status"] == initial


def test_section_translation_checks_current_edition_and_trash(bridge):
    client, db, _ = bridge
    pid = upload_and_prepare(client, pdf("A short paper."))
    path = "/api/reading/papers/" + pid
    first, = store.get_blocks(pid)
    heading = {**first, "id": "p1-b2", "kind": "title", "en": "References"}
    store.replace_blocks(pid, [first, heading, {**first, "id": "p1-b3", "en": "[1] Source."}])
    body = {"start_id": heading["id"]}
    assert client.get(path).json()["deferred_sections"][0]["start_id"] == heading["id"]
    init_catalog.set_trashed(db, pid, True)
    assert client.post(path + "/translate-section", json=body).status_code == 409
    init_catalog.set_trashed(db, pid, False)
    marker = store.ROOT / "data" / "papers" / store.paper_folder(pid) / "document-id"
    marker.write_text("superseded")
    assert client.get(path).json()["deferred_sections"] == []
    assert client.post(path + "/translate-section", json=body).status_code == 409
    assert pipeline.job_snapshot(pid)["started_at"] is None


def test_upload_canonical_id_state_clip_and_immutable_source(bridge):
    client, db, processed = bridge
    original = pdf("arXiv:2205.13504 [cs.LG] Original evidence from our integration test.")
    revised = pdf("arXiv:2205.13504 [cs.LG] Revised evidence from our integration test.")
    pid = upload_and_prepare(client, original)
    assert pid == "arxiv:2205.13504"
    path = "/api/reading/papers/" + pid
    first = client.get(path).json()
    assert "Original evidence" in first["blocks"][0]["en"]
    local_id = first["blocks"][0]["id"]
    assert client.post(path + "/status", json={"status": "deep_read"}).is_success
    assert init_catalog.get_paper(db, pid)["status"] == "deep_read"
    init_catalog.set_paper_status(db, pid, "skimmed")
    assert client.get(path).json()["paper"]["status"] == "skimmed"
    request = {"paper_id": pid, "block_id": local_id, "tags": ["联调"], "note": "来自 A"}
    card = client.post("/api/reading/materials", json=request).json()
    assert materials.material(db, card["id"])["note"] == "来自 A"
    assert client.post("/api/reading/materials", json=request).json()["id"] == card["id"]
    shared_id = card["source_block_ids"][0]
    assert first["blocks"][0]["shared_id"] == shared_id
    image = workspace.block_image(db, pid, shared_id)
    original_png = image.read_bytes()
    assert original_png.startswith(b"\x89PNG")
    assert client.post(path + "/prepare").is_success
    assert processed == [pid]
    assert upload(client, revised) == pid
    waiting = client.get(path).json()
    assert processed == [pid] and paper_store.source_pdf(db, pid).read_bytes() == revised
    assert waiting["paper"]["has_fulltext"] and not waiting["blocks"] and waiting["reading_scope"] is None
    assert client.post(path + "/prepare").is_success
    assert processed == [pid, pid]
    second = client.get(path).json()
    assert "Revised evidence" in second["blocks"][0]["en"]
    second_card = client.post("/api/reading/materials", json=request).json()
    assert second_card["source_block_ids"] != [shared_id]
    assert image.read_bytes() == original_png
    # A tab opened before the replacement still saves exactly the displayed edition.
    assert client.post("/api/reading/materials", json={**request, "block_id": shared_id}).json()["id"] == card["id"]
    original_id = hashlib.sha256(original).hexdigest()
    assert workspace.block_source(db, pid, shared_id)["source_url"].endswith(original_id + "/paper.pdf#page=1")
    assert "Original evidence" in workspace.block_source(db, pid, shared_id)["en"]
    assert init_catalog.get_paper(db, pid)["status"] == "skimmed"
    assert components.search(db, paper_id=pid) == []


def test_trashing_a_processed_upload_keeps_summary_materials_and_links(bridge):
    client, db, processed = bridge
    original = pdf("A local article about forecasting.")
    pid = upload_and_prepare(client, original)
    path = "/api/reading/papers/" + pid
    block, = client.get(path).json()["blocks"]
    card = client.post("/api/reading/materials", json={
        "paper_id": pid, "block_id": block["id"], "tags": [], "note": "keep"
    }).json()
    summary = {"paper_id": pid, "items": [{"field": "method", "text": "示例", "sources": [block["id"]]}]}
    store.set_summary(pid, summary)
    init_catalog.set_trashed(db, pid, True)
    assert pid not in {p["id"] for p in client.get("/api/reading/papers").json()}
    assert client.get(path).json()["paper"]["is_trashed"]
    assert client.get(path).json()["summary"] == summary
    assert materials.material(db, card["id"])["note"] == "keep"
    assert "forecasting" in workspace.block_source(db, pid, block["shared_id"])["en"]
    with pytest.raises(init_catalog.CatalogProblem) as err:
        init_catalog.delete_paper(db, pid)
    assert err.value.code == "paper_in_use"
    assert upload(client, original) == pid
    assert processed == [pid]
    detail = client.get(path).json()
    assert not detail["paper"]["is_trashed"]
    assert detail["summary"] == summary and detail["blocks"] == [block]


def test_local_paper_reuses_library_identity_and_new_paper_needs_preparation(bridge):
    client, db, processed = bridge
    source = pdf("A local article without an archive identifier.")
    local = upload(client, source)
    assert local == "local:" + hashlib.sha256(source).hexdigest()
    assert init_catalog.get_paper(db, local)["title"] == "example"
    assert not processed
    pid = "arxiv:2310.06625"
    init_catalog.upsert_paper(db, dict(id=pid, title="Text", short_name="Text", venue="Journal", year=2024))
    detail = client.get("/api/reading/papers/" + pid)
    assert detail.json()["paper"]["id"] == pid
    assert detail.json()["blocks"] == []
    assert client.post("/api/reading/papers/" + pid + "/qa", json={"question": "依据？"}).status_code == 409
    assert client.post("/api/reading/papers/" + pid + "/prepare").status_code == 404


def test_team_cache_upgrade_removes_shadow_marks_and_keeps_reader_artifacts(tmp_path):
    from contextlib import closing
    import sqlite3
    db = tmp_path / "old.sqlite"
    server.initialize_workspace(db)
    pid = "arxiv:2401.99991"
    init_catalog.upsert_paper(db, dict(id=pid, title="Archive", short_name="Study", venue="Journal", year=2024))
    path = db.with_name(db.name + ".reading") / "data/app.db"
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as legacy, legacy:
        legacy.executescript(store.SCHEMA.replace("'unread','to_read','skimmed','deep_read'",
                                                  "'to_read','skimmed','deep_read','reread'"))
        legacy.execute("INSERT INTO papers(id,title,status) VALUES (?, 'Cache', 'reread')", (pid,))
        legacy.execute("INSERT INTO summaries VALUES (?, ?)", (pid, '[{"text":"preserved"}]'))
    for _ in range(2):
        team.init_team(db)
        try:
            with store._connection() as cache:
                assert "status" not in [r["name"] for r in cache.execute("PRAGMA table_info(papers)")]
                assert cache.execute("PRAGMA foreign_key_check").fetchall() == []
            assert store.get_paper(pid)["status"] == "unread"
            assert store.get_summary(pid)["items"] == [{"text": "preserved"}]
            store.upsert_paper(dict(team.paper(pid), status="deep_read"))
            assert init_catalog.get_paper(db, pid)["status"] == "unread"
        finally:
            team.close_team()


def test_workbench_status_controls_both_reading_views_and_graph_even_without_pdf(bridge):
    from types import SimpleNamespace
    from backend.library import overview
    client, db, _ = bridge
    handler = SimpleNamespace(server=SimpleNamespace(db=db, reading_states=team.catalog_states))
    pid = "arxiv:2401.99991"
    api = "/api/reading/papers"

    def select(kind):
        return server.Handler.library_route(handler, "GET", "/api/library/" + kind, [kind],
                                            {"scope": "reading"}, {})[1]

    def check(expected):
        rows = client.get(api + "?scope=reading").json()
        assert {p["id"] for p in rows} == expected
        assert {p["id"] for p in select("papers")["papers"]} == expected
        assert {p["id"] for p in select("graph")["nodes"]} == expected
        counts = overview.snapshot(db)["counts"]
        assert sum(counts[mark] for mark in init_catalog.WORKBENCH_STATUSES) == len(expected)
        assert counts["unread"] + len(expected) == counts["papers"]
        return rows

    check(set())
    for mark in init_catalog.WORKBENCH_STATUSES:
        assert client.post(f"{api}/{pid}/status", json={"status": mark}).is_success
        row, = check({pid})
        assert row["status"] == mark and not row["has_fulltext"] and row["can_fetch"]
        assert not any(row["reading_stages"].values()) and row["block_count"] == 0
    init_catalog.set_trashed(db, pid, True)
    check(set())
    assert client.post(f"{api}/{pid}/status", json={"status": "unread"}).status_code == 409
    init_catalog.set_trashed(db, pid, False)
    assert check({pid})[0]["status"] == "deep_read"
    upload_and_prepare(client, pdf("arXiv:2401.99991 [cs.LG] New text and its provenance."))
    before = client.get(f"{api}/{pid}").json()
    assert check({pid})[0]["has_fulltext"]
    init_catalog.set_paper_status(db, pid, "unread")
    check(set())
    assert client.get(f"{api}/{pid}").json()["blocks"] == before["blocks"]
    init_catalog.set_paper_status(db, pid, "to_read")
    assert check({pid})[0]["block_count"] == len(before["blocks"]) > 0
