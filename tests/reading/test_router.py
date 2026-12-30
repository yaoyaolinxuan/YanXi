import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
from fastapi.testclient import TestClient

from backend.reading import store
from backend.reading.devserver import app

PAPER = "arxiv:2310.06625"
OTHER = "arxiv:2211.14730"
API = "/api/reading"
DETAIL = f"{API}/papers/{PAPER}"
BLOCKS = Path(__file__).parent / "fixtures/reading_blocks.json"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB", str(tmp_path / "app.db"))
    with TestClient(app) as session:
        store.import_blocks_json(PAPER, BLOCKS)
        yield session


def test_seed_list_detail_and_order(client):
    response = client.get(f"{API}/papers")
    assert response.status_code == 200
    rows = {row["id"]: row for row in response.json()}
    assert rows[OTHER]["block_count"] == 0
    assert rows[PAPER] == {
        "id": PAPER, "short_name": "Fieldwork",
        "title": "Fieldwork and Oral History",
        "venue": "Workshop 2024", "year": 2024, "status": "to_read", "block_count": 4,
    }
    detail = client.get(DETAIL).json()
    assert detail["paper"] == {
        "id": PAPER, "short_name": "Fieldwork", "title": rows[PAPER]["title"],
        "venue": "Workshop 2024", "year": 2024, "arxiv_id": "2310.06625", "doi": None,
        "status": "to_read", "is_classic": False, "openreview_forum": None,
    }
    assert detail["components"] == []
    assert detail["summary"] is None
    original = json.loads(BLOCKS.read_text())
    assert detail["blocks"] == [original[i] for i in (2, 3, 1, 0)]
    revin = client.get(f"{API}/papers/openreview:cGDAkQo1C0p").json()["paper"]
    assert revin["openreview_forum"] == "cGDAkQo1C0p"
    assert revin["is_classic"] is True


def test_status_only_changes_on_user_action(client):
    for status in ("unread", "to_read", "skimmed", "deep_read"):
        response = client.post(DETAIL + "/status", json={"status": status})
        assert response.status_code == 200
        assert client.get(DETAIL).json()["paper"]["status"] == status
    for invalid in ("reread", "read", "", None):
        assert client.post(DETAIL + "/status", json={"status": invalid}).status_code == 422
    with pytest.raises(ValueError):
        store.set_status(PAPER, "read")
    store.import_seed()
    store.upsert_paper({**store.get_paper(PAPER), "status": "to_read"})
    store.import_blocks_json(PAPER, BLOCKS)
    assert store.get_paper(PAPER)["status"] == "deep_read"


def test_summary_and_components(client):
    item = {"field": "method", "text": "变量被嵌入为 token。", "sources": ["p1-b9"]}
    summary = {"paper_id": PAPER, "items": [item]}
    store.set_summary(PAPER, {"paper_id": PAPER, "items": []})
    store.set_summary(PAPER, summary)
    component = {
        "id": "itransformer-variate-token", "name": "变量 token", "canonical": "变量 token（倒置嵌入）",
        "tags": ["token", "channel"], "paper_id": PAPER, "sources": ["p1-b9"],
        "origin": "extracted", "is_new": False,
    }
    store.upsert_components([component])
    store.upsert_components([{**component, "problem": "多变量预测"}])
    detail = client.get(DETAIL).json()
    assert detail["summary"] == summary
    saved, = detail["components"]
    assert saved["problem"] == "多变量预测"
    assert {k: saved[k] for k in component} == component
    assert store.list_components(OTHER) == []


