from collections import Counter
import json
from threading import Barrier

import pymupdf as fitz
import pytest

from backend.reading import segment
from backend.reading.pdf_blocks import graphics, raw_blocks


PAPER_ID = "arxiv:2310.06625"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("测试不应调用真实模型")

    monkeypatch.setattr(segment, "call_json", unexpected)


@pytest.fixture
def paper(tmp_path):
    dest = tmp_path / "data/papers/arxiv-2310.06625/paper.pdf"
    dest.parent.mkdir(parents=True)
    with fitz.open() as doc:
        first = doc.new_page()
        first.insert_text((70, 24), "Published in Workshop")
        first.insert_text((70, 130), "Introduction")
        pix = fitz.Pixmap(fitz.csRGB, (0, 0, 140, 64))
        pix.clear_with(205)
        first.insert_image((380, 550, 520, 614), pixmap=pix)
        first.insert_text((400, 590), "Area")
        first.insert_text((380, 642), "Figure 1: Map")
        second = doc.new_page()
        second.insert_text((70, 24), "Published in Workshop")
        second.draw_rect((100, 80, 260, 130), fill=(.25,.25,.25))
        second.insert_text((180, 110), "Date")
        second.insert_text((105, 156), "Figure 2: Survey")
        doc.save(dest)
    return dest


def report(pdf, page):
    return json.loads((pdf.parent / "seg" / f"p{page}.json").read_text())


def read_raw(pdf, number):
    with fitz.open(pdf) as doc:
        return raw_blocks(doc[number - 1])


def single(blocks):
    return [{"members": [b["id"]], "kind": "text", "caption": []} for b in blocks]


def figure_groups(raw, number):
    # 两页的图内标签在 PDF 流中均紧挨着图注，第一张图位于引言标题后。
    caption_index = next(i for i, b in enumerate(raw) if b["text"].startswith(f"Figure {number}:"))
    first_label = next(i for i, b in enumerate(raw) if b["text"] == "Area") if number == 1 else 1
    groups = single(raw[:first_label])
    groups[0]["kind"] = "header_footer"
    groups.append({"members": [b["id"] for b in raw[first_label:caption_index + 1]],
                   "kind": "figure", "caption": [raw[caption_index]["id"]]})
    for b in raw[caption_index + 1:]:
        groups.append({"members": [b["id"]], "caption": [],
                       "kind": "header_footer" if b["text"].isdigit() or b["text"].startswith("arXiv:") else "text"})
    return groups


@pytest.mark.parametrize("number,graphic_type", [(1, "images"), (2, "drawings")])
def test_figure_and_screenshots(paper, monkeypatch, number, graphic_type):
    raw = read_raw(paper, number)
    groups = figure_groups(raw, number)
    calls = []

    def model(prompt, schema, images):
        calls.append(prompt)
        assert schema["additionalProperties"] is False
        assert schema["properties"]["groups"]["items"]["additionalProperties"] is False
        assert images == [paper.parent / "pages" / f"p{number}.png"]
        assert fitz.Pixmap(images[0]).xres == 110
        return {"groups": groups}

    monkeypatch.setattr(segment, "call_json", model)
    blocks = segment.segment_pdf(paper, PAPER_ID, [number])
    assert len(calls) == 1
    cached = report(paper, number)
    assert not cached["fallback"] and not cached["errors"]
    assert Counter(i for g in cached["groups"] for i in g["members"]) == Counter(b["id"] for b in raw)
    kept = [g for g in groups if g["kind"] != "header_footer"]
    assert [b["kind"] for b in blocks] == [g["kind"] for g in kept]
    assert [b["id"] for b in blocks] == [f"p{number}-b{i}" for i in range(1, len(kept) + 1)]
    by_id = {b["id"]: b for b in raw}
    for block, group in zip(blocks, kept, strict=True):
        caption = group["caption"] or group["members"]
        expected = caption if group["kind"] == "figure" else caption + [i for i in group["members"] if i not in caption]
        assert block["en"] == " ".join(by_id[i]["text"] for i in expected)
        assert block["zh"] == "" and block["notes"] == [] and block["paper_id"] == PAPER_ID
        assert block["img"] == f"data/papers/arxiv-2310.06625/img/{block['id']}.png"
        image = fitz.Pixmap(paper.parent / "img" / f"{block['id']}.png")
        rect = fitz.Rect(block["bbox"])
        assert image.xres == image.yres == 200
        same_size = (abs(image.width - rect.width * 200 / 72) <= 2
                     and abs(image.height - rect.height * 200 / 72) <= 2)
        if not same_size:  # 正文绕图排版时逐行截图再竖着拼，尺寸和外接矩形不同
            assert block["kind"] not in ("figure", "table")

    figure = next(b for b in blocks if b["kind"] == "figure")
    with fitz.open(paper) as doc:
        shapes = graphics(doc[number - 1])[graphic_type]
    # 用图内已知点定位真实外框，防止只裁图注、标签或偶然纳入页眉横线。
    point = fitz.Point(410, 580) if number == 1 else fitz.Point(200, 100)
    expected = [shape for shape in shapes if shape.contains(point)]
    assert expected
    assert all(fitz.Rect(figure["bbox"]).contains(s) for s in expected)
    if number == 1:
        # 图 1 的裁剪范围不能跨到左侧正文或页底。
        assert figure["bbox"][0] > 360 and figure["bbox"][3] < 700
    assert segment.segment_pdf(paper, PAPER_ID, [number]) == blocks
    offline_blocks = segment.segment_page(paper, PAPER_ID, number, no_llm=True)
    assert all(b["kind"] == "text" for b in offline_blocks)
    assert segment.segment_page(paper, PAPER_ID, number) == blocks
    assert len(calls) == 1


