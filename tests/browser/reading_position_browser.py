"""Check reading memory in a disposable workbench using generated PDFs and no external calls."""
import base64
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode

import pymupdf

from reading_browser import browser, offline_workbench as local_workbench
from backend.library import init_catalog
from backend.reading import pipeline, segment, store, team


def set_size(tab, px):
    tab.eval(f"""(() => {{
        const input=document.querySelector('#font-size');
        input.value = {px};
        for(const type of ['input','change']) input.dispatchEvent(new Event(type, {{bubbles:true}}));
    }})()""")


def screenshot(tab, name):
    if directory := os.getenv("NIGHT_SHOTS"):
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        (target / (name + ".png")).write_bytes(base64.b64decode(tab.cmd("Page.captureScreenshot")["data"]))


def sample_pdf(count, stamp=""):
    with pymupdf.open() as doc:
        for n in range(1, count + 1):
            page = doc.new_page()
            page.insert_text((64, 84), stamp or f"{n}  Forecast horizons", fontsize=15)
            for j in range(4):
                page.insert_text((64, 180 + 143 * j),
                                 f"Experiment {n}.{j + 1}    |    Forecasting at different horizons\n"
                                 "We compare the same model on fixed train and test windows.\n"
                                 "Each line reports an independent run on the synthetic series.", fontsize=11)
        doc.set_metadata({"title": "Forecasting at Different Horizons" if count > 1 else "Single Page Example"})
        return doc.tobytes()


def add_paper(count, stamp="", prepare=True):
    pdf = sample_pdf(count, stamp)
    paper = team.import_pdf(SimpleNamespace(filename="sample.pdf", file=BytesIO(pdf)))

    def offline(pid, path, install):
        install(False)
        rows = []
        for i in range(1, count + 1):
            part = segment.segment_page(path, pid, i, no_llm=True)
            assert len(part) == 5, [b["en"] for b in part]
            for index, row in enumerate(part):
                row["kind"] = "text"
                row["zh"] = (f"实验 {i}.{index}　不同预测长度的对比\n"
                             "在固定的训练窗口和测试窗口内对比同一模型。每行结果均来自合成序列上的一次独立运行。"
                             if index else f"第 {i} 组　预测长度")
            rows.extend(part)
        store.replace_blocks(pid, rows)
        store.set_summary(pid, {"paper_id": pid, "items": [
            {"field": "problem", "text": "预测长度如何影响模型误差？", "sources": [f"p{count}-b2"]}]})
        team.mark_complete(path)

    if prepare:
        with patch.object(pipeline, "start_upload", offline):
            team.prepare(paper)
    return paper


def open_paper(tab, base, pid, **kwargs):
    route = "#source?" + urlencode(dict(mode="reading", paper=pid, **kwargs))
    tab.cmd("Page.navigate", url=base + "/" + route)
    reader(tab, pid)


def reader(tab, pid):
    tab.when("document.querySelector('#deep-reader iframe')?.contentDocument?.querySelector('#reader:not([hidden])')")
    tab.eval("""window.frameEl=()=>document.querySelector('#deep-reader iframe');
        window.rd=s=>frameEl()?.contentDocument?.querySelector(s);
        window.rw=()=>frameEl()?.contentWindow""")
    tab.when(f"new URL(rw().location.href).searchParams.get('paper') === {json.dumps(pid)} && rd('#reader:not([hidden])')")


