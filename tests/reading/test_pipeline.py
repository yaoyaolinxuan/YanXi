import hashlib
import json
import sys
from threading import Event
from time import monotonic, sleep

import pymupdf
import pytest
from fastapi.testclient import TestClient

from backend.reading import components, glossary, pipeline, segment, store, summary, translate
from backend.reading.devserver import app

PAPER = "arxiv:2310.06625"
API = "/api/reading/papers"


def pdf_bytes(*texts):
    with pymupdf.open() as doc:
        for text in texts:
            page = doc.new_page()
            if text:
                page.insert_text((50, 50), text)
        return doc.tobytes()


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB", str(tmp_path / "app.db"))
    monkeypatch.setenv("READING_REVIEW_ONLINE", "0")
    monkeypatch.setenv("READING_REVIEW_INDEX", str(tmp_path / "empty-index.sqlite3"))
    for module in (store, summary, translate):
        monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(pipeline, "JOBS", {})
    store.init_db()
    store.import_seed()
    directory = summary.paper_dir(PAPER)
    directory.mkdir(parents=True)
    return directory


@pytest.fixture
def offline(monkeypatch):
    def group(prompt, schema, **kwargs):
        ids = [json.loads(line)["id"] for line in prompt.splitlines() if line.startswith('{"id": "r')]
        return {"groups": [{"kind": "text", "members": [i], "caption": []} for i in ids]}

    def translate_blocks(prompt, schema, **kwargs):
        data = json.loads(prompt.splitlines()[-1])
        return {"blocks": [{"id": b["id"], "zh": f"译文 {b['en']}", "notes": []}
                           for b in data["blocks"]]}

    def make_summary(prompt, schema):
        return {"items": [{"field": f, "text": "测试摘要", "sources": ["p1-b1"]} for f in summary.FIELDS]}

    def cards(prompt, schema):
        source = "p1-b1" if "[p1-b1]" in prompt else "p2-b1"
        return {"components": [{"id": name, "name": name, "canonical": name, "tags": ["研究设计"],
                                "sources": [source], **dict.fromkeys(components.CARD_FIELDS, "")}
                               for name in ("survey", "review")]}

    monkeypatch.setattr(segment, "call_json", group)
    monkeypatch.setattr(glossary, "call_json", lambda *args: {"terms": []})
    monkeypatch.setattr(translate, "call_json", translate_blocks)
    monkeypatch.setattr(summary, "call_json", make_summary)
    monkeypatch.setattr(components, "call_json", cards)


def test_first_page_is_published_before_other_pages(workspace, offline, monkeypatch):
    path = workspace / "paper.pdf"
    path.write_bytes(pdf_bytes("First page", "Page two", "Page three"))
    store.set_status(PAPER, "unread")
    cut, trans = segment.segment_page, translate.translate_page
    rendezvous = Event()
    page_two_started = Event()

    def cut_page(pdf_path, paper_id, n, **kwargs):
        if n > 1:
            first, = store.get_blocks(PAPER)
            assert (first["en"], first["zh"]) == ("First page", "")
            assert (store.ROOT / first["img"]).is_file()
            if n == 2:
                page_two_started.set()
                assert rendezvous.wait(5)
            else:
                assert page_two_started.wait(5)
                rendezvous.set()
        return cut(pdf_path, paper_id, n, **kwargs)

    def translate_page(n, *args):
        if n > 1:
            assert store.get_blocks(PAPER)[0]["zh"] == "译文 First page"
        return trans(n, *args)

    monkeypatch.setattr(segment, "segment_page", cut_page)
    monkeypatch.setattr(translate, "translate_page", translate_page)
    events = []
    result = pipeline.process_paper(PAPER, path, on_progress=events.append)
    assert result["finished"] and result["errors"] == []
    assert [e["done"] for e in events if e["stage"] == "segment"] == [0, 1, 2, 3]
    assert [e["done"] for e in events if e["stage"] == "translate"] == [0, 1, 2, 3]
    assert events[-1]["stage"] == "done"
    assert store.get_paper(PAPER)["status"] == "unread"
    assert store.get_blocks(PAPER) == json.loads((workspace / "blocks.json").read_text())
    assert len(store.get_summary(PAPER)["items"]) == 5
    assert len(store.list_components(PAPER)) == 2