def test_reviews_are_scoped_to_paper_and_preserve_status(client):
    assert client.get(DETAIL).json()["review"] is None
    assert store.get_review(PAPER) is None
    store.set_status(PAPER, "skimmed")
    review = {
        "paper_id": PAPER, "forum_url": "https://openreview.net/forum?id=JePfAI8fah",
        "reviews": [{"reviewer": "测试审稿人", "rating": 6, "points": [
            {"id": "W1", "text": "是否比较了基线？", "response": "见表 1。"},
            {"id": "Q1", "text": "输入长度是多少？", "response": None},
        ]}],
        "meta": "测试汇总", "decision": None,
    }
    store.set_review(PAPER, review)
    assert client.get(DETAIL).json()["review"] == review
    updated = {**review, "decision": "Accept"}
    store.set_review(PAPER, updated)
    with pytest.raises(ValueError):
        store.set_review(OTHER, updated)
    assert client.get(f"{API}/papers/{OTHER}").json()["review"] is None
    detail = client.get(DETAIL).json()
    assert detail["review"] == updated
    assert detail["paper"]["status"] == "skimmed"


def test_review_panel_and_offline_discussion(client):
    page = client.get("/reading/").text
    assert 'id="review-points"' in page
    assert client.get("/reading/review.js").status_code == 200
    assert client.get(API + "/reviews/availability").json() == {}
    assert store.get_review(PAPER) is None


def test_review_list_and_preview_are_read_only(client, monkeypatch):
    from backend.reading import review_archive, review_extract, review_fetch

    def unexpected(*args, **kwargs):
        pytest.fail("浏览审稿列表和预览不能联网或调用模型")

    monkeypatch.setattr(review_fetch.httpx, "get", unexpected)
    monkeypatch.setattr(review_extract, "call_json", unexpected)
    title = store.get_paper(OTHER)["title"]
    forum = "forum123"
    root = {"forum": forum, "replyto": forum, "id": "root", "readers": ["everyone"],
            "signatures": ["Venue/Reviewer_A"], "_kind": "Official_Review",
            "content": {"weaknesses": "What are the limitations?", "rating": "6: accept"}}
    reply = {**root, "id": "reply", "replyto": "root", "_kind": "Official_Comment",
             "signatures": ["Venue/Authors"], "content": {"comment": "Here is our response."}}
    hidden = {**root, "id": "hidden", "readers": ["committee"]}

    def lookup(titles, known):
        if title in titles:
            return forum, [reply, root, root, hidden]
        if known == "cGDAkQo1C0p":
            return known, [{**root, "forum": known, "replyto": known, "_kind": "Decision"}]
        return None

    monkeypatch.setattr(review_archive, "lookup", lookup)
    before = store.list_papers()
    assert client.get(API + "/reviews/availability").json() == {
        OTHER: {"state": "original", "count": 1}}
    preview = client.get(f"{API}/papers/{OTHER}/review/preview").json()
    assert preview["entries"] == [{"id": "root", "reviewer": "A", "rating": 6}]
    assert {n["id"] for n in preview["notes"]} == {"root", "reply"}
    assert client.get(f"{API}/papers/openreview:cGDAkQo1C0p/review/preview").json() is None
    assert client.get(f"{API}/papers/unknown/review/preview").status_code == 404
    assert not store.get_blocks(OTHER) and not store.get_review(OTHER)
    assert store.list_papers() == before
    assert store.get_paper(OTHER)["openreview_forum"] is None
    # 文件名不含标题时，列表与预览都沿用上传流程识别的首页标题。
    local = "local:example"
    store.upsert_paper({"id": local, "title": "upload"})
    block = {**store.get_blocks(PAPER)[0], "paper_id": local, "en": title}
    store.replace_blocks(local, [block])
    assert client.get(API + "/reviews/availability").json()[local]["count"] == 1
    assert client.get(f"{API}/papers/{local}/review/preview").json() == preview


