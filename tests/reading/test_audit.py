import json
import random
import sys
from collections import Counter
from unittest.mock import Mock

import pytest

from backend.reading import audit

NUMBERS = ("1234.00001", "1234.00002", "1234.00003", "1234.00004", "1234.00005")


@pytest.fixture
def papers(tmp_path):
    for number in NUMBERS:
        pid = f"arxiv:{number}"
        directory = tmp_path / "data/papers" / f"arxiv-{number}"
        (directory / "img").mkdir(parents=True)
        blocks = []
        for i in range(1, 12):
            block_id = f"p1-b{i}"
            img = directory / "img" / f"{block_id}.png"
            img.touch()
            blocks.append({
                "id": block_id, "paper_id": pid, "page": 1, "bbox": [1, 2, 3, 4],
                "kind": "table" if i == 9 else "text",
                "img": img.relative_to(tmp_path).as_posix(),
                "en": "x" * 199 if i == 10 else f"{i + 20} ".ljust(200, "x"),
                "zh": "   " if i == 11 else f"译文 {i}<script>示例</script>",
                "notes": [{"body": f"窗口为 {i + 20}。"}] if i <= 8 else [{"body": "第 2 次"}],
            })
        blocks[8]["en"] = "MSE .386. Gain 5 %."
        blocks[6]["en"] = "Window increased from 20 to 27.".ljust(200, "x")
        blocks[6]["notes"][0]["body"] = "窗口为 27，比基线多 7。"
        blocks[7]["notes"][0]["body"] = "窗口为 28，基线为 27。"
        summary = {"paper_id": pid, "items": [
            {"field": "result", "text": "MSE 为 0.386，提升 5％。", "sources": ["p1-b9"]},
            {"field": "method", "text": "比较了 2 组。", "sources": ["p1-b9"]},
        ]}
        (directory / "blocks.json").write_text(json.dumps(blocks))
        (directory / "summary.json").write_text(json.dumps(summary))
    return tmp_path


def test_sampling_reproducible_and_balanced(papers):
    pools = [audit.load_candidates(papers, f"arxiv:{number}", True) for number in NUMBERS]
    for number_pool, translation_pool in pools:
        assert len(number_pool) == 9
        assert len(translation_pool) == 8
        assert number_pool[0]["sources"] == ["p1-b9"]
        assert all(row["sources"] == [row["evidence"][0]["id"]] for row in number_pool[1:])
    for groups in zip(*pools):
        def draw(seed):
            return audit.sample_papers(groups, 30, random.Random(seed), "样本")
        rows = draw(2026)
        assert rows == draw(2026) and rows != draw(7)
        assert len({(r["paper_id"], r["sources"][0]) for r in rows}) == 30
        assert sorted(Counter(r["paper_id"] for r in rows).values()) == [6] * 5
        # 一篇仅有一条时，也应抽到并由其他论文递补。
        scarce = [groups[0][:1], *groups[1:]]
        counts = Counter(r["paper_id"] for r in audit.sample_papers(scarce, 30, random.Random(2), "样本"))
        assert sorted(counts.values()) == [1, 7, 7, 7, 8]


def test_source_numbers_normalize_and_preserve_occurrences():
    sample = {"text": "误差 0.386，提升 5％，共 1,200 次。两组各 2 次、2 次。",
              "evidence": [{"en": "MSE .386, gain 5%.", "previous_en": "2"},
                           {"en": "1200 iterations.", "next_en": "2"}]}
    result = audit.source_numbers(sample)
    assert [n["index"] for n in result] == [1, 2, 3, 4, 5]
    assert [n["number"] for n in result] == ["0.386", "5％", "1,200", "2", "2"]
    assert [n["category"] for n in result] == ["original"] * 3 + ["unsupported"] * 2


