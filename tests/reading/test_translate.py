import json
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from backend.reading import glossary, translate


def block(page, index, kind, en, img=""):
    return {
        "id": f"p{page}-b{index}", "paper_id": "arxiv:test", "page": page,
        "bbox": [12.0, 15.0, 180.0, 92.0], "kind": kind, "en": en, "img": img,
        "zh": "", "notes": [],
    }


def payload(prompt):
    return json.loads(prompt.splitlines()[-1])


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def item(block_id, zh="译文"):
    return {"id": block_id, "zh": zh, "notes": []}


def test_continuation_boundaries():
    left = block(1, 8, "text", "Here we evaluate the effectiveness of")
    right = block(2, 2, "text", "the network on sparse data.")
    for floating in ("figure", "table"):
        rows = [left, block(1, 9, "text", "∗Work done at University."),
                block(2, 1, floating, "A caption."), right]
        assert list(translate.continuations(rows)) == [(left, right)]
    for separator in ("title", "equation"):
        assert not list(translate.continuations([left, block(2, 1, separator, "Section 2"), right]))
    assert not list(translate.continuations([dict(left, en="We obtained good results."), right]))
    assert not list(translate.continuations([left, dict(right, page=3)]))


def test_glossary_merge_cache_and_force(tmp_path, monkeypatch):
    blocks = [
        block(1, 1, "title", "Title"), block(1, 2, "figure", "Caption"),
        block(1, 3, "text", "embedding"), block(2, 1, "text", "x" * 41000),
    ]
    calls = []

    def model(prompt, schema):
        calls.append(payload(prompt)["text"])
        return {"terms": [
            {"en": " Embedding ", "zh": "嵌入层", "note": "冲突项"},
            {"en": "patch", "zh": "片段", "note": ""},
            {"en": "inverted embedding", "zh": "倒置嵌入", "note": "沿变量维嵌入"},
            {"en": "NewNet", "zh": "新网络", "note": "不译"},
            {"en": "NewSet", "zh": "新数据集", "note": "不译"},
            {"en": "NewScore", "zh": "新得分", "note": "不译"},
        ]}

    monkeypatch.setattr(glossary, "call_json", model)
    monkeypatch.setattr(glossary, "get_profile", lambda: {"glossary": {"embedding":"嵌入", "patch":"patch"}})
    terms = glossary.build_glossary(tmp_path, blocks)
    indexed = {t["en"]: t["zh"] for t in terms}
    assert len(indexed) == len(terms)
    assert indexed["embedding"] == "嵌入" and "Embedding" not in indexed
    assert indexed["inverted embedding"] == "倒置嵌入"
    for en in ("patch", "NewNet", "NewSet", "NewScore"):
        assert indexed[en] == en
    assert calls == [("Title\n\nembedding\n\n" + "x" * 41000)[:40000]]
    assert glossary.build_glossary(tmp_path, []) == read(tmp_path / "glossary.json") == terms
    assert len(calls) == 1
    glossary.build_glossary(tmp_path, blocks, force=True)
    assert len(calls) == 2