def test_failures_are_local_and_later_stages_finish(workspace, offline, monkeypatch):
    path = workspace / "paper.pdf"
    path.write_bytes(pdf_bytes("One", "Two", "Three"))
    cut, trans = segment.segment_page, translate.translate_page

    def fail(*args, **kwargs):
        raise RuntimeError("模拟失败")

    def cut_page(pdf_path, paper_id, n, **kwargs):
        if n == 2:
            fail()
        return cut(pdf_path, paper_id, n, **kwargs)

    def translate_page(n, *args):
        if n == 1:
            fail()
        return trans(n, *args)

    monkeypatch.setattr(segment, "segment_page", cut_page)
    monkeypatch.setattr(glossary, "build_glossary", fail)
    monkeypatch.setattr(translate, "translate_page", translate_page)
    monkeypatch.setattr(summary, "summarize", fail)
    result = pipeline.process_paper(PAPER, path)
    assert result["finished"] and result["progress"]["stage"] == "done"
    assert len(result["errors"]) == 4
    assert [(b["page"], b["zh"]) for b in store.get_blocks(PAPER)] == [(1, ""), (3, "译文 Three")]
    assert len(store.list_components(PAPER)) == 2
    assert store.get_paper(PAPER)["status"] == "to_read"


def test_retry_recovers_from_model_failure_and_reuses_complete_pages(workspace, offline, monkeypatch):
    path = workspace / "paper.pdf"
    path.write_bytes(pdf_bytes("First", "Second"))
    group, trans = segment.call_json, translate.translate_page

    def unavailable(*args, **kwargs):
        raise segment.LLMError("未找到 Codex")

    monkeypatch.setattr(segment, "call_json", unavailable)
    first = pipeline.process_paper(PAPER, path, do_review=False)
    assert any("未找到 Codex" in error for error in first["errors"])
    assert json.loads((workspace / "seg/p1.json").read_text())["fallback"]
    cache = workspace / "tr/p2.json"
    result = json.loads(cache.read_text())
    result["blocks"][0]["zh"] = " "
    cache.write_text(json.dumps(result))
    translated = []

    def track(n, *args):
        translated.append(n)
        return trans(n, *args)

    monkeypatch.setattr(segment, "call_json", group)
    monkeypatch.setattr(translate, "translate_page", track)
    assert pipeline.process_paper(PAPER, path, do_review=False)["errors"] == []
    assert not json.loads((workspace / "seg/p1.json").read_text())["fallback"]
    assert translated == [2]
    assert [b["zh"] for b in store.get_blocks(PAPER)] == ["译文 First", "译文 Second"]


def test_body_range_and_partial_retry(workspace, offline):
    path = workspace / "paper.pdf"
    path.write_bytes(pdf_bytes("See references below.", "REFERENCES", "Appendix"))
    assert pipeline.selected_pages(path, "body") == [1, 2]
    assert pipeline.selected_pages(path, "2-3") == [2, 3]
    for pages in ("body", "3-3"):
        result = pipeline.process_paper(PAPER, path, pages, do_summary=False, do_components=False)
        assert result["errors"] == []
    assert [b["zh"] for b in store.get_blocks(PAPER)] == [
        "译文 See references below.", "译文 REFERENCES", "译文 Appendix"]
    assert store.get_summary(PAPER) is None
    assert store.list_components(PAPER) == []


def upload(client, data):
    return client.post(API, files={"file": ("上传论文.pdf", data, "application/pdf")})


def read_events(client, paper_id):
    response = client.get(f"{API}/{paper_id}/progress")
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text.count("event: done\n") == 1
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


def wait_done(client, paper_id):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        job = client.get(f"{API}/{paper_id}/job").json()
        if job["finished"]:
            assert job["errors"] == []
            return
        sleep(0.02)
    pytest.fail("后台任务没有按时结束")


