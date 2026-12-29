"""审稿重试只使用临时阅读库、合成原帖和离线模型。"""

import json

import pytest

from backend.reading import review_extract, review_fetch, reviews, store, summary


PID = "arxiv:2501.12345"
FORUM = "TestForum"
PAPER = {"id": PID, "title": "Sample of public discussions", "openreview_forum": FORUM}


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(summary, "ROOT", tmp_path)
    monkeypatch.setenv("APP_DB", str(tmp_path / "app.db"))
    monkeypatch.setenv("READING_REVIEW_INDEX", str(tmp_path / "missing.sqlite"))
    monkeypatch.setenv("READING_REVIEW_ONLINE", "0")
    monkeypatch.setattr(review_fetch.httpx, "get", lambda *a, **kw: pytest.fail("意外联网"))
    monkeypatch.setattr(review_extract, "call_json", lambda *a, **kw: pytest.fail("意外调用模型"))
    store.init_db()
    store.upsert_paper(PAPER)
    directory = summary.paper_dir(PID)
    directory.mkdir(parents=True)
    return directory


def _status():
    return reviews.status(PID, store.get_review(PID))


def _run(retry=True):
    return reviews.run(PID, lambda *a: None, retry=retry)


@pytest.mark.parametrize("text,response,meta,expected", [
    ("Which seeds?", None, None, "partial"),
    ("", None, None, "partial"),
    ("使用哪些种子？", "Five seeds.", None, "partial"),
    ("使用哪些种子？", None, "A good paper.", "partial"),
    ("使用哪些种子？", None, None, "ready"),
])
def test_check_actual_text_even_without_matching_cache(folder, text, response, meta, expected):
    point = {"id": "Q1", "text": text, "response": response}
    row = {"reviewer": "A", "rating": 4, "points": [point]}
    store.set_review(PID, {"paper_id": PID, "reviews": [row], "meta": meta})
    assert _status()["state"] == expected
    for fingerprint in ("stale", reviews._fingerprint(store.get_review(PID))):
        reviews.write_json(folder / "review-cache.json",
                           {"paper_id": PID, "state": "ready", "fingerprint": fingerprint})
        assert reviews.availability()[PID] == {"state": expected, "count": 1}
        assert _status()["state"] == expected
    assert reviews.status(PID, store.get_review(PID), running=True)["state"] == "running"
    assert ("重试" in _run(retry=False)) == (expected == "partial")


def test_empty_review_and_empty_points_are_not_complete(folder):
    store.set_review(PID, {"paper_id": PID, "reviews": [{"reviewer": "A", "points": []}]})
    assert _status()["state"] == "partial"
    store.set_review(PID, {"paper_id": PID, "reviews": []})
    assert _status()["state"] == "idle" and PID not in reviews.availability()
    _run()
    assert _status()["state"] == "unavailable"


def _notes():
    def note(key, parent, kind, author, text):
        return {"id": key, "forum": FORUM, "readers": ["everyone"], "replyto": parent,
                "_kind": kind, "signatures": ["Venue/" + author], "content": {"comment": text}}

    posts = [note("meta", FORUM, "Meta_Review", "Area_Chair", "Good results.")]
    for name in ("A", "B"):
        posts.append(note(name, FORUM, "Official_Review", "Reviewer_" + name, "Which seeds?"))
        posts.append(note(name + "reply", name, "Official_Comment", "Authors", "We ran five seeds."))
    return review_fetch.normalize_notes(FORUM, posts)


def _model(monkeypatch, *failed):
    def generate(data, schema):
        key = "meta" if schema is review_extract.META_SCHEMA else data["thread"][0]["id"]
        if key in failed:
            raise RuntimeError("offline")
        if key == "meta":
            return {"meta": "实验结果好。"}
        return {"points": [{"type": "Q", "text": "使用哪些种子？", "review_id": key,
                            "issue_quote": "Which seeds?", "note_id": key + "reply",
                            "quote": "We ran five seeds.", "response": "测试了五个种子。"}]}

    monkeypatch.setattr(review_extract, "_generate", generate)