@pytest.mark.parametrize("recover", [True, False])
def test_validation_retry_and_fallback(paper, monkeypatch, recover):
    raw = read_raw(paper, 1)
    good = single(raw)
    good[1]["kind"] = "title"
    bad = good[:-1]
    calls = []

    def model(prompt, schema, images):
        calls.append(prompt)
        if len(calls) == 2:
            assert f"缺少 {raw[-1]['id']}" in prompt
        return {"groups": good if len(calls) == 2 and recover else bad}

    monkeypatch.setattr(segment, "call_json", model)
    blocks = segment.segment_page(paper, PAPER_ID, 1)
    cached = report(paper, 1)
    assert len(calls) == len(cached["attempts"]) == 2
    assert cached["attempts"][0]["output"] == {"groups": bad}
    assert cached["errors"] and cached["fallback"] == (not recover)
    if recover:
        assert cached["groups"] == good
        assert blocks[1]["kind"] == "title"
    else:
        assert all(b["kind"] == "text" for b in blocks)
        assert sorted(g["members"][0] for g in cached["groups"]) == sorted(b["id"] for b in raw)
        assert [g["members"] for g in cached["groups"] if g["kind"] == "header_footer"] == [
            [b["id"]] for b in raw if b["text"].startswith("Published") or b["text"] == "1"
        ]


def test_deferred_sections_keep_body_and_original_order_on_mixed_page():
    # Existing translations must not change the original section boundaries.
    blocks = [
        {"id": f"p10-b{i}", "kind": "text", "en": text, "zh": "已翻译"}
        for i, text in enumerate((
            "GenAI Usage Disclosure", "The authors used a grammar checker.", "References",
            "A survey on time-series pre-trained models. arXiv 2025.", "A. Dataset Statistics",
            "B. Additional Experiments", "More results follow.",
        ), 1)
    ]
    assert segment.deferred_sections(blocks) == [
        {"kind": "references", "start_id": "p10-b3", "end_id": "p10-b4"},
        {"kind": "appendix", "start_id": "p10-b5", "end_id": "p10-b7"},
    ]


@pytest.mark.parametrize("heading", ["REFERENCES", "7. Bibliography", "参考文献：", "参 考 文 献"])
def test_deferred_sections_appendix_before_references(heading):
    blocks = [{"id": "a", "en": "Supplementary Material"},
              {"id": "b", "en": "A. Additional Experiments"},
              {"id": "c", "en": heading}, {"id": "d", "en": "[1] Cited paper."}]
    assert segment.deferred_sections(blocks) == [
        {"kind": "appendix", "start_id": "a", "end_id": "b"},
        {"kind": "references", "start_id": "c", "end_id": "d"},
    ]