def test_context_across_pages_for_each_citation(tmp_path, monkeypatch):
    pid = "arxiv:fixture"
    directory = tmp_path / "data/papers/arxiv-fixture"
    directory.mkdir(parents=True)
    ids = ["p1-b1", "p1-b2", "p2-b1"]
    english = ["Previous page.", "We also tested the baseline. " * 8 + "The model", "achieved an MSE of .386."]
    blocks = [{"id": i, "page": page, "en": en, "zh": "本块翻译", "img": "", "kind": "text", "notes": []}
              for i, page, en in zip(ids, (1, 1, 2), english)]
    (directory / "blocks.json").write_text(json.dumps(blocks[::-1]))
    (directory / "summary.json").write_text(json.dumps({"items": [
        {"text": "误差为 0.386。", "sources": ids, "field": "result"}]}))
    numbers, translations = audit.load_candidates(tmp_path, pid, True)

    def fake_model(prompt, schema, **kwargs):
        p = json.loads(prompt)
        if schema == audit.NUMBER_SCHEMA:
            assert [(b["previous_en"], b["en"], b["next_en"]) for b in p["blocks"]] == [
                ("", english[0], english[1]), tuple(english), (english[1], english[2], "")]
            return {"verdict": "correct", "reason": "数值相符。", "derivations": []}
        assert p == {"previous_en": english[0], "en": english[1], "next_en": english[2], "zh": "本块翻译"}
        return {"verdict": "accurate", "reason": "译文忠实。", "issues": []}

    monkeypatch.setattr(audit.llm, "call_json", fake_model)
    audit.judge_number(numbers[0], "", tmp_path)
    audit.judge_translation(translations[0], "")


@pytest.mark.parametrize("returned", [[1], [1, 1], [1, 3]])
def test_incomplete_or_misaligned_derivations(papers, monkeypatch, returned):
    sample = audit.load_candidates(papers, f"arxiv:{NUMBERS[0]}", True)[0][0]
    sample["text"] = "分别有 12 和 12 组。"
    monkeypatch.setattr(audit.llm, "call_json", Mock(return_value={
        "verdict": "partial", "reason": "不确定。", "derivations": [
            {"index": i, "category": "unsupported", "reason": "证据不足。"} for i in returned]}))
    with pytest.raises(ValueError, match="待核数字序号"):
        audit.judge_number(sample, "", papers)


def test_repeated_number_can_have_different_support(tmp_path, monkeypatch):
    sample = {"text": "窗口由 20 增至 27，增加 7；共 7 个模型。", "sources": ["p1-b1", "p2-b1"],
              "evidence": [{"id": "p1-b1", "kind": "text", "en": "Window sizes: 20 and 27.",
                            "previous_en": "", "next_en": "", "img": ""}]}

    def fake_model(prompt, schema, **kwargs):
        assert json.loads(prompt)["pending_numbers"] == [{"index": 3, "number": "7"}, {"index": 4, "number": "7"}]
        return {"verdict": "partial", "reason": "模型数无出处。", "derivations": [
            {"index": 4, "category": "unsupported", "reason": "未列出模型。"},
            {"index": 3, "category": "derived", "reason": "窗口增加 27 − 20 = 7。"}]}

    monkeypatch.setattr(audit.llm, "call_json", fake_model)
    row = audit.judge_number(sample, "", tmp_path)
    check = row["source_check"]
    assert check["missing_sources"] == ["p2-b1"]
    assert [n["category"] for n in check["numbers"]] == ["original", "original", "derived", "unsupported"]
    assert not check["valid"] and not check["valid_including_derived"]
    assert audit.metrics([row], [])["unsupported_claims"] == 1


def test_metrics_distinguish_source_and_model():
    numbers = [{"verdict": v, "source_check": {"valid": category == "original",
                "valid_including_derived": category != "unsupported", "numbers": [{"category": category}]}}
               for v, category in [("correct", "derived"), ("partial", "original"), ("wrong", "unsupported")]]
    translations = [{"verdict": v} for v in ["accurate", "minor", "minor", "error"]]
    m = audit.metrics(numbers, translations)
    assert (m["number_accuracy"], m["source_validity"], m["translation_accuracy"]) == (1/3, 1/3, .75)
    assert m["source_validity_including_derived"] == 2/3
    assert m["unsupported_claims"] == 1
    assert m["number_counts"] == {"correct": 1, "partial": 1, "wrong": 1}
    assert m["translation_counts"] == {"accurate": 1, "minor": 2, "error": 1}
    empty = audit.metrics([], [])
    assert all(empty[k] is None for k in ("number_accuracy", "source_validity",
                                          "source_validity_including_derived", "translation_accuracy"))
    assert empty["unsupported_claims"] == 0


