"""Post-conclusion actions and recovery using an offline model and a generated PDF."""
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import pymupdf

from reading_position_browser import browser, local_workbench, open_paper, screenshot
from backend.reading import pipeline, segment, store, team, translate


def sample():
    lines = [
        [("Forecasting at Different Horizons", "多步预测的误差分析"),
         ("6 Conclusions and Future Work", "6 结论与展望"),
         ("The model is sensitive to missing observations.", "模型对观测缺失较为敏感。"),
         ("6.1 Future work", "6.1 后续工作"),
         ("We will also study the influence of", "我们还将研究"),
         ("Figure 7. Model performance.", "图 7 模型表现。")],
        [("irregular sampling.", "不规则采样的影响。"),
         ("7 Acknowledgements", ""),
         ("We thank the reviewers for their suggestions.", ""),
         ("8 Funding", "8 资助声明"),
         ("Support was provided by the authors.", ""),
         ("References", ""), ("[1] A synthetic reference.", "")]]
    with pymupdf.open() as pdf:
        for page_rows in lines:
            page = pdf.new_page()
            for i, (en, _) in enumerate(page_rows):
                page.insert_text((60, 96 + i * 95), en)
        pdf.set_metadata({"title":"Forecasting at Different Horizons"})
        raw = pdf.tobytes()
    pid = team.import_pdf(SimpleNamespace(filename="conclusion.pdf", file=BytesIO(raw)))

    def prepare(paper, path, install):
        install(False)
        blocks = []
        for n, page_rows in enumerate(lines, 1):
            rows = segment.segment_page(path, paper, n, no_llm=True)
            for row, (en, zh) in zip(rows, page_rows, strict=True):
                assert row["en"] == en
                row.update(zh=zh, kind="text" if en.endswith(".") else "title")
                if en.startswith("We will also"):
                    row["kind"] = "text"
                if en.startswith("Figure 7"):
                    row["kind"] = "figure"
            blocks.extend(rows)
        store.replace_blocks(paper, blocks)
        store.set_summary(paper, {"paper_id": paper, "items": [
            {"field": "method", "text": "保留原摘要", "sources": ["p1-b3"]}]})
        team.mark_complete(path)

    with patch.object(pipeline, "start_upload", prepare):
        team.prepare(pid)
    return pid


def check(tab, base):
    pid = sample()
    calls = []

    def model(prompt, schema, **kwargs):
        data = json.loads(prompt.splitlines()[-1])
        calls.append([b["id"] for b in data["blocks"]])
        if len(calls) == 1:
            raise RuntimeError("模拟离线")
        return {"blocks":[{"id":b["id"], "zh":"感谢审稿人提出的建议。", "notes":[]} for b in data["blocks"]]}

    with patch.object(translate, "call_json", model):
        open_paper(tab, base, pid, reading_section="sec-p1-b2")
        tab.when("rd('#p2-b1 .translation p')?.textContent.includes('不规则采样')")
        assert not tab.eval("!!rd('.translate-section')")
        tab.when("rd('#p1-b5 .continuation')?.textContent.includes('不规则采样的影响')")
        tab.eval("rd('#p1-b5 .continuation .source').click()")
        tab.when("rd('#p2-b1.highlight') && rd('#reading-progress').dataset.block==='p2-b1'")
        tab.eval("rd('#p2-b1 .continuation .source').click()")
        tab.when("rd('#p1-b5.highlight') && rd('#reading-progress').dataset.block==='p1-b5'")
        assert tab.eval("rd('#p1-b5 .translation p').textContent==='我们还将研究' && !rd('#p1-b6 .continuation')")
        tab.eval("rd('#toc-list a[href=\"#sec-summary\"]').click()")
        tab.when("rd('#translation-scope')?.innerText.includes('PDF 共 2 页 · 正文第 1–2 页已译')")
        assert tab.eval("rd('#translation-scope').querySelectorAll('a.translation-target').length===3")
        tab.eval("rd('#translation-scope .translation-target[href=\"#p2-b2\"]').click()")
        tab.when("rd('.section-translation')?.innerText.includes('原文范围 p2-b2 至 p2-b3')")
        tab.when("rd('#p2-b3 .original img').naturalWidth && rd('#pdf-map [aria-current=page]').dataset.page==='2'")
        assert not calls
        screenshot(tab, "05-按节补译")
        tab.eval("rd('.translate-section').click()")
        tab.when("rd('.translate-section:enabled')?.textContent==='重试翻译本节'")
        tab.eval("rd('.translate-section').click()")
        tab.when("!rd('.translate-section') && rd('#p2-b3 .translation p')?.textContent.includes('审稿人')")
        tab.eval("rd('#toc-list a[href=\"#sec-p2-b4\"]').click()")
        tab.when("rd('.translate-section:enabled') && rd('#p2-b4 .heading-text').textContent==='8 资助声明'")
        tab.eval("rd('.translate-section').click()")
        tab.when("!rd('.translate-section')")
        assert calls == [["p2-b2", "p2-b3"], ["p2-b2", "p2-b3"], ["p2-b5"]]
        assert next(b["zh"] for b in store.get_blocks(pid) if b["id"] == "p2-b4") == "8 资助声明"
        assert not store.get_blocks(pid)[-1]["zh"]
        tab.eval("rd('#toc-list a[href=\"#sec-summary\"]').click()")
        tab.when("rd('#translation-scope .translation-target')?.textContent.includes('参考文献')")
        tab.eval("rd('#translation-scope .translation-target').click()")
        tab.when("rd('.translate-section:enabled')?.textContent==='翻译参考文献'")
        tab.eval("rd('.translate-section').click()")
        tab.when("!rd('.translate-section') && rd('#translation-scope').textContent.includes('其他章节已补译')")
        assert calls[-1] == ["p2-b6", "p2-b7"]
        assert store.get_paper(pid)["status"] == "to_read"
        assert store.get_summary(pid)["items"][0]["text"] == "保留原摘要"
        assert not tab.errors and not tab.bad_assets, (tab.errors, tab.bad_assets)


if __name__ == "__main__":
    with TemporaryDirectory() as tmp, local_workbench(Path(tmp) / "db.sqlite3") as base:
        with browser(base, Path(tmp) / "downloads") as tab:
            check(tab, base)
    print("Deferred sections browser check passed.")