def test_deferred_translation_on_mixed_page_and_partial_retry(workspace, offline, monkeypatch):
    path = workspace / "paper.pdf"
    with pymupdf.open() as pdf:
        for lines in (["Introduction"], ["Main experiment"],
                      ["Conclusion", "References", "[1] Paper cited.", "Appendix A Additional experiments",
                       "Extra experiment"], ["Results of the additional experiment."]):
            page = pdf.new_page()
            for index, line in enumerate(lines):
                page.insert_text((64, 100 + 50 * index), line)
        pdf.save(path)

    calls = []
    original = translate.translate_page
    entered, release = Event(), Event()

    def attempt(n, rows, *args):
        calls.append([b["id"] for b in rows])
        if n == 4 and not release.is_set():
            entered.set()
            assert release.wait(5)
            raise RuntimeError("模拟补译失败")
        return original(n, rows, *args)

    monkeypatch.setattr(translate, "translate_page", attempt)
    events = []
    result = pipeline.process_paper(PAPER, path, do_review=False, on_progress=events.append)
    assert result["errors"] == []
    assert sorted(calls) == [["p1-b1"], ["p2-b1"], ["p3-b1"]]
    assert {e["total"] for e in events if e["stage"] == "translate"} == {3}
    before = store.get_blocks(PAPER)
    assert len(before) == 8 and all(b["zh"] for b in before[:3])
    assert not any(b["zh"] for b in before[3:])
    saved_summary = store.get_summary(PAPER)
    qa_cache = workspace / store.qa_cache_filename()
    qa_cache.write_text("keep")
    refs = {"kind": "references", "start_id": "p3-b2", "end_id": "p3-b3"}
    extra = {"kind": "appendix", "start_id": "p3-b4", "end_id": "p4-b1"}
    url = f"{API}/{PAPER}"
    with TestClient(app) as client:
        def request(start):
            return client.post(url + "/translate-section", json={"start_id": start})

        initial = client.get(url).json()
        assert initial["deferred_sections"] == [refs, extra]
        scope = initial["translation_scope"]
        assert scope["total_pages"] == 4 and scope["body_pages"] == [1, 2, 3]
        assert scope["body_pending_pages"] == [] and scope["section_count"] == 2
        assert request("p3-b1").status_code == 409
        assert request("p3-b5").status_code == 409
        assert request("../path").status_code == 422
        calls.clear()
        try:
            assert request("p3-b4").status_code == 202
            assert entered.wait(5)
            assert request("p3-b2").status_code == 409
            job = client.get(url + "/job").json()
            assert job["section_start"] == "p3-b4" and job["progress"]["stage"] == "translate_section"
            assert job["progress"]["total"] == 2 and job["progress"]["done"] == 1
        finally:
            release.set()
        assert {e["stage"] for e in read_events(client, PAPER)} == {"translate_section", "error", "done"}
        assert "模拟补译失败" in client.get(url + "/job").json()["errors"][0]
        assert calls == [["p3-b4", "p3-b5"], ["p4-b1"]]
        assert client.get(url).json()["deferred_sections"] == [refs, extra]
        calls.clear()
        assert request("p3-b4").status_code == 202
        wait_done(client, PAPER)
        assert calls == [["p4-b1"]]
        assert request("p3-b4").status_code == 409
        assert client.get(url).json()["deferred_sections"] == [refs]
        assert store.get_blocks(PAPER)[:5] == before[:5]
        assert request("p3-b2").status_code == 202
        wait_done(client, PAPER)
        assert calls[-1] == ["p3-b2", "p3-b3"]
        assert client.get(url).json()["deferred_sections"] == []
        assert client.get(url).json()["translation_scope"] == scope
        assert store.get_summary(PAPER) == saved_summary and qa_cache.read_text() == "keep"
    after = store.get_blocks(PAPER)
    assert all(b["zh"] for b in after) and after[:3] == before[:3]
    assert json.loads((workspace / "blocks.json").read_text()) == after
    assert list(translate.read_page_cache(workspace / "tr/p3.json")) == [f"p3-b{i}" for i in range(1, 6)]
    calls.clear()
    assert not pipeline.process_paper(PAPER, path, do_review=False)["errors"]
    assert calls == [] and store.get_blocks(PAPER) == after


