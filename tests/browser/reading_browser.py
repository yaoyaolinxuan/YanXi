"""Run python -X utf8 tests/browser/reading_browser.py to check the unified reader in local Chrome."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
from unittest.mock import patch

import uvicorn

from writer_cdp import browser, wait

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from backend.reading import pipeline, qa, segment, store, team
import pymupdf
from backend.library import init_catalog, paper_store, discovery
from backend.shared import profile
from backend.shared import jobs
from backend.workbench import create_app

QUESTION = "Which passage is this?"



def prepare_offline(paper_id, pdf, prepare, mode=None):
    """Use a real page and its crops, and prefill the answer cache so no model is needed."""
    prepare(False)
    blocks = [b for n in range(1,9) for b in segment.segment_page(pdf, paper_id, n, no_llm=True)]
    for block in blocks:
        block["zh"] = "本页描述项目取材范围。"
    store.replace_blocks(paper_id, blocks)
    evidence = next(block for block in blocks if block["page"] == 8 and block["kind"] == "text")
    store.set_summary(paper_id, {"paper_id":paper_id, "items":[{"field":"method", "text":"按街区整理访谈资料", "sources":[evidence["id"]]}]})
    answer = {"answer": evidence["en"], "sources": [evidence["id"]]}
    model = team.models.effective("reading")
    key = qa.cache_key(store.get_blocks(paper_id), QUESTION)
    (pdf.parent / store.qa_cache_filename()).write_text(json.dumps({model: {key: answer}}), encoding="utf-8")
    team.mark_complete(pdf)


@contextmanager
def local_workbench(database):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        config = uvicorn.Config(create_app(database), host="127.0.0.1", port=port,
                                access_log=False, log_level="warning")
        runner = uvicorn.Server(config)
        worker = threading.Thread(target=runner.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            wait(lambda: runner.started)
            yield f"http://127.0.0.1:{port}"
        finally:
            runner.should_exit = True
            worker.join(15)
            assert not worker.is_alive(), "Local workbench did not stop"


@contextmanager
def offline_workbench(database):
    # A fresh public profile, with no private catalog, preferences or model calls.
    root = Path(database).parent
    (root / "default.json").write_text("{}", encoding="utf-8")
    with (patch.object(profile, "CONFIG", root),
          patch.object(init_catalog, "SEED_CSV", root / "papers.csv"),
          patch.object(init_catalog, "load_cache", return_value={}),
          patch.object(discovery, "RECOMMENDATIONS", root / "recommendations.json"),
          patch("backend.shared.codex_models.CodexCLI.status", return_value=(None, False)),
          patch("backend.shared.codex_models.CodexCLI.complete", side_effect=AssertionError("Unexpected model call")) as model,
          patch("backend.reading.review_fetch._get", side_effect=AssertionError("Unexpected OpenReview request")) as reviews):
        with local_workbench(database) as base:
            yield base
        model.assert_not_called()
        reviews.assert_not_called()


def prepare_library(database):
    with pymupdf.open() as doc:
        doc.set_metadata({"title": "Oral History and Archives"})
        for i in range(1, 9):
            doc.new_page().insert_text((60, 120), f"Our archive contains interviews from district {i}.")
        task = paper_store.enqueue_import(database, doc.tobytes(), filename="Archives.pdf", destination="library")
    wait(lambda: jobs.get_task(database, task["id"])["status"] == "succeeded")


def check_research_card(tab):
    panel = "#paper-list .paper-row .research-panel"
    dialog = "dialog.research-dialog[open]"
    tab.when(f"reading('{panel} .research-rating')?.offsetWidth > 0")
    assert tab.eval("[...reading('.research-bar').children].map(b=>b.textContent)") == ["精简", "详细"]
    assert tab.eval(f"reading('{panel} .research-idea').textContent.includes('history')")
    tab.eval(f"reading('{panel} .research-rating').click()")
    tab.when(f"reading('{dialog}')?.querySelectorAll('tbody tr').length === 4")
    table = f"reading('{dialog} table')"
    values = tab.eval(f"Array.from({table}.rows).slice(1).map(r => parseInt(r.cells[1].textContent, 10))")
    assert sum(values[:-1]) == values[-1] and 0 <= values[-1] <= 100
    assert values[0] == 30
    assert "口述史" in tab.eval(f"reading('{dialog} .research-sub').textContent")
    tab.eval(f"reading('{dialog} .research-close').click()")
    tab.when(f"!reading('{dialog}')")

    def select_option(label):
        tab.eval("if(!reading('.desk-display').open) reading('.desk-display summary').click()")
        tab.eval("[...reading('.research-bar').querySelectorAll('button')]"
                 f".find(b => b.textContent.trim() === '{label}').click()")

    assert tab.eval("reading('.research-bar [aria-pressed=true]').textContent") == "详细"
    select_option("精简")
    tab.when(f"!reading('{panel} .research-detail')?.getClientRects().length")
    select_option("详细")
    tab.when(f"reading('{panel} .research-detail')?.getClientRects().length > 0")
    tab.when(f"reading('{panel} .research-chip')?.offsetWidth > 0")
    method = tab.eval(f"reading('{panel} .research-chip').textContent.trim()")
    assert method
    tab.eval(f"reading('{panel} .research-chip').click()")
    tab.when(f"reading('{dialog}')?.textContent.includes({json.dumps(method)})")
    tab.eval(f"reading('{dialog} .research-close').click()")
    tab.when(f"!reading('{dialog}')")
    select_option("精简")
    tab.when(f"!reading('{panel} .research-detail')?.getClientRects().length")


def check_reader(tab, base):
    tab.cmd("Page.navigate", url=base + "/#source?mode=reading")
    tab.when("document.querySelector('#deep-reader iframe')")
    tab.eval("window.reading = selector => document.querySelector('#deep-reader iframe')?.contentDocument?.querySelector(selector)")
    tab.when("reading('#view-papers span')?.textContent==='0'")
    tab.click("#from-library")
    tab.click("#membership-list input")
    tab.click("#paper-membership [data-save]")
    tab.when("reading('#paper-list .paper-link')?.textContent.includes('Archives')")
    tab.eval("reading('body').ownerDocument.defaultView.YanXiProfile={name:'口述史',keywords:['history']}")
    tab.eval("reading('.desk-display summary').click(); reading('.research-bar button:last-child').click()")
    check_research_card(tab)
    # No field-specific bonus. A placeholder or a wrong reference never counts as a finding.
    assert tab.eval("""(async () => {
      const {assess,currentInsight}=await import('/reading/research.js');
      const {getEvidence}=await import('/reading/research-data.js');
      window.YanXiProfile={keywords:[]};
      const article={title:'Coastal Communities',blocks:[{id:'p1-b1',page:1,en:'A report'}]};
      const basic=assess(currentInsight(article));
      if (basic.total !== assess(currentInsight({title:'Archive Studies'})).total) return false;
      const score=async (text,sources) => {
        const data=await getEvidence({...article,summary:{items:[{field:'result',text,sources}]}});
        return assess(currentInsight(article,data),data).rows[3][1];
      };
      return await score('论文未报告',[])===0 && await score('结论',['p9-b1'])===0
        && await score('结论',['p1-b1'])===20;
    })()""")
    tab.eval("reading('#paper-list .paper-link').click()")
    tab.when("reading('#reader:not([hidden])') && reading('#prepare-reading:not([hidden])')")
    tab.eval("reading('#prepare-reading').click()")
    tab.when("reading('#prepare-reading[hidden]') && reading('#toc-list a[href*=page]')", 30)
    tab.when("reading('#pdf-map')?.offsetWidth > 0 && reading('#map-pages [data-page=\"8\"]')")
    tab.eval("reading('#map-toggle').click()")
    tab.when("reading('#map-pages').hidden && reading('#map-toggle').ariaExpanded === 'false'")
    tab.eval("reading('#map-toggle').click()")
    tab.when("!reading('#map-pages').hidden && reading('#map-toggle').ariaExpanded === 'true'")
    tab.eval("reading('#map-pages [data-page=\"8\"]').click()")
    tab.when("reading('#pages [data-page=\"8\"] .block.highlight:focus')")
    tab.eval("reading('#toc-list a[href*=summary]').click()")
    tab.when("reading('#pdf-map')?.offsetWidth > 0 && !reading('#map-pages [aria-current=page]')")
    tab.eval("reading('#qa-open').click()")
    tab.when("reading('.qa-open #pdf-map')?.offsetWidth === 0")
    tab.eval(f"reading('#question').value={json.dumps(QUESTION)}; reading('#question-form').requestSubmit()")
    tab.when("reading('#qa-history a.source')")
    tab.eval("reading('#qa-history a.source').click()")
    tab.when("reading('.block.highlight img')?.naturalWidth > 0")
    tab.when("location.hash.includes('block=p8-b')")
    tab.eval("reading('#qa-close').click()")
    tab.when("reading('#map-pages [aria-current=page][data-page=\"8\"] .map-mark')?.offsetWidth > 0")
    tab.eval("reading('.block.highlight .more').click(); reading('#material-menu').click()")
    tab.when("reading('a.saved-material')")
    tab.eval("reading('a.saved-material').click()")
    source = "#library-results a[href*='#source?'][href*='reading-']"
    tab.when(f"location.hash.startsWith('#library?saved=') && document.querySelector({json.dumps(source)})")
    tab.click(source)
    tab.when("document.querySelector('#registered-block:not([hidden]) [data-source-block^=reading-] img')?.naturalWidth > 0")
    tab.when("document.querySelector('#registered-block .reader-translation')?.textContent.trim().length > 0")

    assert not tab.errors, tab.errors


def main():
    with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"NO_PROXY": "localhost,127.0.0.1"}):
        root = Path(directory)
        with (patch.object(pipeline, "start_upload", prepare_offline),
              patch("backend.shared.codex_models.WorkbenchModels.reading", side_effect=AssertionError("离线验收应复用模型缓存")),
              offline_workbench(root / "test.sqlite3") as base):
            prepare_library(root / "test.sqlite3")
            with browser(base, root / "downloads") as tab:
                check_reader(tab, base)
    print("Unified reading browser check passed.")


if __name__ == "__main__":
    main()