def test_page_ids_retry_and_image_mapping(tmp_path, monkeypatch):
    monkeypatch.setattr(translate, "ROOT", tmp_path)
    img_dir = tmp_path / "data" / "papers" / "test" / "img"
    img_dir.mkdir(parents=True)
    blocks = []
    for i, kind in enumerate(("title", "figure", "table", "table", "equation"), 1):
        img = img_dir / f"p1-b{i}.png"
        if i != 3:
            img.touch()
        blocks.append(block(1, i, kind, f"English {i}", str(img.relative_to(tmp_path))))
    glossary_rows = [{"en": "attention", "zh": "注意力", "note": ""}]
    calls = []
    note = {"type": "key", "title": "曲线代表什么", "body": "两条曲线分别表示输入和预测。"}

    def model(prompt, schema, images):
        data = payload(prompt)
        ids = [b["id"] for b in data["blocks"]]
        calls.append(ids)
        assert all(set(b) == {"en", "id", "kind"} for b in data["blocks"])
        assert (data["context"], data["title"], data["glossary"]) == ("上一页末段", "题名", glossary_rows)
        assert [p.stem for p in images] == data["image_ids"]
        if len(ids) == 5:
            assert list(images) == [img_dir / "p1-b2.png", img_dir / "p1-b4.png"]
            return {"blocks": [
                item("p1-b5"), item("unknown"),
                dict(item("p1-b1"), notes=[note]), item("p1-b1", "重复"),
                dict(item("p1-b2"), notes=[note]),
            ]}
        if ids == ["p1-b3"]:
            assert not images
            return {"blocks": [item("unknown"), item("p1-b1", "干扰项")]}
        assert ids == ["p1-b4"] and list(images) == [img_dir / "p1-b4.png"]
        return {"blocks": [item("p1-b4", "补回表注")]}

    monkeypatch.setattr(translate, "call_json", model)
    result = translate.translate_page(1, blocks, glossary_rows, "上一页末段", "题名")
    assert calls == [[b["id"] for b in blocks], ["p1-b3"], ["p1-b4"]]
    assert result["blocks"] == [
        item("p1-b1"), dict(item("p1-b2"), notes=[note]), item("p1-b3", ""),
        item("p1-b4", "补回表注"), item("p1-b5"),
    ]


def test_cli_cache_context_and_merge(tmp_path, monkeypatch):
    path = tmp_path / "blocks.json"
    blocks = [
        block(1, 1, "title", "Paper title"), block(1, 2, "text", "Uses attention"),
        block(2, 1, "text", "Another attention layer"), block(3, 1, "text", "Results"),
        block(4, 1, "text", "Discussion"),
    ]
    save(path, blocks)
    glossary_calls = []
    page_calls = []

    def glossary_model(prompt, schema):
        glossary_calls.append(1)
        return {"terms": [{"en": "attention", "zh": "关注", "note": ""}]}

    def page_model(prompt, schema, images):
        data = payload(prompt)
        page = data["page"]
        page_calls.append(page)
        assert data["title"] == "Paper title"
        assert data["context"] == {2: "Uses attention", 3: "Another attention layer"}[page]
        attn = next(t for t in data["glossary"] if t["en"] == "attention")
        assert "前页已出现" in attn["note"]
        if page == 2:
            # 模拟另一个任务在模型返回之前写入未选中的页并修正本页截图。
            latest = read(path)
            latest[-1].update(zh="其他任务写入", notes=[{"type": "doubt", "title": "范围", "body": "待核实"}])
            latest[2]["img"] = "data/papers/test/img/new.png"
            save(path, latest)
        return {"blocks": [item(b["id"], f"第{page}页") for b in data["blocks"]]}

    monkeypatch.setattr(glossary, "call_json", glossary_model)
    monkeypatch.setattr(translate, "call_json", page_model)
    argv = ["translate", str(tmp_path), "--pages", "2-3"]
    monkeypatch.setattr(sys, "argv", argv)
    translate.main()
    latest = read(path)
    assert sorted(page_calls) == [2, 3] and len(glossary_calls) == 1
    assert [b["zh"] for b in latest] == ["", "", "第2页", "第3页", "其他任务写入"]
    assert latest[2]["img"].endswith("/new.png") and latest[-1]["notes"][0]["type"] == "doubt"
    assert read(tmp_path / "tr/p2.json") == {"blocks": [item("p2-b1", "第2页")]}
    assert read(tmp_path / "tr/p3.json") == {"blocks": [item("p3-b1", "第3页")]}

    # 即使块文件里暂缺译文，也能直接用页缓存恢复。
    latest[2]["zh"] = ""
    save(path, latest)
    translate.main()
    assert sorted(page_calls) == [2, 3] and len(glossary_calls) == 1
    assert read(path)[2]["zh"] == "第2页"
    monkeypatch.setattr(sys, "argv", argv + ["--force"])
    translate.main()
    assert sorted(page_calls) == [2, 2, 3, 3] and len(glossary_calls) == 2


