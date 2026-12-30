"""Exercise the multi-source UI in disposable Chrome, using synthetic provider responses."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from reading_position_browser import browser, local_workbench
from reading_layout_browser import resize
from writer_browser import page, field
from pubmed_browser import respond
from tests.library.test_arxiv_search import atom, ID
from backend.library import arxiv_search, init_catalog as catalog, metadata_sources, pubmed_search, server
from backend.library.materials import Problem


def submit(tab, term):
    field(tab,"#multi-query",term)
    tab.click("#multi-search button")
    tab.when("!q('#multi-notice').textContent.includes('检索中')", seconds=48)
    print(tab.eval("[q('#multi-notice').innerText,q('#multi-facets').innerText,q('#multi-reports').innerText]"))


def fixture():
    calls = []
    def fetch(provider, q, page, sort):
        calls.append(provider)
        if provider == "ieee" and calls.count("ieee") == 1:
            raise Problem(504, "ieee_timeout", "暂时超时")
        title = "Field Notes from Community Interviews"
        doi = "10.1234/alpha.2" if page == 1 else "10.1234/second"
        row = dict(id=provider + (":" + str(80 + page)), doi=doi, title=title, venue="Field Notes",
                   authors=["Alice"], year=2025, abstract="Synthetic citation",
                   source_url="https://doi.org/"+doi, publication_type="article")
        if q == "late arxiv":
            doi = "10.48550/arXiv." + ID
            row.update(id="crossref:99", doi=doi, source_url="https://doi.org/" + doi)
        return dict(total=11, items=[row], has_more=(page == 1), notice="")
    return fetch


def open_dialog(tab, base):
    page(tab, base, "#papers")
    tab.when("q('#papers:not([hidden]) [data-multi-search]') && q('#paper-results .empty')")
    resize(tab,1360,940)
    tab.click("#papers [data-multi-search]")
    tab.when("q('#multi-dialog[open]')")
    assert tab.eval("qa('#multi-providers :checked').length") == 3


def check_late_arxiv(tab, db):
    """A slower arXiv response should leave one downloadable card, including after switching facets."""
    ready = Event()

    def delayed(*args, **kwargs):
        assert ready.wait(20)
        return atom(ID)

    with patch.object(arxiv_search, "urlopen", side_effect=delayed):
        tab.eval("qa('#multi-providers input').forEach(n=>n.checked=['crossref','arxiv'].includes(n.value))")
        field(tab, "#multi-query", "late arxiv")
        tab.click("#multi-search button")
        try:
            tab.when("q('#multi-results article')?.dataset.provider==='crossref'")
        finally:
            ready.set()
        tab.when("q('#multi-results article')?.dataset.provider==='arxiv' && q('#multi-notice').textContent.includes('合并 1 条')")
    assert tab.eval("qa('#multi-results article').length") == 1
    assert tab.eval("qa('#multi-results article button').map(n=>n.textContent)") == [
        "下载到论文库", "下载并加入工作台", "保存题录到论文库"]
    tab.click("#multi-results article button", "保存题录")
    tab.when("q('#multi-results article').textContent.includes('已加入论文库')")
    tab.click("#multi-facets button", "Crossref")
    assert tab.eval("qa('#multi-results article button').map(n=>n.textContent)") == [
        "下载到论文库", "下载并加入工作台", "加入阅读工作台"]
    assert catalog.get_paper(db, "arxiv:" + ID)["status"] == "unread"


def check(tab, base, db, network):
    open_dialog(tab, base)
    tab.when("q('#multi-providers [value=ieee]:enabled')")
    assert not network.called
    n = len(catalog.list_papers(db))
    assert n == 0
    tab.click("#multi-providers [value=ieee]")
    tab.click("#multi-providers [value=wos]")
    submit(tab, "interviews")
    assert tab.eval("q('#multi-reports').textContent.includes('超时')")
    assert tab.eval("q('#multi-notice').textContent.includes('合并 2 条')")
    tab.click("#multi-reports button", "重试")
    tab.when("q('#multi-notice').textContent.includes('合并 3 条')")
    assert tab.eval("qa('#multi-results article').length===11")
    tab.click("#multi-facets button", "Crossref")
    tab.when("qa('#multi-results article').length===1")
    tab.click("#multi-more button", "Crossref")
    tab.when("qa('#multi-results article').length===2")
    # Same titles but different DOIs must not be merged.
    tab.click("#multi-results article button", "保存题录")
    tab.when("q('#multi-results .intake-state').textContent.includes('已保存到')")
    assert len(catalog.list_papers(db)) == n+1
    tab.click("#multi-facets button","Web of Science")
    tab.when("q('#multi-results article').textContent.includes('已加入论文库')")
    pid = next(x["id"] for x in catalog.list_papers(db) if x["doi"]=="10.1234/alpha.2")
    assert catalog.get_paper(db,pid)["status"]=="unread"
    catalog.set_paper_status(db,pid,"deep_read")
    catalog.set_trashed(db,pid,True)
    submit(tab, "interviews")
    tab.click("#multi-facets button","IEEE Xplore")
    tab.click("#multi-results article button", "从回收站恢复")
    tab.when("q('#multi-results .intake-state').textContent.includes('已恢复原记录')")
    assert catalog.get_paper(db,pid)["status"]=="deep_read"
    resize(tab,390,844)
    tab.eval("q('#multi-dialog').scrollTop=0")
    assert tab.eval("q('#multi-dialog').scrollWidth<=q('#multi-dialog').clientWidth")
    tab.click("#multi-close")
    resize(tab,1360,940)
    tab.click("nav a","总览")
    tab.when("q('#overview:not([hidden]) .ov-search-actions a')")
    tab.click("#overview .ov-search-actions a")
    tab.when("q('#papers:not([hidden]) .catalog-row')")
    field(tab,"#paper-source","crossref","change")
    tab.when("qa('#paper-results .catalog-row').length===1")
    tab.click("#papers [data-multi-search]")
    tab.eval("qa('#multi-providers input').forEach(n=>n.checked=false)")
    tab.click("#multi-search button")
    tab.when("q('#multi-notice').innerText.includes('至少选择')")
    check_late_arxiv(tab, db)
    assert not tab.errors, tab.errors
    print("PASS five providers, duplicate DOI, distinct same-title items, recovery, partial failure, retry, paging, filter, 390px")


def main():
    with TemporaryDirectory() as td:
        root = Path(td)
        db = root / "multi.db"
        with (patch.object(server.Handler, "log_request"),
              patch.dict(os.environ, YANXI_PUBMED_EMAIL=""),
              patch.object(arxiv_search, "urlopen", side_effect=lambda *a, **k: atom(ID)),
              patch.object(pubmed_search, "urlopen", side_effect=respond),
              patch.object(metadata_sources, "available", return_value=dict(crossref=True, ieee=True, wos=True)),
              patch.object(metadata_sources, "search", side_effect=fixture()) as network,
              local_workbench(db) as base, browser(base, root / "files") as tab):
            check(tab, base, db, network)


if __name__ == "__main__":
    main()
