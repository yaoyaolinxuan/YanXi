"""Document and job boundaries in the integrated reading service. No external model."""
from io import BytesIO
import json
from threading import Event, Thread
from types import SimpleNamespace
from urllib.parse import quote

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pymupdf
import pytest

from backend.library import init_catalog, paper_store, server
from backend.reading import components, glossary, pipeline, qa, reviews, router, segment, store, summary, team, translate


def pdf(version="v1", arxiv=""):
    with pymupdf.open() as doc:
        first = doc.new_page()
        first.insert_text((55, 82), f"arXiv:{arxiv} [cs.LG] {version}" if arxiv else f"Test article {version}")
        first.insert_text((55, 161), "A stable original sentence.")
        other = doc.new_page()
        for index, line in enumerate(("6 Conclusion", "A final result.", "7 Funding", "The last disclosure.")):
            other.insert_text((55, 82 + index * 81), line)
        return doc.tobytes()


def add(version="v1", arxiv=""):
    return team.import_pdf(SimpleNamespace(filename="source.pdf", file=BytesIO(pdf(version, arxiv))))


def url(pid):
    return "/api/reading/papers/" + quote(pid, safe="")


def wait_job(pid, *, failed=False):
    pipeline.JOBS[pid]["thread"].join(timeout=10)
    result = pipeline.job_snapshot(pid)
    assert result["finished"] and bool(result["errors"]) == failed, result
    return result


def run(client, pid, mode=None, **kwargs):
    payload = {} if mode is None else {"json": {"mode":mode}}
    res = client.post(url(pid) + "/prepare", **payload)
    assert res.status_code == 200, res.text
    if pid in pipeline.JOBS:
        return wait_job(pid, **kwargs)


@pytest.fixture
def offline(tmp_path, monkeypatch):
    db = tmp_path / "work.sqlite3"
    server.initialize_workspace(db)
    team.init_team(db)
    trace = []
    original = segment.segment_page

    def cut(path, pid, n, **kwargs):
        trace.append("segment")
        rows = original(path, pid, n, no_llm=True)
        for b in rows:
            if b["en"] in {"6 Conclusion", "7 Funding"}:
                b["kind"] = "title"
        return rows

    def summarize(prompt, schema):
        trace.append("summary")
        assert "A stable original sentence." in prompt and "翻译结果" not in prompt and "last disclosure" not in prompt
        return {"items":[{"field":f,"text":"来自原文的摘要","sources":["p1-b2"]} for f in summary.FIELDS]}

    def translate_json(prompt, schema, **kwargs):
        trace.append("translate")
        payload = json.loads(prompt.splitlines()[-1])
        assert not any("last disclosure" in b["en"] for b in payload["blocks"])
        return {"blocks":[{"id":b["id"], "zh":"翻译结果","notes":[]} for b in payload["blocks"]]}

    monkeypatch.setattr(segment, "segment_page", cut)
    monkeypatch.setattr(glossary, "call_json", lambda *a: trace.append("glossary") or {"terms":[]})
    monkeypatch.setattr(translate, "call_json", translate_json)
    monkeypatch.setattr(summary, "call_json", summarize)
    monkeypatch.setattr(reviews, "run", lambda *a, **kw: trace.append("review") or "离线审稿")
    monkeypatch.setattr(components, "extract", lambda *a: trace.append("components"))
    api = FastAPI()
    api.include_router(router.router)
    try:
        with TestClient(api) as client:
            yield client, trace
    finally:
        team.close_team()