def test_concurrent_page_writers(tmp_path, monkeypatch):
    path = tmp_path / "blocks.json"
    save(path, [block(1, 1, "text", "One"), block(2, 1, "text", "Two")])
    save(tmp_path / "glossary.json", [])
    monkeypatch.setattr(glossary, "call_json", lambda *args: pytest.fail("应命中术语缓存"))
    both_in_flight = Barrier(2)

    def model(prompt, schema, images):
        both_in_flight.wait(timeout=5)
        return {"blocks": [item(payload(prompt)["blocks"][0]["id"])]}

    monkeypatch.setattr(translate, "call_json", model)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(translate.translate_paper, tmp_path, [page]) for page in (1, 2)]
        for job in jobs:
            job.result()
    assert [b["zh"] for b in read(path)] == ["译文", "译文"]


def note(body, title="依据"):
    return {"type": "insight", "title": title, "body": body}


def test_check_notes_uses_block_evidence_and_summary_number_rules():
    source = block(1, 1, "text", "Of 1,200 windows, 12.50% improved; the change was −.25.")
    bad = [note("另表有 96 个窗口。"), note("改善率为 7％。"), note("变化为 +0.25。")]
    source["notes"] = [
        note("窗口数为 1.2e3，改善率为 12.5％，变化为 -0.250。"),
        note("按本块数字计算，1200 个窗口的 12.5% 是 150 个。"),
        note("先看 3 组。", title="其他页的 99"), *bad,
    ]
    assert translate.check_notes(source) == bad


def test_translate_page_repairs_bad_notes_in_one_request(tmp_path, monkeypatch):
    monkeypatch.setattr(translate, "ROOT", tmp_path)
    blocks = [block(1, 1, "figure", "Window 96.", "figure.png"),
              block(1, 2, "table", "Window 48.", "table.png"),
              block(1, 3, "text", "Window 24.")]
    for b in blocks[:2]:
        (tmp_path / b["img"]).touch()
    good = note("比较窗口 96 的预测结果。")
    bad = note("窗口为 48。")
    calls = []

    def model(prompt, schema, images):
        data = payload(prompt)
        calls.append(schema)
        if schema == translate.PAGE_SCHEMA:
            return {"blocks": [dict(item("p1-b1"), notes=[bad, good, note("提升 55%。")]),
                               dict(item("p1-b2"), notes=[note("窗口为 24。")]), item("p1-b3")]}
        assert data["image_ids"] == ["p1-b1", "p1-b2"]
        assert images == [tmp_path / "figure.png", tmp_path / "table.png"]
        fig, table = data["blocks"]
        assert (fig["en"], table["en"]) == ("Window 96.", "Window 48.")
        assert fig["notes"] == [dict(bad, index=0), dict(note("提升 55%。"), index=2)]
        assert table["notes"] == [dict(note("窗口为 24。"), index=0)]
        return {"repairs": [
            {"id": "p1-b2", "index": 0, "title": "窗口", "body": "采用 48。"},
            {"id": "p1-b1", "index": 1, "title": "干扰项", "body": "改写合格条目。"},
            {"id": "p1-b1", "index": 0, "title": "窗口", "body": "仍声称是 48。"},
        ]}

    monkeypatch.setattr(translate, "call_json", model)
    result = translate.translate_page(1, blocks, [], "上一页提到 55%。", "")
    assert calls == [translate.PAGE_SCHEMA, translate.REPAIR_SCHEMA]
    assert result["blocks"] == [dict(item("p1-b1"), notes=[good]),
                                dict(item("p1-b2"), notes=[note("采用 48。", "窗口")]), item("p1-b3")]