def check_position(tab, base):
    first, other, empty = add_paper(3), add_paper(1), add_paper(2, prepare=False)
    open_paper(tab, base, first)
    tab.when("rd('#reading-progress:not([hidden])') && !rd('#reading-resume') && !rd('.summary').hidden")
    assert tab.eval("rd('#reading-start').textContent==='开始阅读'")
    tab.eval("rd('#toc-list a[href=\"#sec-page-2\"]').click()")
    tab.when("rd('#pages [data-page=\"2\"]') && rd('#reading-location').innerText.includes('2 / 3')")
    tab.eval("rd('#p2-b3').scrollIntoView({block:'start'})")
    tab.when("rd('#reading-progress').dataset.block==='p2-b3'")
    tab.cmd("Page.reload")
    reader(tab, first)
    tab.when("rd('#p2-b3.highlight') && rd('#reading-progress').dataset.block==='p2-b3'")
    tab.when("rd('#pdf-map [aria-current=page]')?.dataset.page==='2'")
    screenshot(tab, "03-正文位置")
    open_paper(tab, base, other)
    tab.when("!rd('#reading-resume') && rd('#reading-start').textContent==='开始阅读'")
    tab.eval("rd('#reading-start').click()")
    tab.when("rd('#p1-b1.highlight') && rd('#reading-location').innerText.includes('1 / 1')")
    tab.eval("rd('#p1-b4 .block-id').click()")
    tab.when("rd('#reading-progress').dataset.block==='p1-b4'")
    # Ordinary list navigation carries neither a block nor a page number.
    tab.eval("rd('#library-link').click()")
    link = f"""rd('a.paper-link[href="?{urlencode(dict(paper=first))}"]')"""
    tab.when(link)
    tab.eval(f"{link}.click()")
    reader(tab, first)
    tab.when("rd('#p2-b3.highlight') && rd('#reading-progress').dataset.block==='p2-b3' && location.hash.includes('block=p2-b3')")
    tab.when("rd('#pdf-map [aria-current=page]')?.dataset.page==='2'")
    assert tab.eval("!rd('#reading-resume') && rd('#reading-start').textContent==='回到开头'")
    set_size(tab, 21)
    tab.when("rd('#p2-b3').getBoundingClientRect().top>=rd('#reading-progress').offsetHeight-1 && rd('#p2-b3').getBoundingClientRect().top<rw().innerHeight")
    screenshot(tab, "03-自动返回原段落")
    tab.eval("rd('#reading-start').click()")
    tab.when("rd('#p1-b1.highlight') && rd('#reading-progress').dataset.block==='p1-b1'")
    open_paper(tab, base, first, block="p3-b3")
    tab.when("rd('#p3-b3.highlight') && rd('#reading-progress').dataset.block==='p3-b3'")
    open_paper(tab, base, first, page=2)
    tab.when("rd('#p2-b1.highlight')")
    open_paper(tab, base, other, ask=1)
    tab.when("rd('#qa-open')?.ariaExpanded==='true' && !rd('.summary').hidden")
    assert tab.eval("rd('#reading-progress').dataset.block==='p1-b4'")
    open_paper(tab, base, first, reviews=1, reading_section="sec-review")
    tab.when("!rd('.review').hidden && rd('#reading-progress').dataset.block==='p2-b1'")
    open_paper(tab, base, other, reading_section="sec-summary")
    tab.when("rd('#reading-progress').dataset.block==='p1-b4' && !rd('.summary').hidden")
    tab.eval("rd('#summary a.source').click()")
    tab.when("rd('#p1-b2.highlight') && rd('#reading-progress').dataset.block==='p1-b2'")
    open_paper(tab, base, empty)
    tab.when("rd('#reading-progress').hidden && !rd('#prepare-reading').hidden")
    # Re-use a canonical ID but replace the PDF content while the page is open.
    init_catalog.upsert_paper(team.db_path, dict(arxiv_id="2205.13504", title="Versioned study",
                                                short_name="Study", year=2022, venue="arXiv"))
    revised = add_paper(2, "arXiv:2205.13504v1 [cs.LG]")
    assert revised == "arxiv:2205.13504"
    open_paper(tab, base, revised, block="p2-b3")
    tab.when("rd('#p2-b3.highlight') && history.state?.reader?.scope")
    assert add_paper(2, "arXiv:2205.13504v2 [cs.LG]") == revised
    tab.cmd("Page.reload")
    reader(tab, revised)
    tab.when("!rd('.summary').hidden && !rd('#reading-progress').dataset.block")
    tab.eval("rd('#reading-start').click();rd('#p1-b3 .block-id').click()")
    tab.when("rd('#reading-progress').dataset.block==='p1-b3'")
    assert add_paper(4, "arXiv:2205.13504v3 [cs.LG]") == revised
    tab.eval("rw().watchJob()")
    tab.when("!rd('.summary').hidden && !rd('#reading-progress').dataset.block")
    tab.when("rd('#map-pages').childElementCount===4 && !location.hash.includes('block=')")
    assert store.get_paper(first)["status"] == store.get_paper(other)["status"] == "to_read"
    assert not tab.errors and not tab.bad_assets, (tab.errors, tab.bad_assets)
    return first


def main():
    with TemporaryDirectory() as tmp, local_workbench(Path(tmp) / "db.sqlite3") as base:
        with browser(base, Path(tmp) / "downloads") as tab:
            check_position(tab, base)
    print("Reading position browser check passed.")


if __name__ == "__main__":
    main()