def test_sentence_split_by_figure_keeps_both_contexts_and_source_ids(workspace, offline, monkeypatch):
    # GELU, pp. 5–6. The figure comes first in the next page's reading order.
    def row(page, index, kind, en):
        return {"paper_id": PAPER, "id": f"p{page}-b{index}", "kind": kind, "page": page,
                "en": en, "zh": "", "notes": [], "bbox": [10, 80, 322, 114], "img": ""}

    left = row(5, 8, "text", "Recall that ReLU = max(x, 0) = x1(x > 0) (where")
    figure = row(6, 1, "figure", "Figure 7. Relative performance of the models.")
    right = row(6, 2, "text", "1 is the indicator function), while the GELU uses a CDF.")
    refs = row(7, 1, "title", "References")
    by_page = {5: [left], 6: [figure, right], 7: [refs]}
    body = {left["id"], figure["id"], right["id"]}
    initial = pipeline.translation_scope(pipeline._all_blocks(by_page), 10)
    assert initial["body_pending_pages"] == [5, 6]
    assert initial["continuations"] == [{"from_id": "p5-b8", "to_id": "p6-b2"}]
    prompts = []

    def call(prompt, schema, **kwargs):
        inputs = json.loads(prompt.splitlines()[-1])
        assert "References" not in json.dumps(inputs)
        prompts.append(inputs)
        return {"blocks": [dict(id=b["id"], zh="译文 " + b["id"], notes=[]) for b in inputs["blocks"]]}

    def emit(stage, done, total, message):
        assert stage != "error", message

    monkeypatch.setattr(translate, "call_json", call)
    pipeline._translate_pages(store.get_paper(PAPER), workspace, by_page, body, [], emit)
    assert [p["continuations"] for p in prompts] == [
        {"p5-b8": {"next": right["en"]}}, {"p6-b2": {"previous": left["en"]}}]
    rows = store.get_blocks(PAPER)
    assert [b["id"] for b in rows] == ["p5-b8", "p6-b1", "p6-b2", "p7-b1"]
    assert [b["zh"] for b in rows] == ["译文 p5-b8", "译文 p6-b1", "译文 p6-b2", ""]
    assert rows == json.loads((workspace / "blocks.json").read_text())
    for row in rows[:3]:
        cached = translate.read_page_cache(workspace / "tr" / f'p{row["page"]}.json')
        assert cached[row["id"]] == translate._translation_item(row)
    assert pipeline.translation_scope(rows, 10) == {**initial, "body_pending_pages": []}
    # A partial retry still needs the other half, but must not retranslate it.
    by_page[6][1]["zh"] = ""
    by_page[5][0]["zh"] = "已校对的左半句"
    pipeline._translate_pages(store.get_paper(PAPER), workspace, by_page, body, [], emit)
    assert len(prompts) == 3 and prompts[-1]["continuations"] == prompts[1]["continuations"]
    assert [b["id"] for b in prompts[-1]["blocks"]] == ["p6-b2"]
    assert store.get_blocks(PAPER)[0]["zh"] == "已校对的左半句"


def test_explicit_all_completes_partially_cached_page(workspace, offline):
    path = workspace / "paper.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((45, 90), "Main text")
        page = pdf.new_page()
        page.insert_text((45, 90), "Conclusion")
        page.insert_text((45, 160), "References")
        pdf.save(path)
    assert not pipeline.process_paper(PAPER, path, do_review=False)["errors"]
    assert [b["zh"] for b in store.get_blocks(PAPER)] == ["译文 Main text", "译文 Conclusion", ""]
    assert translate.translate_paper(workspace, pages=[2])[-1]["zh"] == "译文 References"
    assert not pipeline.process_paper(PAPER, path, pages="all", do_review=False)["errors"]
    assert all(b["zh"] for b in store.get_blocks(PAPER))


def test_upload_reuses_seed_and_running_job(workspace, offline, monkeypatch):
    store.set_status(PAPER, "deep_read")
    store.upsert_paper({**store.get_paper(PAPER), "is_classic": True})
    count = len(store.list_papers())
    pdf = pdf_bytes("arXiv:2310.06625v4")
    entered, release = Event(), Event()
    cut = segment.segment_page
    calls = []

    def hold(*args, **kwargs):
        calls.append(args[2])
        entered.set()
        assert release.wait(10)
        return cut(*args, **kwargs)

    monkeypatch.setattr(segment, "segment_page", hold)
    with TestClient(app) as client:
        try:
            response = upload(client, pdf)
            assert response.status_code == 200 and response.json() == {"paper_id": PAPER}
            assert entered.wait(5)
            snapshot = client.get(f"{API}/{PAPER}/job").json()
            assert not snapshot["finished"] and snapshot["started_at"]
            assert snapshot["progress"] == {
                "stage": "segment", "done": 0, "total": 1, "message": "切块开始"}
            assert upload(client, pdf).json() == response.json()
            assert upload(client, pdf_bytes("arXiv:2310.06625v5")).status_code == 409
            assert (workspace / "paper.pdf").read_bytes() == pdf
        finally:
            release.set()
            wait_done(client, PAPER)
        events = read_events(client, PAPER)
        assert events[-1]["stage"] == "done"
        assert any(e["stage"] == "translate" and e["done"] == 1 for e in events)
        assert calls == [1]
        assert len(store.list_papers()) == count
        paper = store.get_paper(PAPER)
        assert paper["status"] == "deep_read" and paper["is_classic"]
        updated = pdf_bytes("arXiv:2310.06625v5 updated")
        assert upload(client, updated).json() == {"paper_id": PAPER}
        wait_done(client, PAPER)
        assert store.get_blocks(PAPER)[0]["zh"] == "译文 arXiv:2310.06625v5 updated"