def test_repair_notes_cli_merges_blocks_and_cache(tmp_path, monkeypatch, capsys):
    path = tmp_path / "blocks.json"
    blocks = [block(1, 1, "text", "Window 96."), block(1, 2, "text", "Discussion"),
              block(2, 1, "text", "Window 48."), block(3, 1, "text", "Conclusion")]
    good = note("长度为 96。")
    for b in blocks:
        b["zh"] = "已有译文"
    blocks[0]["notes"] = [good, note("长度为 88。")]
    blocks[2]["notes"] = [note("长度为 88。")]
    save(path, blocks)
    (tmp_path / "tr").mkdir()
    cache = tmp_path / "tr/p1.json"
    save(cache, {"blocks": [dict(item(b["id"], b["zh"]), notes=b["notes"]) for b in blocks[:2]]})
    rendezvous = Barrier(2)

    def model(prompt, schema, images):
        b, = payload(prompt)["blocks"]
        assert schema == translate.REPAIR_SCHEMA
        if b["id"] == "p1-b1":
            latest = read(path)
            latest[0]["bbox"] = [1, 2, 3, 4]
            latest[1]["notes"] = [note("并发补充。")]
            # 与真实写入端一样原子替换，防止同时处理第 3 页的线程读到空文件。
            glossary.write_json(path, latest)
            cached = read(cache)
            cached["blocks"][0]["zh"] = "独立修订的译文"
            cached["blocks"][1]["notes"] = latest[1]["notes"]
            glossary.write_json(cache, cached)
        rendezvous.wait(timeout=5)
        n, = b["notes"]
        return {"repairs": [{"id": b["id"], "index": n["index"], "title": n["title"],
                             "body": "采用长度 96。"}]}

    monkeypatch.setattr(translate, "call_json", model)
    monkeypatch.setattr(sys, "argv", ["translate", str(tmp_path), "--repair-notes"])
    translate.main()
    assert capsys.readouterr().out.splitlines() == [
        "第 1 页：修复 1 条，删除 0 条", "第 2 页：修复 0 条，删除 1 条", "第 3 页：修复 0 条，删除 0 条",
    ]
    latest = read(path)
    cached = read(cache)["blocks"]
    assert latest[0]["notes"] == cached[0]["notes"] == [good, note("采用长度 96。")]
    assert latest[0]["bbox"] == [1, 2, 3, 4] and cached[0]["zh"] == "独立修订的译文"
    assert latest[1]["notes"] == cached[1]["notes"] == [note("并发补充。")]
    assert latest[2]["notes"] == []
    assert read(tmp_path / "tr/p2.json") == {"blocks": [item("p2-b1", "已有译文")]}
    assert not (tmp_path / "tr/p3.json").exists()
    monkeypatch.setattr(translate, "call_json", lambda *a, **kw: pytest.fail("不应发起模型请求"))
    translate.main()
    save(tmp_path / "glossary.json", [])
    replay = translate.translate_paper(tmp_path, pages=[1, 2])
    assert [b["notes"] for b in replay] == [b["notes"] for b in latest]


def test_repair_keeps_concurrent_note_edit_and_syncs_stale_cache(tmp_path, monkeypatch):
    path = tmp_path / "blocks.json"
    source = dict(block(1, 1, "text", "Window 96."), notes=[note("长度为 48。")])
    save(path, [source])
    (tmp_path / "tr").mkdir()
    cache = tmp_path / "tr/p1.json"
    save(cache, {"blocks": [dict(item(source["id"]), notes=source["notes"])]})
    edited = [note("作者设定的长度为 96。")]
    calls = []

    def model(prompt, schema, images):
        calls.append(payload(prompt))
        save(path, [dict(source, notes=edited)])
        return {"repairs": []}

    monkeypatch.setattr(translate, "call_json", model)
    translate.repair_paper_notes(tmp_path)
    assert len(calls) == 1
    assert read(path)[0]["notes"] == read(cache)["blocks"][0]["notes"] == edited