def test_public_original_survives_failed_extraction_and_replaces_old_warning(client, tmp_path, monkeypatch):
    from backend.reading import review_extract, review_fetch, reviews, summary

    monkeypatch.setenv("READING_REVIEW_INDEX", str(tmp_path / "absent"))
    monkeypatch.setenv("READING_REVIEW_ONLINE", "0")
    monkeypatch.setattr(summary, "ROOT", tmp_path)
    path = f"{API}/papers/{OTHER}"
    paper = store.get_paper(OTHER)
    reviews.run(OTHER, lambda *args: None)
    assert client.get(path).json()["review_status"]["state"] == "unavailable"
    forum = "PublicForum"
    root = {"id": "note", "forum": forum, "replyto": forum, "readers": ["everyone"],
            "signatures": ["Conf/Reviewer_A"], "_kind": "Official_Review", "content": {"review": "Text"}}
    notes = review_fetch.normalize_notes(forum, [root])
    review_fetch.save_public(paper, forum, notes)
    assert client.get(path).json()["review_status"] == {"state": "original", "message": "", "has_originals": True}
    (summary.paper_dir(OTHER) / "review-public.json").unlink()

    def failed_model(*args):
        raise RuntimeError("model unavailable")

    with monkeypatch.context() as online:
        online.setattr(review_fetch, "fetch", lambda *args: (forum, notes))
        online.setattr(review_extract, "extract", failed_model)
        reviews.run(OTHER, lambda *args: None)
    assert store.get_review(OTHER) is None
    assert client.get(API + "/reviews/availability").json()[OTHER] == {"state": "original", "count": 1}
    assert client.get(path + "/review/preview").json()["entries"][0]["id"] == "note"
    assert store.get_paper(OTHER) == paper


def test_review_markers_prefer_saved_results_and_track_partial_state(client, tmp_path, monkeypatch):
    from backend.reading import reviews, summary

    monkeypatch.setenv("READING_REVIEW_INDEX", str(tmp_path / "absent"))
    monkeypatch.setattr(summary, "ROOT", tmp_path)
    path = API + "/reviews/availability"
    assert client.get(path).json() == {}
    store.set_review(OTHER, {"paper_id": OTHER, "reviews": []})
    assert OTHER not in client.get(path).json()
    entry = {"reviewer": "A", "rating": 4, "points": [{"id": "Q1", "text": "审稿原文", "response": None}]}
    store.set_review(OTHER, {"paper_id": OTHER, "reviews": [entry]})
    assert client.get(path).json()[OTHER] == {"state": "ready", "count": 1}
    cache = summary.paper_dir(OTHER) / "review-cache.json"
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({"paper_id": OTHER, "state": "partial",
                                 "fingerprint": reviews._fingerprint(store.get_review(OTHER))}))
    assert client.get(path).json()[OTHER] == {"state": "partial", "count": 1}
    store.set_review(OTHER, {"paper_id": OTHER, "reviews": [entry, {**entry, "reviewer": "B"}]})
    assert client.get(path).json()[OTHER] == {"state": "ready", "count": 2}


def test_original_posts_are_available_in_the_reader(client):
    page = client.get("/reading/").text
    assert '<dialog id="original-dialog"' in page
    assert '<button id="review-forum"' in page
    assert 'target="_blank"' not in page
    assert client.get("/reading/review-original.js").status_code == 200
    assert client.get(DETAIL + "/review/originals").status_code == 404


def test_material_uses_image_from_matching_paper(client):
    blocks = store.get_blocks(PAPER)
    figure = blocks[-1]
    other_img = "data/papers/arxiv-2211.14730/img/p2-b1.png"
    store.replace_blocks(OTHER, [{**figure, "paper_id": OTHER, "img": other_img}])
    for paper_id, img in [(PAPER, figure["img"]), (OTHER, other_img)]:
        body = {"paper_id": paper_id, "block_id": figure["id"], "tags": ["图"], "note": "模型结构"}
        response = client.post(API + "/materials", json={**body, "img": "无效图片路径"})
        assert response.status_code == 200
        assert response.json() == {**body, "id": response.json()["id"], "img": img}
    store.replace_blocks(PAPER, blocks[:1])
    assert store.get_blocks(OTHER)[0]["img"] == other_img
    assert len(store.get_blocks(PAPER)) == 1
    assert store.list_materials(PAPER)[0]["img"] == figure["img"]
    assert len(store.list_materials()) == 2
    response = client.post(API + "/materials", json={"paper_id": PAPER, "block_id": figure["id"]})
    assert response.status_code == 404