def test_scanned_pdf_and_no_job(workspace):
    with TestClient(app) as client:
        response = upload(client, pdf_bytes("", ""))
        assert response.status_code == 400
        assert response.json()["detail"] == "暂不支持扫描版 PDF"
        event, = read_events(client, "local:missing")
        assert event["stage"] == "done"


def test_blank_cover_with_text_inside_uses_local_hash(workspace, offline):
    pdf = pdf_bytes("", "arXiv:2310.06625v4")
    local = "local:" + hashlib.sha1(pdf).hexdigest()[:10]
    with TestClient(app) as client:
        assert upload(client, pdf).json() == {"paper_id": local}
        wait_done(client, local)
        assert store.get_paper(local)["status"] == "to_read"
        assert (summary.paper_dir(local) / "paper.pdf").read_bytes() == pdf

def test_cli_respects_multiple_papers_and_page_range(workspace, offline, monkeypatch, capsys):
    papers = [PAPER, "arxiv:2211.14730"]
    for paper_id in papers:
        directory = summary.paper_dir(paper_id)
        directory.mkdir(exist_ok=True)
        (directory / "paper.pdf").write_bytes(pdf_bytes("First", "References", "Appendix"))
    monkeypatch.setattr(sys, "argv", ["pipeline", *papers, "--pages", "body", "--no-summary", "--no-components"])
    assert pipeline.main() == 0
    output = capsys.readouterr().out
    for paper_id in papers:
        assert len(store.get_blocks(paper_id)) == 2
        assert f"{paper_id} 耗时" in output


def test_upload_generates_review_then_reuses_it_and_allows_independent_retry(workspace, offline, monkeypatch):
    from backend.reading import review_archive, review_extract

    paper_id = "arxiv:2211.14730"
    title = store.get_paper(paper_id)["title"]
    before = store.get_paper(paper_id)["status"]
    forum = "Forum123"
    thread = {"forum": forum, "readers": ["everyone"], "cdate": 100, "id": "request",
              "_kind": "Official_Review", "replyto": forum, "signatures": ["Venue/Reviewer_A"],
              "content": {"weaknesses": "Explain the baseline settings.", "rating": "6: accept"}}
    reply = {**thread, "_kind": "Official_Comment", "id": "answer", "replyto": "request",
             "signatures": ["Venue/Authors"], "content": {"comment": "See Table 3 for the settings."}}
    seen = []

    def lookup(titles, known_id):
        assert title in titles and known_id in (None, forum)
        seen.append(known_id)
        return forum, [thread, reply]

    def model(prompt, schema, **kwargs):
        return {"points": [{"type": "W", "text": "请补充基线设置。", "review_id": "request",
                            "issue_quote": "Explain the baseline", "note_id": "answer",
                            "quote": "See Table 3", "response": "设置见表 3。"}]}

    monkeypatch.setattr(review_archive, "lookup", lookup)
    monkeypatch.setattr(review_extract, "call_json", model)
    path = API + "/" + paper_id
    pdf = pdf_bytes("arXiv:2211.14730v1")
    with TestClient(app) as client:
        assert client.get(path + "/review/originals").status_code == 404
        for _ in range(2):
            assert upload(client, pdf).json()["paper_id"] == paper_id
            wait_done(client, paper_id)
            events = read_events(client, paper_id)
            assert events[-2]["stage"] == "review" and events[-2]["done"] == 2
        assert seen == [None]
        data = client.get(path).json()
        assert data["review_status"]["state"] == "ready" and data["review_status"]["has_originals"]
        assert data["paper"]["openreview_forum"] == forum and data["paper"]["status"] == before
        assert data["review"]["reviews"][0]["points"][0]["response"] == "设置见表 3。"
        original = client.get(path + "/review/originals").json()
        assert original["sources"]["A"]["points"]["W1"]["note_id"] == "answer"
        store.import_seed()
        assert store.get_paper(paper_id)["openreview_forum"] == forum

        entered, release = Event(), Event()

        def retry(titles, known_id):
            entered.set()
            assert release.wait(5)
            return lookup(titles, known_id)

        monkeypatch.setattr(review_archive, "lookup", retry)
        try:
            assert client.post(path + "/review").status_code == 202
            assert entered.wait(5)
            assert client.post(path + "/review").status_code == 409
            assert client.get(path).json()["review_status"]["state"] == "running"
        finally:
            release.set()
            wait_done(client, paper_id)
        assert seen == [None, forum]
        assert {event["stage"] for event in read_events(client, paper_id)} == {"review", "done"}
        assert client.get(path).json() == data
        assert client.get(API + "/" + PAPER + "/review/originals").status_code == 404
        # 共享表被独立更新时不能沿用旧帖的出处。
        store.set_review(paper_id, {**data["review"], "meta": "另一个版本"})
        assert client.get(path + "/review/originals").status_code == 404


