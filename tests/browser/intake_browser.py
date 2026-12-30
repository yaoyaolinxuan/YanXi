"""Offline end-to-end check of intake and catalog filters in isolated Chrome."""
import base64
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from reading_browser import local_workbench
from writer_cdp import browser
from tests.library.test_arxiv_search import atom, ID
from tests.library.test_paper_store import example_pdf
from backend.library import arxiv_search, discovery, init_catalog, paper_pdf, paper_store, server
from backend.shared import profile


def capture(tab, name):
    directory = os.environ.get("INTAKE_SCREENSHOTS")
    if directory:
        path = Path(directory)
        path.mkdir(exist_ok=True, parents=True)
        data = tab.cmd("Page.captureScreenshot", format="png")["data"]
        (path / (name + ".png")).write_bytes(base64.b64decode(data))


def check(tab, base, root, db):
    count = len(init_catalog.list_papers(db))
    assert count == 0
    tab.cmd("Page.navigate", url=base + "/#source")
    tab.when("document.querySelector('#desk-head:not([hidden]) #from-library')")
    tab.eval("window.q=s=>document.querySelector(s); window.qa=s=>[...document.querySelectorAll(s)]")
    tab.when("q('#deep-reader iframe')?.contentDocument?.querySelector('#view-papers span')?.textContent==='0'")
    capture(tab, 'reading')
    assert not tab.eval("q('#source [data-intake],#source [data-references],#source [data-multi-search]')")
    tab.click("nav a", "论文库")
    tab.click("#papers [data-intake=batch]")
    assert tab.eval("q('#batch-destination').value==='library'")
    tab.eval("q('#batch-destination').value='reading'")
    directory = root / "sources"
    directory.mkdir()
    body = example_pdf(stamp="arXiv:1502.99992v2 [cs.LG]")
    files = [directory / name for name in ["正文.pdf", "副本.pdf", "损坏.pdf", "更新版.pdf"]]
    for f, data in zip(files, [body, body, b"invalid", example_pdf(stamp="arXiv:1502.99992v3 [cs.LG]")]):
        f.write_bytes(data)
    node = tab.cmd("DOM.getDocument")["root"]["nodeId"]
    picker = tab.cmd("DOM.querySelector", nodeId=node, selector="#batch-files")["nodeId"]
    tab.cmd("DOM.setFileInputFiles", nodeId=picker, files=[str(f) for f in files])
    tab.click("#batch-start")
    tab.when("q('#batch-notice').textContent.includes('已完成')")
    assert tab.eval("qa('#batch-list li').map(e=>e.dataset.status)") == ["imported","duplicate","failed","conflict"]
    assert len(init_catalog.list_papers(db)) == count + 1
    assert sum(p["status"] == "to_read" for p in init_catalog.list_papers(db)) == 1
    assert tab.eval("q('#batch-dialog').open && qa('#batch-list li:first-child a').map(a=>a.innerText)") == ["阅读原文", "选择处理方式"]
    capture(tab, "batch")
    # Selecting a folder must find a PDF inside a nested directory and ignore other files.
    folder = root / "collection"
    (folder / "nested").mkdir(parents=True)
    (folder / "ignore.txt").write_text("not a paper")
    (folder / "nested" / "note.PDF").write_bytes(example_pdf())
    tab.attach("#batch-folder", folder)
    tab.when("q('#batch-notice').textContent.includes('已忽略 1')")
    tab.eval("q('#batch-destination').value='library'")
    tab.click("#batch-start")
    tab.when("q('#batch-notice').textContent.includes('已完成')")
    assert len(init_catalog.list_papers(db)) == count + 2
    assert sum(p["status"] == "to_read" for p in init_catalog.list_papers(db)) == 1
    assert tab.eval("qa('#batch-list li:first-child a').map(a=>a.innerText)") == ["阅读原文", "查看题录"]
    tab.click("#batch-dialog [data-close]")
    tab.click("nav a", "阅读工作台")
    tab.when("q('#deep-reader iframe')?.contentDocument?.querySelectorAll('#paper-list .paper-row').length===1")

    tab.click("nav a", "论文库")
    tab.click("#papers [data-intake=arxiv]")
    tab.eval("q('#arxiv-query').value='photons';q('#arxiv-search').requestSubmit()")
    tab.when("qa('#arxiv-results article').length===3")
    assert tab.eval("qa('#arxiv-results article:first-child button').map(b=>b.textContent)") == [
        "下载到论文库", "下载并加入工作台", "保存题录到论文库"]
    tab.click("#arxiv-results article:nth-child(2) button", "补全题录")
    tab.when("q('#arxiv-results article:nth-child(2)').textContent.includes('已补全')")
    assert len(init_catalog.list_papers(db)) == count + 2
    tab.click("#arxiv-results article:first-child button", "下载并加入工作台")
    tab.when("!q('#arxiv-dialog').open && q('#deep-reader iframe')?.contentDocument?.querySelector('#prepare-reading:not([hidden]):enabled')")
    assert tab.eval("new URLSearchParams(location.hash.split('?')[1]).get('paper')") == "arxiv:" + ID
    assert init_catalog.get_paper(db, "arxiv:" + ID)["status"] == "to_read"
    tab.click("nav a", "论文库")
    tab.click("#papers [data-intake=arxiv]")
    tab.when("q('#arxiv-results article')?.textContent.includes('选择处理方式')")
    assert len(init_catalog.list_papers(db)) == count + 3
    tab.click("#arxiv-results article:nth-child(3) button", "保存题录到论文库")
    tab.when("q('#arxiv-results article:nth-child(3) .intake-options')?.textContent.includes('已加入论文库')")
    assert tab.eval("qa('#arxiv-results article:nth-child(3) button').map(b=>b.textContent)") == [
        "下载到论文库", "下载并加入工作台", "加入阅读工作台"]
    assert not paper_store.has_fulltext(db, "arxiv:1502.99993")
    assert init_catalog.get_paper(db, "arxiv:1502.99993")["status"] == "unread"
    tab.click("#arxiv-results article:nth-child(3) button", "下载到论文库")
    tab.when("q('#arxiv-results article:nth-child(3) .intake-options')?.textContent.includes('阅读原文')")
    assert paper_store.has_fulltext(db, "arxiv:1502.99993")
    assert init_catalog.get_paper(db, "arxiv:1502.99993")["status"] == "unread"
    tab.click("#arxiv-results article:nth-child(3) button", "加入阅读工作台")
    tab.when("q('#arxiv-results article:nth-child(3) .intake-options')?.textContent.includes('已在阅读工作台')")
    assert init_catalog.get_paper(db, "arxiv:1502.99993")["status"] == "to_read"
    assert not list((root / "downloads").iterdir())
    assert len(init_catalog.list_papers(db)) == count + 4
    capture(tab, "arxiv")
    tab.click("#arxiv-results article a", "阅读原文")
    tab.when("q('#paper-reader:not([hidden]) .full-reader-page-heading')")
    tab.click("nav a", "论文库")
    tab.when(f"qa('#paper-results .catalog-row').length==={count+4} && q('#paper-graph .pg-keys button')")
    assert not tab.eval("!!q('#paper-results .public-paper')")
    tab.click("#papers [data-intake=batch]")
    assert tab.eval("q('#batch-destination').value==='library'")
    tab.click("#batch-dialog [data-close]")
    for venue, number in [("Nature", "1502.99994"), ("ICML", "1502.99995")]:
        init_catalog.upsert_paper(db, dict(arxiv_id=number, title="A study in " + venue, short_name=venue,
                                           year=2015, venue=venue))
    # Reenter the catalog to fetch the two records added outside the browser.
    tab.click('header nav a[href="#overview"]')
    tab.when("q('#overview:not([hidden]) [data-count=papers]')?.textContent==='6'")
    tab.click('header nav a[href="#papers"]')
    tab.when("qa('#paper-results .catalog-row').length===6")
    assert tab.eval("q('#paper-from').getBoundingClientRect().y === q('#paper-to').getBoundingClientRect().y")
    capture(tab, "library")
    # Two uploads and two downloads have full text. Two records have only metadata.
    tab.eval("q('#paper-availability').value='record';q('#paper-availability').dispatchEvent(new Event('change'))")
    tab.when("""qa('#paper-results .paper-availability').length === 2 &&
              qa('#paper-results .paper-availability').every(n => n.innerText.includes('仅题录'))""")
    tab.eval("q('#paper-ai-filter').value='pending';q('#paper-ai-filter').dispatchEvent(new Event('change'))")
    tab.when("""q('#paper-availability').value === 'fulltext' && qa('#paper-results .paper-availability').length === 4 &&
              qa('#paper-results .paper-availability').every(n => n.innerText.includes('AI 未处理'))""")
    tab.click("#paper-clear")
    tab.when("qa('#paper-results .catalog-row').length === 6 && !q('#paper-availability').value && !q('#paper-ai-filter').value")
    tab.eval("""q('#paper-type').value='preprint'; q('#paper-source').value='local';
      q('#paper-from').value='2015'; q('#paper-to').value='2015';
      q('#paper-venue').value='arxiv';q('#paper-type').dispatchEvent(new Event('change'))""")
    tab.when("qa('#paper-results .catalog-row').length===1 && q('#paper-results').textContent.includes('预印本')")
    tab.click("#paper-clear")
    tab.when("qa('#paper-results .catalog-row').length===6")
    for value, label in [('article','期刊论文'), ('inproceedings','会议论文')]:
        tab.eval(f"q('#paper-type').value='{value}';q('#paper-type').dispatchEvent(new Event('change'))")
        tab.when(f"qa('#paper-results .catalog-row').length===1 && q('#paper-results').innerText.includes('{label}')")
    tab.cmd("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
    tab.eval("window.scrollTo(0,0)")
    assert tab.eval("document.documentElement.scrollWidth <= 390")
    capture(tab, 'mobile')
    tab.click("#papers [data-intake=arxiv]")
    tab.when("q('#arxiv-dialog').open && qa('#arxiv-results article').length===3")
    assert tab.eval("q('#arxiv-dialog').scrollWidth <= q('#arxiv-dialog').clientWidth")
    capture(tab, 'mobile-arxiv')
    assert not tab.errors, tab.errors
    assert not tab.bad_assets, tab.bad_assets


def main():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        db = root / 'test.sqlite3'
        (root / "default.json").write_text("{}", encoding="utf-8")
        def download(url):
            aid = url.rsplit("/", 1)[1]
            assert aid in (ID, "1502.99993")
            return example_pdf(stamp="arXiv:" + aid + "v1 [cs.LG]"), url, None
        with (patch.object(profile, "CONFIG", root),
              patch.object(init_catalog, "SEED_CSV", root / "papers.csv"),
              patch.object(init_catalog, "load_cache", return_value={}),
              patch.object(discovery, "RECOMMENDATIONS", root / "recommendations.json"),
              patch.object(arxiv_search, "urlopen", side_effect=lambda *a, **kw: atom(ID, "1502.99992", "1502.99993")),
              patch.object(paper_store, "_download_pdf", side_effect=download),
              patch.object(paper_pdf, "download_pdf", side_effect=download),
              patch.object(server.Handler, "log_request"),
              local_workbench(db) as base, browser(base, root / 'downloads') as tab):
            check(tab, base, root, db)
    print("Intake browser check passed.")


if __name__ == "__main__":
    main()