def test_failed_import_preserves_previous_blocks(client):
    blocks = store.get_blocks(PAPER)
    with pytest.raises(sqlite3.IntegrityError):
        store.replace_blocks(PAPER, [blocks[0], blocks[0]])
    with pytest.raises(ValueError):
        store.replace_blocks(PAPER, [{**blocks[0], "paper_id": OTHER}])
    assert store.get_blocks(PAPER) == blocks


def test_qa_optional_integration(client, monkeypatch):
    name = "backend.reading.qa"
    monkeypatch.setitem(sys.modules, name, None)
    body = {"question": "变量如何表示？"}
    missing = client.post(DETAIL + "/qa", json=body)
    assert missing.status_code == 501
    assert missing.json() == {"detail": "问答还没接上"}
    qa = ModuleType(name)
    result = {"answer": "每个变量对应一个 token。[p1-b9]", "sources": ["p1-b9"]}

    def answer(paper_id, question):
        assert (paper_id, question) == (PAPER, body["question"])
        return result

    qa.answer = answer
    monkeypatch.setitem(sys.modules, name, qa)
    response = client.post(DETAIL + "/qa", json=body)
    assert response.status_code == 200
    assert response.json() == result
    assert client.post(DETAIL + "/qa", json={"question": " "}).status_code == 422


def test_unknown_paper(client):
    path = API + "/papers/arxiv:missing"
    assert client.get(path).status_code == 404
    assert client.post(path + "/status", json={"status": "unread"}).status_code == 404
    assert client.post(path + "/qa", json={"question": "方法？"}).status_code == 404


def test_static_app_and_lifespan(client, monkeypatch, tmp_path):
    monkeypatch.setattr(store, "ROOT", tmp_path)
    sample = tmp_path / "data/papers/arxiv-2310.06625/paper.pdf"
    sample.parent.mkdir(parents=True)
    sample.write_bytes(b"%PDF-1.7")
    assert client.get("/", follow_redirects=False).headers["location"] == "/reading/"
    assert "阅读工作台" in client.get("/reading/").text
    for filename in ("reading.js", "reading.css"):
        assert client.get("/reading/" + filename).status_code == 200
    pdf = client.get("/data/papers/arxiv-2310.06625/paper.pdf", headers={"Range": "bytes=0-4"})
    assert pdf.content == b"%PDF-"
    for private in ("app.db", "openreview-index.sqlite3", "papers/arxiv-2310.06625/blocks.json"):
        path = tmp_path / "data" / private
        path.write_bytes(b"private")
        assert client.get("/data/" + private).status_code == 404
    image = sample.parent / "img/p1-b1.png"
    image.parent.mkdir()
    image.write_bytes(b"png")
    assert client.get("/data/papers/arxiv-2310.06625/img/p1-b1.png").content == b"png"
    monkeypatch.setattr(store, "import_seed", lambda: pytest.fail("非空库不应再次导入"))
    with TestClient(app) as restarted:
        assert len(restarted.get(DETAIL).json()["blocks"]) == 4


def test_import_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB", str(tmp_path / "cli.db"))
    command = [sys.executable, "-m", "backend.reading.store"]
    subprocess.run(command + ["import-seed", str(store.SEED.resolve())], check=True, cwd=store.PROJECT)
    subprocess.run(command + ["import-blocks", PAPER, str(BLOCKS.resolve())], check=True, cwd=store.PROJECT)
    assert len(store.get_blocks(PAPER)) == 4
    with sqlite3.connect(os.environ["APP_DB"]) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"papers", "blocks", "components", "summaries", "materials", "reviews"} <= tables


def test_refuse_shared_database_even_after_rename(tmp_path, monkeypatch):
    path = tmp_path / "renamed.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, openalex_id TEXT)")
    monkeypatch.setenv("APP_DB", str(path))
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match="团队数据库"):
        store.init_db()
    assert path.read_bytes() == before
