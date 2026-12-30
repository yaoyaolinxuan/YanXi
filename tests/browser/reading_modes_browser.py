"""Exercise independent reading actions through the actual job and progress endpoints."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from reading_browser import offline_workbench
from reading_position_browser import add_paper, browser, open_paper, reader, sample_pdf, screenshot
from backend.library import init_catalog, paper_store
from writer_browser import field, page
from backend.reading import components, glossary, pipeline, reviews, segment, store, summary, team, translate


def check_marks(tab, base):
    # Reader and catalog must agree even when a full AI result and to_read coexist.
    tab.eval("""window.q=s=>document.querySelector(s);window.qa=s=>[...document.querySelectorAll(s)];
        window.mark=()=>rd('#statuses button[aria-pressed=true]')?.value;
        window.ai=()=>rd('#ai-progress')?.innerText""")
    tab.when("mark()==='to_read' && ai()==='AI 精读已生成'")
    screenshot(tab, "15-已生成仍待读")
    catalog = tab.new_tab()
    try:
        page(catalog, base, "#papers?q=PatchTST")
        control = "#paper-results select[data-for-paper='arxiv:2211.14730']"
        catalog.when(f"q({json.dumps(control)})?.value==='to_read'")
        tab.eval("rd('#question').value='未发出的问题'; rd('#statuses button[value=deep_read]').click()")
        tab.when("mark()==='deep_read' && ai()==='AI 精读已生成'")
        catalog.when(f"q({json.dumps(control)})?.value==='deep_read'")
        field(catalog, control, "unread", "change")
        tab.when("mark()==='unread' && ai()==='AI 精读已生成'")
        assert tab.eval("rd('#question').value") == "未发出的问题"
        assert not catalog.errors and not catalog.bad_assets
    finally:
        catalog.socket.close()
        tab.cmd("Page.bringToFront")
    tab.eval("rd('#read-original').click()")
    control = "#paper-reader:not([hidden]) select[data-for-paper='arxiv:2211.14730']"
    tab.when(f"q({json.dumps(control)})?.value==='unread' && q('#paper-reader .paper-access').innerText.includes('AI 精读已生成')")
    field(tab, control, "skimmed", "change")
    tab.when("q('#paper-reader .paper-status [role=status]').innerText==='已保存'")
    tab.click("#paper-reader .full-reader-back")
    tab.when("!q('#deep-reader').hidden && mark()==='skimmed' && ai()==='AI 精读已生成'")
    tab.eval("rd('#statuses button[value=to_read]').click()")
    tab.when("mark()==='to_read' && ai()==='AI 精读已生成'")
    tab.eval("rd('#library-link').click()")
    tab.when("""rd('.paper-link[href*="2211.14730"] small')?.innerText.includes('个人阅读标记「待读」') &&
             rd('.paper-link[href*="2211.14730"] .ai-progress')?.innerText==='AI 精读已生成'""")
    tab.eval("location.hash='#source?mode=original&groupBy=topic'")
    tab.when("""q('.reading-home__card[href*="2211.14730"]')?.innerText.includes('AI 精读已生成') &&
             q('.reading-home select[data-for-paper="arxiv:2211.14730"]')?.value==='to_read'""")
    tab.click("nav a","总览")
    tab.when("q('#overview:not([hidden]) [data-count=ai_full]')?.textContent==='1' && q('[data-count=deep_read]').textContent==='0'")
    tab.click(".ov-stats a[data-ai=full]")
    tab.when("q('#paper-ai-filter').value==='full' && qa('#paper-results .catalog-row').length===1 && q('#paper-results').innerText.includes('PatchTST')")
    field(tab, "#paper-status-filter", "deep_read", "change")
    tab.when("q('#paper-count').innerText==='0 篇论文'")
    field(tab, "#paper-status-filter", "to_read", "change")
    tab.when("q('#paper-count').innerText==='1 篇论文' && q('#paper-results').innerText.includes('AI 精读已生成')")
    screenshot(tab, "15-组合筛选")
    field(tab, "#paper-results select[data-for-paper]", "deep_read", "change")
    tab.when("q('#paper-count').innerText==='0 篇论文'")
    tab.click("nav a","总览")
    tab.when("q('#overview:not([hidden]) [data-count=deep_read]')?.textContent==='1' && q('[data-count=ai_full]').textContent==='1'")
    tab.click(".ov-stats a[data-status=deep_read]")
    tab.when("q('#paper-status-filter').value==='deep_read' && !q('#paper-ai-filter').value && q('#paper-count').innerText==='1 篇论文'")
    assert tab.eval("q('#paper-results').innerText.includes('AI 精读已生成')")


def check(tab, base):
    init_catalog.upsert_paper(team.db_path, dict(arxiv_id="2211.14730", title="PatchTST", short_name="PatchTST", venue="arXiv", year=2022))
    trace = []
    release = Event()

    def classify(prompt, schema, **kwargs):
        trace.append("segment")
        ids = [json.loads(line)["id"] for line in prompt.splitlines() if line.startswith('{"id": "r')]
        return {"groups":[{"members":[i], "kind":"text", "caption":[]} for i in ids]}

    def make_summary(prompt, schema):
        trace.append("summary")
        assert release.wait(12)
        return {"items":[{"field":field, "text":"离线示例摘要", "sources":["p1-b2"]} for field in summary.FIELDS]}

    def translate_page(prompt, schema, **kwargs):
        data = json.loads(prompt.splitlines()[-1])
        trace.append("translate")
        return {"blocks":[{"id":b["id"], "zh":"测试译文", "notes":[]} for b in data["blocks"]]}

    with (patch.object(segment, "call_json", classify),
          patch.object(summary, "call_json", make_summary),
          patch.object(glossary, "call_json", lambda *a: trace.append("glossary") or {"terms":[]}),
          patch.object(translate, "call_json", translate_page),
          patch.object(reviews, "run", lambda *a, **kw: trace.append("review") or "离线"),
          patch.object(components, "generate", return_value=[]),
          patch.object(components, "extract", lambda *a: trace.append("components"))):
        first = "arxiv:2211.14730"
        pdf = sample_pdf(2, "arXiv:2211.14730v2 [cs.LG]")
        # A fresh import from a metadata-only catalog card must be inert, including on reload.
        with (patch.object(paper_store, "_download_pdf", return_value=(pdf, "https://arxiv.org/pdf/2211.14730", None)) as fetch,
              patch.object(team, "prepare", side_effect=AssertionError("implicit preparation")) as prepare):
            tab.cmd("Page.navigate", url=base + "/#papers?q=PatchTST")
            card = "#paper-results .catalog-row:has(select[data-for-paper='arxiv:2211.14730'])"
            tab.click(card + " button", "加入阅读工作台")
            tab.when(f'document.querySelector("{card} select")?.value==="to_read"')
            tab.click(card + " button", "下载全文")
            tab.click(card + " a", "选择处理方式")
            reader(tab, first)
            tab.when("rd('#prepare-actions:not([hidden])') && rd('#summary').innerText.includes('尚未启动处理')")
            assert tab.eval("[...rd('#prepare-actions').querySelectorAll('button:enabled')].map(b=>b.innerText)") == ["仅摘要", "仅翻译", "精读"]
            tab.cmd("Emulation.setDeviceMetricsOverride", width=390, height=720, deviceScaleFactor=1, mobile=True)
            tab.eval("window.beforeReload = true")
            tab.cmd("Page.reload")
            tab.when("!window.beforeReload && document.querySelector('#deep-reader iframe')")
            reader(tab, first)
            tab.when("rd('#prepare-actions:not([hidden])') && rd('#prepare-summary:not([hidden]):enabled')")
            tab.when("""[...rd('#prepare-actions').children].every(b=>{
                const r=b.getBoundingClientRect(), frame=frameEl().getBoundingClientRect();
                return r.width && r.top>=0 && r.bottom<=rw().innerHeight && frame.top+r.bottom<=innerHeight;
            })""")
            screenshot(tab, "14-窄屏导入选择")
            tab.cmd("Emulation.clearDeviceMetricsOverride")
            tab.when("rd('#ai-progress').innerText==='AI 未处理' && rd('#statuses [aria-pressed=true]').value==='to_read'")
            assert fetch.call_count == 1 and not prepare.called
            assert not pipeline.job_snapshot(first)["started_at"] and not trace
        tab.when("rd('#prepare-summary:enabled')?.innerText==='仅摘要' && rd('#prepare-translate:enabled')?.innerText==='仅翻译'")
        assert tab.eval("""!rd('.paper-head [data-prepare]') &&
            rd('.summary #prepare-reading.primary')?.innerText==='精读' &&
            [...rd('.summary #prepare-actions').querySelectorAll('button')].every(b=>b.offsetWidth)""")
        screenshot(tab, "14-独立处理入口")
        try:
            tab.eval("rd('#prepare-summary').click();rd('#prepare-summary').click();rd('#prepare-translate').click()")
            tab.when("rd('#job-progress').innerText.includes('仅摘要') && rd('#progress-label').textContent.includes('正在生成摘要')")
            assert tab.eval("rd('#prepare-actions').hidden && rd('#summary').innerText.includes('正在生成摘要')")
            assert "翻译完成后" not in tab.eval("rd('#summary').textContent")
            assert tab.eval("rd('#review-retry').disabled")
            assert tab.eval("rd('#ai-progress').innerText==='AI 处理中' && rd('#statuses [aria-pressed=true]').value==='to_read'")
            assert trace == ["segment","segment","summary"]
            screenshot(tab, "14-摘要任务与阅读位置")
        finally:
            release.set()
        tab.when("rd('#summary dl')?.innerText.includes('离线示例摘要') && rd('#prepare-translate:enabled') && rd('#prepare-summary').disabled")
        assert tab.eval("rd('#prepare-summary').hidden && rd('#ai-progress').innerText==='AI 已有摘要'")
        assert tab.eval("rd('#prepare-translate').getBoundingClientRect().bottom <= rd('#summary dl').getBoundingClientRect().top")
        assert not any(row["zh"] for row in store.get_blocks(first))
        tab.eval("rd('#prepare-translate').click()")
        tab.when("rd('#prepare-translate:disabled')?.textContent==='正文已翻译'")
        assert tab.eval("rd('#summary dl').innerText.includes('离线示例摘要')")
        assert tab.eval("rd('#ai-progress').innerText==='AI 已有摘要和译文'")
        assert trace == ["segment","segment","summary","glossary","translate","translate"]
        tab.eval("rd('#prepare-reading').click()")
        tab.when("rd('#prepare-reading').hidden && rd('#prepare-actions').hidden && rd('#job-progress').hidden")
        assert trace[-1] == "review" and len(trace) == 7
        check_marks(tab, base)
        assert len(trace) == 7  # changing marks and views started no work
        trace.clear()
        second = add_paper(1, prepare=False)
        open_paper(tab, base, second)
        with patch.object(translate, "call_json", side_effect=RuntimeError("模拟服务短暂离线")):
            tab.eval("rd('#prepare-translate').click()")
            tab.when("rd('#prepare-translate:enabled').textContent==='重试翻译'")
            assert not store.get_summary(second)
            assert tab.eval("rd('#ai-progress').innerText==='AI 处理失败'")
        tab.eval("rd('#prepare-translate').click()")
        tab.when("rd('#prepare-translate').textContent==='正文已翻译' && rd('#prepare-summary:enabled')")
        assert tab.eval("rd('#prepare-translate').hidden && rd('#summary').innerText.includes('正文已翻译')")
        assert not store.get_summary(second)
        assert tab.eval("rd('#ai-progress').innerText==='AI 正文已翻译' && rd('#statuses [aria-pressed=true]').value==='to_read'")
        with patch.object(summary, "call_json", side_effect=RuntimeError("模拟摘要服务短暂离线")):
            tab.eval("rd('#prepare-summary').click()")
            tab.when("rd('.summary #prepare-summary:enabled')?.innerText==='重试摘要' && rd('#prepare-summary').offsetWidth")
            assert not store.get_summary(second) and all(row["zh"] for row in store.get_blocks(second))
        tab.eval("rd('#prepare-summary').click()")
        tab.when("rd('#summary dl')?.innerText.includes('离线示例摘要')")
        assert trace == ["segment","glossary","translate","summary"]
        assert not tab.errors and not tab.bad_assets, (tab.errors, tab.bad_assets)


if __name__ == "__main__":
    with TemporaryDirectory() as tmp, offline_workbench(Path(tmp) / "db.sqlite3") as base:
        with browser(base, Path(tmp) / "downloads") as tab:
            check(tab, base)
    print("Independent reading actions, stage reuse and retry browser check passed.")