@pytest.mark.parametrize("heading", [
    "Appendix", "Appendices", "Appendix A Additional experiments", "Appendix A: Additional Experiments",
    "Appendix A. Additional Experiments", "附录 A 补充实验", "附录A 补充实验", "附录A：补充实验",
    "A. Additional Experiments", "Supplementary Information", "附录 A", "补充实验",
])
def test_deferred_sections_explicit_appendix_without_references(heading):
    assert segment.deferred_sections([{"id": "extra", "en": heading}]) == [
        {"kind": "appendix", "start_id": "extra", "end_id": "extra"},
    ]


@pytest.mark.parametrize("heading", ["CONTENTS", "A MORE RELATED WORK", "A Implementation Details", "A Appendix"])
def test_deferred_sections_split_appendix_after_references(heading):
    blocks = [{"id": "p11-b5", "en": "REFERENCES"}, {"id": "p16-b2", "en": "A. Smith et al. 2020."},
              {"id": "p17-b1", "en": heading}, {"id": "p19-b1", "en": "A RELATED WORK"}]
    assert segment.deferred_sections(blocks) == [
        {"kind": "references", "start_id": "p11-b5", "end_id": "p16-b2"},
        {"kind": "appendix", "start_id": "p17-b1", "end_id": "p19-b1"},
    ]


def test_deferred_sections_ignore_mentions_and_main_experiments():
    blocks = [{"id": str(i), "en": text, "zh": "参考文献"} for i, text in enumerate((
        "A Hierarchical Structure-Enhanced Model", "Contents", "References . . . 10",
        "References to related research", "Appendix A provides the full experimental setup.",
        "See Appendix A", "3.3 RQ2: Ablation study", "A. Ablation Study", "4. Additional Experiments",
        "Ablation experiments", "4.2 Supplementary Experiments", "4.3 补充实验",
        "正文见附录", "本文的参考文献如下。", "消融实验", "Conclusion",
    ))]
    blocks.append({"id": "f", "kind": "figure", "en": "Appendix"})
    assert segment.deferred_sections(blocks) == []
    assert segment.deferred_sections([]) == []


def test_validation_reports_all_errors():
    groups = [{"members": ["r1", "r1", "r9"], "caption": ["r2"], "kind": "figure"}]
    issues = "\n".join(segment.validate(["r1", "r2"], groups))
    assert all(s in issues for s in ["缺少 r2", "重复 r1", "未知 ID r9", "caption r2 不在 members"])


def test_concurrent_pages_and_whole_page_replacement(paper, monkeypatch):
    raw = {n: read_raw(paper, n) for n in [1, 2]}
    barrier = Barrier(2, timeout=10)

    def model(prompt, schema, images):
        barrier.wait()
        return {"groups": single(raw[int(images[0].stem[1:])])}

    monkeypatch.setattr(segment, "call_json", model)
    initial = segment.segment_pdf(paper, PAPER_ID, [2, 1, 2], workers=2)
    second = [block for block in initial if block["page"] == 2]
    assert second
    new_group = {"members": [b["id"] for b in reversed(raw[1])], "caption": [], "kind": "text"}
    monkeypatch.setattr(segment, "MAX_TEXT_HEIGHT", float("inf"))  # 这里只测整页替换，不测超长拆分
    monkeypatch.setattr(segment, "call_json", lambda *a, **kw: {"groups": [new_group]})
    merged = segment.segment_pdf(paper, PAPER_ID, [1], force=True)
    assert merged == json.loads((paper.parent / "blocks.json").read_text())
    assert [b["id"] for b in merged] == ["p1-b1", *(f"p2-b{i}" for i in range(1, len(second) + 1))]
    assert merged[1:] == second
    assert merged[0]["en"] == " ".join(b["text"] for b in reversed(raw[1]))