def test_review_absence_or_failure_does_not_break_reading(workspace, offline, monkeypatch):
    from backend.reading import review_fetch

    with TestClient(app) as client:
        pdf = pdf_bytes("Standalone manuscript")
        paper_id = upload(client, pdf).json()["paper_id"]
        wait_done(client, paper_id)
        path = API + "/" + paper_id
        data = client.get(path).json()
        assert data["review_status"]["state"] == "unavailable"
        assert data["blocks"] and data["summary"] and data["components"]
        assert data["review"] is None and data["paper"]["status"] == "to_read"

        def fail(*args):
            raise RuntimeError("private error text")

        monkeypatch.setattr(review_fetch, "fetch", fail)
        assert client.post(path + "/review").status_code == 202
        wait_done(client, paper_id)
        result = client.get(path).json()
        assert result["review_status"]["state"] == "error"
        assert "private error" not in result["review_status"]["message"]
        assert result["blocks"] == data["blocks"]
        assert client.post(API + "/local:missing/review").status_code == 404


def test_conclusion_and_postscript_request_payloads_and_manual_notes(workspace, offline, monkeypatch):
    path = workspace / "paper.pdf"
    with pymupdf.open() as pdf:
        for lines in (["Introduction", "6 Conclusions and Future Work", "6.1 Scope", "Our closing thought"],
                      ["continues here.", "7 Ethics Statement", "SECRET-ONE", "8 Funding", "SECRET-TWO"],
                      ["SECRET-THREE", "References", "[1] SECRET-REF"]):
            page = pdf.new_page()
            for i, line in enumerate(lines):
                page.insert_text((64, 100 + 50 * i), line)
        pdf.save(path)
    original = segment.segment_page

    def grouped(*args, **kwargs):
        rows = original(*args, **kwargs)
        for b in rows:
            if b["en"][0].isdigit() or b["en"] == "References":
                b["kind"] = "title"
        return rows

    monkeypatch.setattr(segment, "segment_page", grouped)
    prompts, terms = [], []

    def translated(prompt, schema, **kwargs):
        payload = json.loads(prompt.splitlines()[-1])
        prompts.append(payload)
        return {"blocks": [{"id": b["id"], "zh": "译文", "notes": []} for b in payload["blocks"]]}

    monkeypatch.setattr(translate, "call_json", translated)
    monkeypatch.setattr(glossary, "call_json", lambda prompt, schema: terms.append(prompt) or {"terms": []})
    assert not pipeline.process_paper(PAPER, path, do_review=False)["errors"]
    assert "SECRET" not in json.dumps([prompts, terms])
    assert [b["id"] for p in prompts for b in p["blocks"]] == ["p1-b1", "p1-b2", "p1-b3", "p1-b4", "p2-b1"]
    rows = store.get_blocks(PAPER)
    rows[7]["zh"] = "人工标题"
    rows[8]["notes"] = [{"type": "key", "title": "我写的", "body": "请保留"}]
    store.replace_blocks(PAPER, rows)
    prompts.clear()
    result = pipeline.process_paper(PAPER, None, section_start="p2-b4")
    assert not result["errors"]
    assert [b["id"] for p in prompts for b in p["blocks"]] == ["p2-b5", "p3-b1"]
    assert not any(x in json.dumps(prompts) for x in ("SECRET-ONE", "SECRET-REF"))
    after = store.get_blocks(PAPER)
    assert after[7]["zh"] == "人工标题" and after[8]["notes"] == rows[8]["notes"]
    assert after[6]["zh"] == after[-1]["zh"] == ""
