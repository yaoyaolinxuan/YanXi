"""Exercise PubMed using synthetic responses, generated PDF and an offline reading model."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import URLError
from urllib.parse import parse_qs

from reading_layout_browser import resize
from reading_position_browser import browser, local_workbench, open_paper, sample_pdf, set_size
from writer_browser import field, page
from tests.library.test_pubmed_search import PMID, PID, URL, article, hits, papers
from backend.library import init_catalog as catalog, paper_store, pubmed_search, paper_pdf
from backend.reading import segment, summary


def respond(req, timeout):
    args = parse_qs(req.data.decode())
    assert req.full_url.startswith("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/")
    if "term" in args:
        term = args["term"][0]
        if term == "unmatched":
            return hits()
        if term == "timeout":
            raise URLError(TimeoutError())
        if term == "community":
            raise URLError("offline")
        if term == PMID + "[pmid]":
            return hits(PMID)
        assert term == "interviews"
        if args["retstart"] == ["10"]:
            return hits("11", start=10, total=11)
        return hits(PMID,*(str(i) for i in range(2,11)),total=11)
    content = []
    for pid in args["id"][0].split(","):
        if pid == PMID:
            content.append(article(title="Community <i>interviews</i> in a park"))
        elif pid != "2":
            content.append(article(pid,doi="",title=f"Illustrative study of sample data {pid}"))
    return papers(*content)


def query(tab, term, message):
    field(tab, "#pubmed-query",term)
    tab.click("#pubmed-search button")
    tab.when(f"q('#pubmed-search').ariaBusy==='false' && q('#pubmed-notice').textContent.includes('{message}')")


def check_keyboard(tab):
    # A sticky dialog header must not obscure focus during reverse keyboard navigation.
    tab.eval("q('#pubmed-query').focus()")
    for mods in (0,8):
        for _ in range(26):
            for kind in ("keyDown","keyUp"):
                tab.cmd("Input.dispatchKeyEvent",type=kind,windowsVirtualKeyCode=9,
                        key="Tab",code="Tab",modifiers=mods)
            assert tab.eval("""(() => {
              const a = document.activeElement;
              if (!a.closest('#pubmed-results')) return true;
              return a.getBoundingClientRect().bottom > q('#pubmed-dialog .actions').getBoundingClientRect().bottom;
            })()""")
    tab.eval("q('#pubmed-dialog').scrollTop=0")


def check(tab, base, db, root, request):
    resize(tab,1370,946)
    page(tab,base,"#overview")
    tab.when("q('#overview:not([hidden]) .ov-search-actions a')")
    assert tab.eval("qa('[data-intake=pubmed]').length===1 && !!q('#papers [data-intake=pubmed]')")
    set_size(tab, 21)
    tab.click("#overview .ov-search-actions a")
    tab.when("q('#papers:not([hidden]) #paper-results .empty')")
    for width in (1024, 1440, 768, 390, 320):
        resize(tab,width)
        rows = tab.eval("new Set(qa('#papers .intake-actions button').map(b=>b.getBoundingClientRect().y)).size")
        assert rows == (2 if width <= 410 else 1), (width, rows)
        assert tab.eval("qa('#papers .intake-actions button').every(b=>b.clientWidth && b.scrollWidth<=b.clientWidth+1)")
        assert tab.eval("document.documentElement.scrollWidth <= innerWidth")
    resize(tab,1370,946)
    set_size(tab, 19)
    tab.click("#papers [data-intake=pubmed]")
    assert request.call_count == 0
    n = len(catalog.list_papers(db))
    assert n == 0
    query(tab,"unmatched","未找到论文")
    query(tab,"timeout","超时")
    query(tab,"interviews","部分题录")
    assert "11 条结果" in tab.eval("q('#pubmed-notice').textContent")
    assert tab.eval("qa('#pubmed-results article').length===10 && !q('#pubmed-results article:nth-child(2) button')")
    assert tab.eval("qa('#pubmed-results article:first-child button').map(b=>b.innerText)") == ["保存题录到论文库"]
    assert tab.eval("q('#pubmed-results a').href") == URL
    assert "下载" not in tab.eval("q('#pubmed-results').innerText")
    tab.click("#pubmed-results summary")
    assert "Offline example." in tab.eval("q('#pubmed-results details').innerText")
    for width in (320,390,768,1024,1440):
        resize(tab,width,810)
        check_keyboard(tab)
    resize(tab,1370,946)
    tab.click("#pubmed-next")
    tab.when("q('#pubmed-next').disabled && q('#pubmed-results').innerText.includes('sample data 11')")
    field(tab,"#pubmed-query","not submitted")
    field(tab,"#pubmed-sort","newest","change")
    tab.click("#pubmed-dialog [data-close]")
    calls = request.call_count
    tab.click("#papers [data-intake=pubmed]")
    tab.when("q('#pubmed-search').ariaBusy==='false' && q('#pubmed-notice').textContent.includes('interviews')")
    assert tab.eval("q('#pubmed-notice').textContent.includes('相关性') && q('#pubmed-query').value==='not submitted'")
    assert request.call_count == calls and tab.eval("document.activeElement===q('#pubmed-query')")
    field(tab,"#pubmed-query","interviews")
    field(tab,"#pubmed-sort","relevance","change")
    tab.click("#pubmed-prev")
    tab.when("q('#pubmed-prev').disabled && q('#pubmed-results').innerText.includes('interviews in a park')")
    assert len(catalog.list_papers(db)) == n
    tab.click("#pubmed-results button","保存题录")
    tab.when("q('#pubmed-results').innerText.includes('已加入论文库')")
    assert not paper_store.has_fulltext(db,PID) and len(catalog.list_papers(db)) == n+1
    query(tab,"PMID: "+PMID,"共 1 条")
    tab.when("qa('#pubmed-results article').length===1 && q('#pubmed-results button')?.textContent==='加入阅读工作台'")
    assert catalog.get_paper(db, PID)["status"] == "unread"
    tab.click("#pubmed-results a","查看题录")
    tab.when("q('#registered-block:not([hidden]) .paper-record-abstract')?.innerText.includes('Strong & stable.')")
    assert tab.eval("q('#registered-block .paper-record-links a').href") == URL
    for word in ("PMID " + PMID, "Illustrative Research", "Ada Example", "2023"):
        assert word in tab.eval("q('#registered-block').innerText")
    assert tab.eval("qa('#registered-block .paper-acquisition-actions button').map(b=>b.innerText)") == ["加入阅读工作台", "上传 PDF"]
    tab.click("#registered-block .paper-access button", "加入阅读工作台")
    tab.when("q('#registered-block .paper-access')?.innerText.includes('待补全文') && q('#registered-block select[data-for-paper]')?.value==='to_read'")
    assert not paper_store.has_fulltext(db,PID)
    file = root / "offline-paper.pdf"
    file.write_bytes(sample_pdf(2))
    assert tab.eval("location.hash.startsWith('#papers?paper=') && !!q('nav a[href=\"#papers\"][aria-current]')")
    tab.attach("#registered-block .paper-import input",file)
    tab.when("q('#registered-block .paper-access')?.innerText.includes('选择处理方式') && q('#registered-block .paper-access a[download]')")
    assert catalog.get_paper(db, PID)["status"] == "to_read"
    tab.click("#registered-block .paper-access a", "选择处理方式")
    tab.eval("window.rd=s=>q('#deep-reader iframe')?.contentDocument?.querySelector(s)")
    tab.when("location.hash.includes('mode=reading') && rd('#prepare-reading:enabled') && rd('#prepare-summary:enabled')")
    assert tab.eval("new URLSearchParams(location.hash.split('?')[1]).get('paper')") == PID
    assert tab.eval("rd('#read-original').innerText.trim()==='阅读全文'")
    tab.eval("rd('#read-original').click()")
    tab.when("q('#paper-reader:not([hidden]) .full-reader-page-heading')")
    assert paper_store.has_fulltext(db,PID)
    original = segment.segment_page
    with (patch.object(segment,"segment_page",lambda path,pid,n,**kw:original(path,pid,n,no_llm=True)),
          patch.object(summary,"call_json",return_value={"items":[
              dict(field=name,text="离线核对",sources=["p1-b2"]) for name in summary.FIELDS]})):
        open_paper(tab,base,PID)
        tab.when("rd('#prepare-summary:enabled')")
        tab.eval("rd('#prepare-summary').click()")
        tab.when("rd('#summary dl')?.textContent.includes('离线核对')")
        # Exercise the asset selected by the reader, independent of its opaque folder.
        tab.eval("rd('#summary a.source').click()")
        tab.when("rd('#p1-b2.highlight img')?.naturalWidth > 0 && rd('#reading-progress').dataset.block === 'p1-b2'")
        assert tab.eval("""(async () => {
            const url = new URL(rd('#p1-b2 img').currentSrc);
            if (url.origin !== location.origin || !url.pathname.endsWith('/img/p1-b2.png')) return false;
            const response = await fetch(url, {mode:'same-origin'});
            return response.ok && response.headers.get('Content-Type').includes('image/png');
        })()""")
    tab.click("nav a","论文库")
    tab.when("q('#papers:not([hidden]) .catalog-row')")
    assert tab.eval("q('.catalog-filters .label').getBoundingClientRect().height<=45")
    assert tab.eval("new Set(qa('.catalog-filters [data-intake]').map(b=>b.getBoundingClientRect().y)).size===1")
    field(tab,"#paper-type","article","change")
    field(tab,"#paper-source","pubmed","change")
    field(tab,"#paper-status-filter","to_read","change")
    field(tab,"#paper-from","2023")
    field(tab,"#paper-to","2023")
    field(tab,"#paper-venue","Illustrative")
    tab.when("qa('#paper-results .catalog-row').length===1 && q('#paper-results').textContent.includes('interviews in a park')")
    catalog.set_paper_status(db,PID,"skimmed")
    catalog.set_trashed(db,PID,True)
    calls = request.call_count
    tab.click("#papers [data-intake=pubmed]")
    tab.when("q('#pubmed-results button')?.innerText==='从回收站恢复'")
    assert request.call_count == calls
    tab.click("#pubmed-results button","恢复")
    tab.when("q('#pubmed-results').textContent.includes('已恢复原记录')")
    assert catalog.get_paper(db,PID)["status"] == "skimmed" and paper_store.has_fulltext(db,PID)
    resize(tab,390,844)
    query(tab,"community","离线")
    assert "阅读原文" in tab.eval("q('#pubmed-results').innerText")
    tab.click("#pubmed-results summary")
    assert tab.eval("q('#pubmed-dialog').scrollWidth <= q('#pubmed-dialog').clientWidth")
    resize(tab,320,640)
    assert tab.eval("q('#pubmed-dialog').scrollWidth <= q('#pubmed-dialog').clientWidth")
    tab.click("#pubmed-dialog [data-close]")
    tab.click("#papers [data-intake=arxiv]")
    assert tab.eval("!q('#arxiv-query').value && !q('#arxiv-results article')")
    tab.click("#arxiv-dialog [data-close]")
    tab.click("#papers [data-intake=pubmed]")
    tab.when("q('#pubmed-results').innerText.includes('阅读原文')")
    tab.click("#pubmed-results a","阅读原文")
    tab.when("q('#paper-reader:not([hidden]) .full-reader-page-heading')")
    assert not tab.errors and not tab.bad_assets,(tab.errors,tab.bad_assets)


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        db = root/"pubmed.sqlite"
        with (patch.dict(os.environ, YANXI_PUBMED_EMAIL=""),
              patch.object(pubmed_search,"urlopen",side_effect=respond) as request,
              patch.object(paper_pdf,"download_pdf",side_effect=AssertionError("No PubMed PDF download")) as download,
              local_workbench(db) as base, browser(base, root/"downloads") as tab):
            check(tab,base,db,root,request)
            download.assert_not_called()
    print("PubMed keyword, PMID, pagination, partial data, metadata, local PDF, reading, filters, recovery and offline checks passed.")