def test_raw_blocks_and_vector_lines():
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((50, 50), "    ")
        page.insert_text((50, 100), "trans-\nformer research", fontname="hebo", fontsize=14)
        page.insert_text((50, 200), "plain text", fontsize=9)
        page.draw_line((40, 120), (200, 120))
        page.draw_line((201, 121), (250, 121))
        page.draw_rect((20, 20, 20.5, 20.5))
        raw = raw_blocks(page)
        assert [(b["id"], b["text"], b["size"], b["bold"]) for b in raw] == [
            ("r1", "transformer research", 14, True), ("r2", "plain text", 9, False)]
        class OldPage:
            rect = page.rect
            rotation_matrix = page.rotation_matrix
            get_drawings = page.get_drawings
            get_image_info = page.get_image_info

        for source in (page, OldPage()):
            shapes = graphics(source)
            assert not shapes["images"]
            assert len(shapes["drawings"]) == 1
            assert shapes["drawings"][0].x0 <= 40 and shapes["drawings"][0].x1 >= 250


def test_table_column_bounds_and_overlap_warning(tmp_path, monkeypatch):
    pdf = tmp_path / "paper.pdf"
    with fitz.open() as doc:
        page = doc.new_page(width=600, height=600)
        for x, y, text in [(40, 90, "Above"), (40, 180, "Table 1"), (40, 220, "Value"),
                           (40, 270, "Below"), (340, 130, "Other column")]:
            page.insert_text((x, y), text)
        for x, y in [(30, 60), (30, 120), (30, 240), (30, 320), (330, 150)]:
            page.draw_line((x, y), (x + 100, y))
        doc.save(pdf)
    raw = read_raw(pdf, 1)
    groups = single(raw)
    groups[1:3] = [{"members": ["r2", "r3"], "kind": "table", "caption": ["r2"]}]
    monkeypatch.setattr(segment, "call_json", lambda *a, **kw: {"groups": groups})
    blocks = segment.segment_page(pdf, PAPER_ID, 1)
    table = blocks[1]
    assert table["en"] == "Table 1 Value"  # 表注在前，后面接单元格文字
    assert table["bbox"] == pytest.approx([26, 115.75, 134, 244.25], abs=0.1)
    # 刻意把上下两段归到同组：正文块不告警，改为逐个原始块截图再竖着拼，不截进中间的表。
    groups = [dict(members=["r1", "r4"], kind="text", caption=[]), groups[1], groups[3]]
    blocks = segment.segment_page(pdf, PAPER_ID, 1, force=True)
    assert not any(w.startswith("p1-b1 ") for w in report(pdf, 1)["warnings"])
    image = fitz.Pixmap(pdf.parent / "img" / "p1-b1.png")
    assert image.height < fitz.Rect(blocks[0]["bbox"]).height * 200 / 72 / 2


def test_pad_runs_keeps_side_by_side_columns_whole():
    left, right = fitz.Rect(50, 220, 286, 713), fitz.Rect(309, 221, 545, 448)
    a, b = segment._pad_runs([left, right])
    # 左右两栏不在中线切：切了会把左栏截掉一半、右栏变成空矩形
    assert a.y1 == pytest.approx(715) and b.y0 == pytest.approx(219)
    upper, lower = segment._pad_runs([fitz.Rect(50, 100, 286, 200), fitz.Rect(50, 201, 286, 300)])
    assert upper.y1 == lower.y0 == pytest.approx(200.5)


def test_long_text_group_splits_at_paragraphs():
    lines, texts = [], []
    for p in range(4):  # 四段，每段 10 行、每行 10pt，段尾一行写不满
        for i in range(10):
            y = 100 + p * 110 + i * 10
            lines.append([50, y, 280 if i == 9 else 300, y + 9])
            texts.append(f"para{p} line{i}")
    raw = {"r1": {"id": "r1", "bbox": [50, 100, 300, 530], "text": "", "size": 10, "bold": False,
                  "lines": lines, "line_texts": texts}}
    split = segment._split_long_text({"members": ["r1"], "kind": "text", "caption": []}, raw)
    assert split and len(split) >= 2
    pieces = [" ".join(m["text"] for m in members) for _, members in split]
    # 每段都从段首开始，且原文一行不丢
    assert all(piece.split(" ")[1] == "line0" for piece in pieces)
    assert sum(len(m["lines"]) for _, members in split for m in members) == 40
    short = {"r1": {**raw["r1"], "lines": lines[:10], "line_texts": texts[:10]}}
    assert segment._split_long_text({"members": ["r1"], "kind": "text", "caption": []}, short) is None