@pytest.mark.parametrize("order", [("summary", "translate"), ("translate", "summary")])
def test_independent_stages_share_segmentation_and_keep_user_work(offline, order):
    client, trace = offline
    pid = add()
    assert client.post(url(pid) + "/status", json={"status": "skimmed"}).is_success
    expected = {"summary":["summary"], "translate":["glossary", "translate", "translate"]}
    first, second = order
    job = run(client, pid, first)
    assert job["mode"] == first
    assert init_catalog.get_paper(team.db_path, pid)["status"] == "skimmed"
    assert trace == ["segment", "segment"] + expected[first]
    directory = summary.paper_dir(pid)
    assert not (directory / "processed-document").exists()
    if first == "summary":
        assert not any(b["zh"] for b in store.get_blocks(pid))
        assert not (directory / "glossary.json").exists()
    else:
        assert not store.get_summary(pid)
    # Preserve a local correction even if the mirrored blocks.json has not been updated.
    blocks = store.get_blocks(pid)
    blocks[0].update(zh="人工校订", notes=[{"type":"key","title":"自记","body":"继续阅读"}])
    store.replace_blocks(pid, blocks)
    saved = store.get_summary(pid)
    clip = store.add_material(pid, blocks[0]["id"], ["保留"], "摘录")
    qa = directory / store.qa_cache_filename()
    qa.write_text('{"keep":true}')
    trace.clear()
    run(client, pid, second)
    assert trace == expected[second]
    assert init_catalog.get_paper(team.db_path, pid)["status"] == "skimmed"
    assert not (directory / "processed-document").exists()
    if saved:
        assert store.get_summary(pid) == saved
    assert store.get_blocks(pid)[0] == blocks[0]
    assert store.add_material(pid, blocks[0]["id"], [], "")["id"] == clip["id"]
    assert qa.read_text() == '{"keep":true}'
    assert client.get(url(pid)).json()["stages"] == {"summary":True, "translate":True, "full":False}
    trace.clear()
    for mode in order:
        run(client, pid, mode)
    assert trace == []
    run(client, pid, "full")
    assert trace == ["review"]
    assert init_catalog.get_paper(team.db_path, pid)["status"] == "skimmed"
    assert (directory / "processed-document").read_text() == (directory / "document-id").read_text()
    run(client, pid)
    assert trace == ["review"]
    assert qa.read_text() == '{"keep":true}' and store.get_blocks(pid)[0] == blocks[0]


def test_default_full_and_replaced_pdf_do_not_cross_versions(offline):
    client, trace = offline
    pid = add(arxiv="2205.13504")
    run(client, pid)
    assert trace == ["segment","segment","glossary","translate","translate","summary","review"]
    assert init_catalog.get_paper(team.db_path, pid)["status"] == "to_read"
    directory = summary.paper_dir(pid)
    old_scope = client.get(url(pid)).json()["reading_scope"]
    qa = directory / store.qa_cache_filename()
    qa.write_text('{"first":true}')
    assert add("v2", "2205.13504") == pid
    before = client.get(url(pid)).json()
    assert before["summary"] is None and not before["blocks"]
    trace.clear()
    run(client, pid, "summary")
    assert trace == ["segment","segment","summary"]
    assert "v2" in store.get_blocks(pid)[0]["en"]
    assert not qa.exists() and not any(b["zh"] for b in store.get_blocks(pid))
    assert client.get(url(pid)).json()["reading_scope"] != old_scope
    assert any(p.read_text() == '{"first":true}' for p in (store.ROOT / "versions").rglob(qa.name))


def test_legacy_processed_marker_does_not_block_missing_stages(offline):
    client, trace = offline
    pid = add()
    run(client, pid, "summary")
    directory = summary.paper_dir(pid)
    team.mark_complete(directory / "paper.pdf")
    assert not client.get(url(pid)).json()["stages"]["full"]
    (directory / "summary.json").unlink()
    with store._connection() as db:
        db.execute("DELETE FROM summaries WHERE paper_id=?", (pid,))
    trace.clear()
    run(client, pid, "translate")
    assert trace == ["glossary", "translate", "translate"]
    run(client, pid, "summary")
    assert trace[-1] == "summary" and trace.count("segment") == 0


def test_busy_identical_and_conflicting_requests(offline, monkeypatch):
    client, trace = offline
    pid = add()
    entered, release = Event(), Event()
    original = summary.summarize

    def hold(*args):
        entered.set()
        assert release.wait(10)
        return original(*args)

    monkeypatch.setattr(summary, "summarize", hold)
    try:
        assert client.post(url(pid) + "/prepare", json={"mode":"summary"}).is_success
        assert entered.wait(5)
        assert client.get(url(pid) + "/job").json()["mode"] == "summary"
        assert client.post(url(pid) + "/prepare", json={"mode":"summary"}).is_success
        assert client.post(url(pid) + "/prepare", json={"mode":"translate"}).status_code == 409
        assert client.post(url(pid) + "/prepare", json={"mode":"arbitrary"}).status_code == 422
        assert client.post(url(pid) + "/translate-section", json={"start_id":"p2-b3"}).status_code == 409
    finally:
        release.set()
    wait_job(pid)
    assert trace == ["segment","segment","summary"]