def test_cli_creates_review_report_and_raw_results(papers, monkeypatch):
    def fake_model(prompt, schema, *, images=(), effort):
        assert effort == "medium"
        payload = json.loads(prompt.splitlines()[-1])
        if schema == audit.NUMBER_SCHEMA:
            if payload["sources"] == ["p1-b9"]:
                assert payload["blocks"][0]["en"] == "MSE .386. Gain 5 %."
                assert payload["image_ids"] == ["p1-b9"]
                assert [p.name for p in images] == ["p1-b9.png"]
                assert payload["pending_numbers"] == []
                return {"verdict": "partial", "reason": "比较对象不清楚。", "derivations": []}
            assert images == [] and payload["claim"].startswith("窗口为")
            pending = payload["pending_numbers"]
            if payload["sources"] == ["p1-b7"]:
                assert pending == [{"index": 2, "number": "7"}]
                return {"verdict": "correct", "reason": "增量相符。", "derivations": [
                    {"index": 2, "category": "derived", "reason": "p1-b7 中 27 − 20 = 7。"}]}
            if payload["sources"] == ["p1-b8"]:
                assert pending == [{"index": 2, "number": "27"}]
                assert "27" in payload["blocks"][0]["previous_en"]
                return {"verdict": "partial", "reason": "基线不明。", "derivations": [
                    {"index": 2, "category": "unsupported", "reason": "27 仅见于上一块。"}]}
            assert pending == []
            return {"verdict": "correct", "reason": "窗口一致。", "derivations": []}
        assert schema == audit.TRANSLATION_SCHEMA
        assert payload["zh"].startswith("译文") and len(payload["en"]) == 200
        return {"verdict": "minor", "reason": "术语需调整。", "issues": ["窗口译法不统一。"]}

    model = Mock(side_effect=fake_model)
    monkeypatch.setattr(audit.llm, "call_json", model)
    monkeypatch.setattr(audit, "ROOT", papers)
    monkeypatch.setattr(sys, "argv", ["audit", "--seed", "42", "--numbers", "45", "--translations", "3"])
    audit.main()
    output = papers / "data/audit"
    assert sorted(p.name for p in output.iterdir()) == ["report.md", "results.json", "review.html"]
    result = json.loads((output / "results.json").read_text())
    assert result["seed"] == 42 and model.call_count == 48
    assert len(result["numbers"]) == 45 and len(result["translations"]) == 3
    assert result["metrics"]["number_counts"] == {"partial": 10, "wrong": 0, "correct": 35}
    assert result["metrics"]["valid_sources"] == 35
    assert result["metrics"]["valid_sources_including_derived"] == 40
    assert result["metrics"]["unsupported_claims"] == 5
    categories = Counter(n["category"] for row in result["numbers"] for n in row["source_check"]["numbers"])
    assert categories == {"original": 50, "derived": 5, "unsupported": 5}
    assert result["metrics"]["source_number_counts"] == dict(categories)
    assert result["metrics"]["translation_accuracy"] == 1
    report = (output / "report.md").read_text()
    review = (output / "review.html").read_text()
    for document in (report, review):
        assert all(s in document for s in ("出处有效率（严格） 77.8%（35/45）",
                                           "出处有效率（含正确推算） 88.9%（40/45）",
                                           "无出处的论断 5 条", "由模型初判，需人工复核"))
    assert "3/3" in report
    assert review.count('<select aria-label="人工结论"') == 48
    assert review.count('src="../papers/') == 48
    assert all(s in review for s in ("localStorage.getItem", "localStorage.setItem", "不同意",
                                     "窗口译法不统一。", "&lt;script&gt;示例&lt;/script&gt;",
                                     "原文数字", "推算数字", "27 − 20 = 7", "27 仅见于上一块。"))
    assert all(p["name"] in report and p["name"] in review for p in result["papers"])


def test_shortfall_before_judging_or_publishing(papers, monkeypatch):
    model = Mock(side_effect=AssertionError("样本不足时不应调用模型"))
    monkeypatch.setattr(audit.llm, "call_json", model)
    with pytest.raises(ValueError, match="译文请求 41 条，可用 40 条"):
        audit.run_audit(papers, translations=41)
    model.assert_not_called()
    assert not (papers / "data/audit").exists()