def test_retry_from_legacy_cache_preserves_chinese_and_sources(folder, monkeypatch):
    review_fetch.save_public(PAPER, FORUM, _notes())
    _model(monkeypatch, "B")
    _run()
    assert _status()["state"] == "partial"
    (folder / "review-public.json").unlink()
    path = folder / "review-cache.json"
    cache = json.loads(path.read_text())
    # 老版 A 的中文仍有效，但缺逐条问题的定位，B 的意见只有原文。
    del cache["sources"]["A"]["issues"]
    reviews.write_json(path, cache)
    prior = store.get_review(PID)
    _model(monkeypatch, "A", "meta")
    _run()
    current = store.get_review(PID)
    assert current["meta"] == prior["meta"] == "实验结果好。"
    assert current["reviews"][0] == prior["reviews"][0]
    assert current["reviews"][1]["points"][0]["text"] == "使用哪些种子？"
    sources = reviews.originals(PID)["sources"]
    assert sources["A"] == cache["sources"]["A"]
    assert sources["B"]["points"]["Q1"]["note_id"] == "Breply"
    _model(monkeypatch)
    _run()
    assert _status()["state"] == "ready"
    ready = reviews.originals(PID)
    _model(monkeypatch, "A", "B", "meta")
    assert "保留" in _run()
    assert _status()["state"] == "ready" and reviews.originals(PID) == ready


@pytest.mark.parametrize("fault", ["stale", "forum", "private", "incomplete", "wrong_paper"])
def test_never_replay_unverified_archive(folder, monkeypatch, fault):
    review_fetch.save_public(PAPER, FORUM, _notes())
    _model(monkeypatch, "A", "B")
    _run()
    (folder / "review-public.json").unlink()
    path = folder / "review-cache.json"
    cache = json.loads(path.read_text())
    if fault == "stale":
        cache["fingerprint"] = "wrong"
    elif fault == "forum":
        store.upsert_paper({**PAPER, "openreview_forum": "Another"})
    elif fault == "private":
        cache["notes"][-1]["readers"] = ["committee"]
    elif fault == "incomplete":
        cache["notes"] = [n for n in cache["notes"] if n["id"] != "B"]
    else:
        cache["paper_id"] = "not-this-paper"
    reviews.write_json(path, cache)
    monkeypatch.setattr(review_extract, "extract", lambda *a: pytest.fail("不应重用来源不符的记录"))
    assert "保留" in _run()


def test_cross_reviewer_source_is_not_reused(folder, monkeypatch):
    review_fetch.save_public(PAPER, FORUM, _notes())
    _model(monkeypatch)
    _run()
    path = folder / "review-cache.json"
    cache = json.loads(path.read_text())
    cache["sources"]["A"]["points"]["Q1"]["note_id"] = "Breply"
    reviews.write_json(path, cache)
    assert _status()["state"] == "partial"
    assert set(reviews.originals(PID)["sources"]) == {"B"}
    _model(monkeypatch, "A")
    _run()
    assert reviews.originals(PID)["sources"]["A"]["points"]["Q1"]["note_id"] == "Areply"


def test_old_chinese_without_issue_links_is_ready_but_bad_reply_quote_is_not(folder, monkeypatch):
    review_fetch.save_public(PAPER, FORUM, _notes())
    _model(monkeypatch)
    _run()
    path = folder / "review-cache.json"
    cache = json.loads(path.read_text())
    source = cache["sources"]["A"]
    del source["issues"]
    reviews.write_json(path, cache)
    assert _status()["state"] == "ready"
    assert reviews.originals(PID)["sources"]["A"] == source
    source["points"]["Q1"]["quote"] = "This quote is not in the post."
    reviews.write_json(path, cache)
    assert _status()["state"] == "partial" and "A" not in reviews.originals(PID)["sources"]


def test_do_not_mix_sources_across_revisions(folder, monkeypatch):
    review_fetch.save_public(PAPER, FORUM, _notes())
    _model(monkeypatch, "B")
    _run()
    changed = _notes()
    next(n for n in changed if n["id"] == "A")["content"]["comment"]["value"] = "Which baselines?"
    review_fetch.save_public(PAPER, FORUM, changed)
    _model(monkeypatch, "A")
    _run()
    assert store.get_review(PID)["reviews"][0]["points"][0]["text"].endswith("Which baselines?")
    assert "issues" not in reviews.originals(PID)["sources"]["A"]
