"""Exercise the shared catalog and clips with generated, offline PDFs."""
import hashlib

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pymupdf
import pytest

from backend.library import components, init_catalog, materials, server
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
    return result.json()["paper_id"]


def test_upload_canonical_id_state_clip_and_immutable_source(bridge):
    client, db, processed = bridge
    init_catalog.upsert_paper(db, dict(id="arxiv:2205.13504", title="Archive Survey", short_name="Survey", venue="Journal", year=2024))
    original = pdf("arXiv:2205.13504 [cs.LG] Original evidence from our integration test.")
    revised = pdf("arXiv:2205.13504 [cs.LG] Revised evidence from our integration test.")
    pid = upload(client, original)
    assert pid == "arxiv:2205.13504"
    path = "/api/reading/papers/" + pid
    first = client.get(path).json()
    assert "Original evidence" in first["blocks"][0]["en"]
    local_id = first["blocks"][0]["id"]
    assert client.post(path + "/status", json={"status": "deep_read"}).is_success
    assert init_catalog.get_paper(db, pid)["status"] == "deep_read"
    init_catalog.set_paper_status(db, pid, "reread")
    assert client.get(path).json()["paper"]["status"] == "reread"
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
    assert init_catalog.get_paper(db, pid)["status"] == "reread"
    assert components.search(db, paper_id=pid) == []


def test_local_paper_reuses_library_identity_and_new_paper_needs_preparation(bridge):
    client, db, _ = bridge
    source = pdf("A local article without an archive identifier.")
    assert upload(client, source) == "local:" + hashlib.sha256(source).hexdigest()
    pid = "arxiv:2310.06625"
    init_catalog.upsert_paper(db, dict(id=pid, title="Text", short_name="Text", venue="Journal", year=2024))
    detail = client.get("/api/reading/papers/" + pid)
    assert detail.json()["paper"]["id"] == pid
    assert detail.json()["blocks"] == []
    assert client.post("/api/reading/papers/" + pid + "/qa", json={"question": "依据？"}).status_code == 409
    assert client.post("/api/reading/papers/" + pid + "/prepare").status_code == 404