def test_replacing_pdf_hides_old_job_but_preserves_worker_lock(offline, monkeypatch):
    client, _ = offline
    pid = add(arxiv="2401.99991")
    path = url(pid)
    assert client.post(path + "/status", json={"status": "skimmed"}).is_success
    idle = client.get(path + "/job").json()
    events = client.get(path + "/progress").text
    entered, release = Event(), Event()

    def hold(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        raise RuntimeError("v1 error")

    with monkeypatch.context() as m:
        m.setattr(pipeline, "_process", hold)
        try:
            assert client.post(path + "/prepare", json={"mode": "summary"}).is_success
            assert entered.wait(5)
            assert not client.get(path + "/job").json()["finished"]
            assert add("v2", "2401.99991") == pid
            assert client.get(path + "/job").json() == idle
            assert client.get(path + "/progress").text == events
            assert client.post(path + "/prepare", json={"mode": "summary"}).status_code == 409
        finally:
            release.set()
            wait_job(pid, failed=True)
    assert client.get(path + "/job").json() == idle
    assert client.get(path + "/progress").text == events
    assert not any(client.get(path).json()["stages"].values())
    run(client, pid, "summary")
    assert client.get(path + "/job").json()["mode"] == "summary"
    assert client.get(path).json()["paper"]["status"] == "skimmed"
    assert "v2" in store.get_blocks(pid)[0]["en"]


def test_partial_translation_retries_only_missing_and_preserves_summary(offline, monkeypatch):
    client, trace = offline
    pid = add()
    run(client, pid, "summary")
    original_summary = store.get_summary(pid)
    original = translate.translate_page
    pages = []

    def fail(n, *args):
        pages.append(n)
        if n == 2 and pages.count(2) == 1:
            raise RuntimeError("模拟翻译失败")
        return original(n, *args)

    monkeypatch.setattr(translate, "translate_page", fail)
    trace.clear()
    run(client, pid, "translate", failed=True)
    assert not client.get(url(pid)).json()["stages"]["translate"]
    run(client, pid, "translate")
    assert pages == [1,2,2]
    assert trace == ["glossary","translate","translate"]
    assert original_summary == store.get_summary(pid)
    assert client.get(url(pid)).json()["stages"]["translate"]


def test_failed_summary_retry_and_missing_page_recovery(offline, monkeypatch):
    client, trace = offline
    pid = add()
    original = segment.segment_page

    def partial(path, paper, page, **kwargs):
        if page == 2:
            raise RuntimeError("切块失败")
        return original(path, paper, page, **kwargs)

    monkeypatch.setattr(segment, "segment_page", partial)
    run(client, pid, "summary", failed=True)
    assert store.get_summary(pid) is None and trace == ["segment"]
    monkeypatch.setattr(segment, "segment_page", original)
    run(client, pid, "translate")
    assert trace == ["segment","segment","glossary","translate","translate"]
    before = store.get_blocks(pid)
    with monkeypatch.context() as m:
        m.setattr(summary, "call_json", lambda *a: (_ for _ in ()).throw(RuntimeError("模拟摘要失败")))
        run(client, pid, "summary", failed=True)
    assert "模拟摘要失败" in client.get(url(pid) + "/job").json()["errors"][0]
    assert "模拟摘要失败" in client.get(url(pid) + "/progress").text
    run(client, pid, "summary")
    assert not client.get(url(pid) + "/job").json()["errors"]
    assert "模拟摘要失败" not in client.get(url(pid) + "/progress").text
    assert trace[-1] == "summary" and before == store.get_blocks(pid)


@pytest.mark.parametrize("pid", ["openreview:TestForum", "arxiv:hep-th/9901001", "doi:10.1234/example.test"])
def test_catalog_ids_and_trash(offline, pid):
    client, trace = offline
    init_catalog.upsert_paper(team.db_path, {"id":pid, "short_name":"Old", "title":"Legacy paper", "year":1999, "venue":"arXiv"})
    task = paper_store.enqueue_import(team.db_path, pdf(), filename="legacy.pdf", paper_id=pid)
    from backend.shared import jobs
    from time import monotonic, sleep
    end = monotonic()+10
    while task["status"] in ("running","queued") and monotonic() < end:
        sleep(.02)
        task = jobs.get_task(team.db_path, task["id"])
    assert task["status"] == "succeeded", task
    run(client, pid, "summary")
    detail = client.get(url(pid)).json()
    assert detail["summary"]["items"] and "/" not in summary.paper_dir(pid).name
    assert detail["blocks"][0]["img"].split("/")[2] == summary.paper_dir(pid).name
    assert client.get(url(pid) + "/review/preview").status_code == 200
    init_catalog.set_trashed(team.db_path, pid, True)
    assert client.post(url(pid) + "/prepare", json={"mode":"translate"}).status_code == 409
    assert trace == ["segment","segment","summary"]


def test_old_glossary_does_not_expose_deferred_text(offline, monkeypatch):
    client, trace = offline
    pid = add()
    run(client, pid, "summary")
    cache = summary.paper_dir(pid) / "glossary.json"
    terms = [{"en":"The last disclosure.","zh":"末条声明","note":"保留"},
             {"en":"stable","zh":"稳定","note":""}]
    cache.write_text(json.dumps(terms))
    requests = []
    original = translate.call_json

    def logged(prompt, *args, **kwargs):
        requests.append(json.loads(prompt.splitlines()[-1]))
        return original(prompt, *args, **kwargs)

    monkeypatch.setattr(translate, "call_json", logged)
    run(client, pid, "translate")
    assert len(requests) == 2 and "The last disclosure." not in json.dumps(requests)
    assert terms[1] in requests[0]["glossary"]
    assert json.loads(cache.read_text()) == terms


@pytest.mark.parametrize("remove_paper", [True, False])
def test_rebuild_index_from_same_edition_files(offline, remove_paper):
    client, trace = offline
    pid = add()
    run(client, pid, "translate")
    old = store.get_blocks(pid)
    with store._connection() as db:
        db.execute("DELETE FROM blocks WHERE paper_id=?", (pid,))
        db.execute("DELETE FROM reading_shared_ids WHERE paper_id=?", (pid,))
        if remove_paper:
            db.execute("DELETE FROM papers WHERE id=?", (pid,))
    trace.clear()
    run(client, pid, "summary")
    data = client.get(url(pid)).json()
    assert trace == ["summary"] and old == store.get_blocks(pid)
    assert data["stages"]["summary"] and data["stages"]["translate"]


def test_same_edition_local_translation_fills_only_empty_matching_rows(offline, monkeypatch):
    client, trace = offline
    pid = add()
    run(client, pid, "summary")
    root = summary.paper_dir(pid)
    existing = store.get_blocks(pid)
    existing[0].update(zh="库内校对", notes=[{"type":"key", "title":"自记", "body":"留存"}])
    store.replace_blocks(pid, existing)

    def legacy(n, blocks, *args):
        return {"blocks":[{"id":b["id"], "zh":"文件译文",
                           "notes":[{"type":"key","title":"既有","body":"人工校订"}]} for b in blocks]}

    with monkeypatch.context() as m:
        m.setattr(translate, "translate_page", legacy)
        translate.translate_paper(root, pages=[1])
    trace.clear()
    run(client, pid, "translate")
    restored = store.get_blocks(pid)
    assert trace == ["translate"]
    assert restored[0] == existing[0] and restored[1]["zh"] == "文件译文" and restored[1]["notes"]
    assert translate.read_page_cache(root / "tr/p1.json")["p1-b2"]["zh"] == "文件译文"


def test_unknown_legacy_edition_archived_even_without_cached_pdf_or_marker(offline):
    client, trace = offline
    pid = add(arxiv="2205.13504")
    run(client, pid, "summary")
    root = summary.paper_dir(pid)
    (root / "document-id").unlink()
    (root / "paper.pdf").unlink()
    assert add("v2", "2205.13504") == pid
    trace.clear()
    run(client, pid, "summary")
    assert trace == ["segment","segment","summary"]
    assert "v2" in client.get(url(pid)).json()["blocks"][0]["en"]
    assert any("v1" in p.read_text() for p in (store.ROOT / "versions").rglob("reading-records.json"))


def test_stale_question_cannot_populate_another_edition(offline, monkeypatch):
    client, trace = offline
    pid = add(arxiv="2205.13504")
    run(client, pid, "summary")
    team.models = SimpleNamespace(settings=lambda: {"revision":1, "effective":{"reading":"offline"}})
    ready, release = Event(), Event()

    def delayed(blocks, question, *, model=None):
        ready.set()
        assert release.wait(8)
        return {"answer":blocks[0]["en"], "sources":["p1-b1"]}

    monkeypatch.setattr(qa, "_answer", delayed)
    responses = []
    worker = Thread(target=lambda: responses.append(client.post(url(pid) + "/qa", json={"question":"question"})))
    worker.start()
    try:
        assert ready.wait(4)
        assert add("v2", "2205.13504") == pid
        run(client, pid, "summary")
    finally:
        release.set()
        worker.join(timeout=4)
    assert responses[0].status_code == 409
    assert "v2" in qa.answer(pid, "question")["answer"]


def test_damaged_local_copy_recovers_without_losing_same_edition(offline):
    client, trace = offline
    pid = add()
    run(client, pid, "translate")
    root = summary.paper_dir(pid)
    before = store.get_blocks(pid)
    (root / "paper.pdf").write_bytes(b"damaged")
    assert client.get(url(pid)).json()["blocks"]
    trace.clear()
    run(client, pid, "summary")
    assert team.source_token(root / "paper.pdf") == (root / "document-id").read_text()
    assert trace == ["summary"] and before == store.get_blocks(pid)


def test_recover_confirmed_summary_and_reject_unknown_sources(offline):
    client, trace = offline
    pid = add()
    run(client, pid, "summary")
    path = summary.paper_dir(pid) / "summary.json"
    saved = json.loads(path.read_text())
    saved["items"][0]["text"] = "人工摘要"
    for source in ["p1-b2", "p1-b999"]:
        saved["items"][0]["sources"] = [source]
        path.write_text(json.dumps(saved))
        with store._connection() as db:
            db.execute("DELETE FROM summaries WHERE paper_id=?", (pid,))
        trace.clear()
        run(client, pid, "summary")
        if source == "p1-b2":
            assert not trace and store.get_summary(pid) == saved
        else:
            assert trace == ["summary"] and store.get_summary(pid) != saved
            assert any(json.loads(p.read_text()) == saved for p in path.parent.glob("summary.unverified-*.json"))


def test_same_id_with_different_source_never_reuses_local_translation(offline):
    client, trace = offline
    pid = add()
    run(client, pid, "summary")
    root = summary.paper_dir(pid)
    blocks = store.get_blocks(pid)
    blocks[1].update(en="An unrelated passage.", zh="错误的旧译文")
    glossary.write_json(root / "blocks.json", blocks)
    (root / "tr").mkdir(exist_ok=True)
    glossary.write_json(root / "tr/p1.json", {"blocks":[translate._translation_item(blocks[1])]})
    run(client, pid, "translate")
    assert store.get_blocks(pid)[1]["zh"] == "翻译结果"


@pytest.mark.parametrize("first",["summary","translate"])
def test_partial_same_page_recovered_before_rewriting_or_marking_complete(offline, first):
    client, trace = offline
    pid = add()
    run(client,pid,first)
    root = summary.paper_dir(pid)
    rows = store.get_blocks(pid)
    rows[1].update(zh="文件中保留的手工译文", notes=[{"type":"key","title":"核对","body":"手工校订"}])
    glossary.write_json(root / "blocks.json", rows)
    with store._connection() as db:
        db.execute("DELETE FROM blocks WHERE paper_id=? AND id='p1-b2'",(pid,))
    assert not client.get(url(pid)).json()["stages"]["translate"]
    trace.clear()
    run(client,pid,"translate")
    assert store.get_blocks(pid)[1] == rows[1]
    assert client.get(url(pid)).json()["stages"]["translate"]
    assert "segment" not in trace
    if first == "translate":
        assert not trace


@pytest.mark.parametrize("index_state",["missing","broken","partial"])
def test_orphan_translation_retained_before_page_rewrite(offline,index_state):
    client, trace = offline
    pid = add()
    run(client,pid,"summary")
    root = summary.paper_dir(pid)
    index = root / "blocks.json"
    cache = root / "tr/p1.json"
    cache.parent.mkdir(exist_ok=True)
    orphan = {"blocks":[{"id":"p1-b2","zh":"待核验旧校订","notes":[]}]}
    glossary.write_json(cache,orphan)
    if index_state == "missing":
        index.unlink()
    elif index_state == "broken":
        index.write_text("{invalid")
    else:
        glossary.write_json(index,store.get_blocks(pid)[2:])
    run(client,pid,"translate")
    assert store.get_blocks(pid)[1]["zh"] == "翻译结果"
    assert any(json.loads(p.read_text()) == orphan for p in cache.parent.glob("p1.unverified-*.json"))


def test_missing_block_is_not_injected_from_incompatible_grouping(offline):
    client, trace = offline
    pid = add()
    run(client,pid,"summary")
    root = summary.paper_dir(pid)
    rows = store.get_blocks(pid)
    rows[0]["en"] = "Different original text."
    rows[1]["zh"] = "待核验"
    glossary.write_json(root / "blocks.json", rows)
    with store._connection() as db:
        db.execute("DELETE FROM blocks WHERE paper_id=? AND id='p1-b2'",(pid,))
    run(client,pid,"translate")
    assert not any(b["zh"]=="待核验" or b["en"]==rows[0]["en"] for b in store.get_blocks(pid))
    assert any(json.loads(p.read_text())==rows for p in root.glob("blocks.unverified-*.json"))


def test_summary_keeps_verified_translations_even_if_block_mirror_was_removed(offline):
    client, trace = offline
    pid = add()
    run(client,pid,"translate")
    root = summary.paper_dir(pid)
    (root / "blocks.json").unlink()
    pages = {p:p.read_bytes() for p in (root/"tr").glob("p*.json")}
    trace.clear()
    run(client,pid,"summary")
    assert trace == ["summary"] and pages
    assert all(p.is_file() and p.read_bytes() == content for p,content in pages.items())


def test_conflicting_manual_file_and_index_are_both_preserved(offline):
    client, trace = offline
    pid = add()
    run(client,pid,"summary")
    root = summary.paper_dir(pid)
    rows = store.get_blocks(pid)
    rows[0]["zh"] = "库内人工译文"
    store.replace_blocks(pid,rows)
    rows[0]["zh"] = "另一份人工校订"
    glossary.write_json(root / "blocks.json", rows)
    cache = root / "tr/p1.json"
    cache.parent.mkdir(exist_ok=True)
    extra = {"blocks":[{"id":"p1-b1","zh":"历史译文","notes":[]}]}
    glossary.write_json(cache,extra)
    run(client,pid,"translate")
    assert store.get_blocks(pid)[0]["zh"] == "库内人工译文"
    assert any(json.loads(p.read_text())==rows for p in root.glob("blocks.unverified-*.json"))
    assert any(json.loads(p.read_text())==extra for p in cache.parent.glob("p1.unverified-*.json"))


def test_component_queue_after_full_and_historical_batch(offline, monkeypatch):
    from backend.reading import component_jobs
    from backend.library import components as library

    client, trace = offline
    endpoint = "/api/reading/component-jobs"
    first, second = add("one"), add("two")
    payload = {"paper_ids": [first, second, first]}
    run(client, first, "summary")
    run(client, first, "translate")
    assert client.get(url(first)).json()["stages"]["full"] is False
    queue = team.extractions = component_jobs.ExtractionQueue(team.db_path)
    assert client.post(endpoint, json=payload).json()["queued"] == 0
    calls = []

    def model(prompt, schema):
        calls.append(prompt)
        return {"components": [dict(id=name, name=name, canonical=name, tags=["分析方法"],
                                    sources=["p1-b2"], **dict.fromkeys(components.CARD_FIELDS, "说明"))
                               for name in ("alpha", "beta")]}

    monkeypatch.setattr(components, "call_json", model)
    run(client, first, "full")
    queue.pool.submit(lambda: None).result(timeout=10)
    rows = client.get(endpoint).json()
    assert len(rows) == 1 and rows[0]["status"] == "done", rows
    cards = library.search(team.db_path, paper_id=first)
    assert len(cards) == 2 and cards[0]["source_refs"][0]["page"] == 1
    assert "stable original" in cards[0]["source_refs"][0]["excerpt"]
    assert client.post(endpoint, json=payload).json()["queued"] == 0
    assert len(calls) == 1

    team.extractions = None
    run(client, second, "full")
    team.extractions = queue
    monkeypatch.setattr(components, "call_json", lambda *a: {"components":[]})
    assert client.post(endpoint, json=payload).json()["queued"] == 1
    queue.pool.submit(lambda: None).result(timeout=10)
    assert any(r["status"] == "failed" for r in client.get(endpoint).json())
    assert not library.search(team.db_path, paper_id=second)
    monkeypatch.setattr(components, "call_json", model)
    assert client.post(endpoint, json=payload).json()["queued"] == 1
    queue.pool.submit(lambda: None).result(timeout=10)
    assert all(r["status"] == "done" for r in client.get(endpoint).json())
    assert len(library.search(team.db_path, paper_id=second)) == 2
    assert len(calls) == 2


def test_method_status_on_detail_list_and_poll_is_independent_of_ai_and_mark(offline, monkeypatch):
    from backend.reading import component_jobs

    client, _ = offline
    first, second = add(arxiv="1606.08415"), add("other")
    queue = team.extractions = component_jobs.ExtractionQueue(team.db_path)
    started, release = Event(), Event()

    def model(*args):
        started.set()
        assert release.wait(15)
        raise ValueError("模拟提取失败")

    def check(pid, expected):
        detail = client.get(url(pid)).json()
        row = next(p for p in client.get("/api/reading/papers?scope=reading").json() if p["id"] == pid)
        status = client.get(url(pid) + "/component-job").json()
        assert status["reading_scope"] == detail["reading_scope"]
        state = status["component_extraction"]
        assert state == detail["component_extraction"] == row["component_extraction"]
        assert state["status"] == expected
        assert detail["stages"]["full"] and row["reading_stages"]["full"]
        assert not row["reading_running"] and not row["reading_failed"]
        assert row["status"] == "to_read"
        return state

    monkeypatch.setattr(components, "call_json", model)
    assert client.get(url(first)).json()["component_extraction"] is None
    try:
        run(client, first)
        assert started.wait(5)
        run(client, second)
        check(first, "running")
        check(second, "queued")
    finally:
        release.set()
    queue.pool.submit(lambda: None).result(timeout=10)
    assert check(first, "failed")["error"] == "模拟提取失败"
    monkeypatch.setattr(components, "call_json", lambda *a: {"components": [
        dict(id=name, name=name, canonical=name, tags=["评价与验证"], sources=["p1-b2"],
             **dict.fromkeys(components.CARD_FIELDS, "说明")) for name in ("gelu", "dropout")]})
    assert client.post("/api/reading/component-jobs", json={"paper_ids":[first]}).json()["queued"] == 1
    queue.pool.submit(lambda: None).result(timeout=10)
    assert check(first, "done") == {"status":"done", "error":"", "added":2, "count":2}
    assert add("v2", "1606.08415") == first
    assert client.get(url(first) + "/component-job").status_code == 409
    assert client.get(url(first)).json()["component_extraction"] is None


@pytest.mark.parametrize("change", ["replace", "trash", "manual"])
def test_component_publication_rechecks_source_and_preserves_edits(offline, monkeypatch, change):
    from backend.reading import component_jobs
    from backend.library import components as library

    client, _ = offline
    pid = add(arxiv="2205.13504")
    queue = team.extractions = component_jobs.ExtractionQueue(team.db_path)
    started, release = Event(), Event()

    def model(*args):
        started.set()
        assert release.wait(10)
        return {"components": [dict(id=name, name=name, canonical=name, tags=["分析方法"],
                                    sources=["p1-b2"], **dict.fromkeys(components.CARD_FIELDS, "自动说明"))
                               for name in ("alpha", "beta")]}

    monkeypatch.setattr(components, "call_json", model)
    run(client, pid)
    assert started.wait(5)
    try:
        assert client.post("/api/reading/component-jobs", json={"paper_ids":[pid]}).json()["queued"] == 0
        if change == "replace":
            assert add("v2", "2205.13504") == pid
        elif change == "trash":
            init_catalog.set_trashed(team.db_path, pid, True)
        else:
            library.save(team.db_path, dict(id="user-alpha", paper_id=pid, name="Alpha", canonical="alpha",
                                            procedure="人工说明"))
    finally:
        release.set()
    queue.pool.submit(lambda: None).result(timeout=10)
    cards = library.search(team.db_path, paper_id=pid)
    if change == "manual":
        assert [c["procedure"] for c in cards if c["name"].lower() == "alpha"] == ["人工说明"]
        assert any(c["name"] == "beta" for c in cards)
    else:
        assert not any(c["name"] in {"alpha", "beta"} for c in cards)
