"""Exercise metadata, pending downloads and explicit imports in an isolated browser."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from writer_browser import field, page
from reading_browser import offline_workbench
from reading_position_browser import screenshot, browser, sample_pdf
from tests.library.test_arxiv_search import ID, PID, atom
from backend.library import arxiv_search, init_catalog, paper_store, server
from backend.reading import pipeline


def check(tab, base, db):
    tab.cmd("Page.navigate", url=base + "/#source")
    tab.when("document.querySelector('#deep-reader iframe')")
    tab.eval("""window.q=s=>document.querySelector(s);window.qa=s=>[...document.querySelectorAll(s)];
        window.rd=s=>q('#deep-reader iframe')?.contentDocument?.querySelector(s)""")
    tab.when("rd('#view-papers span')?.innerText==='0'")
    init_catalog.upsert_paper(db, dict(arxiv_id="2211.14730", title="PatchTST", short_name="PatchTST", venue="arXiv", year=2022))
    before = len(init_catalog.list_papers(db))
    tab.click("nav a", "论文库")
    tab.click("#papers [data-intake=arxiv]")
    tab.eval("q('#arxiv-query').value='photons'; q('#arxiv-search').requestSubmit()")
    tab.click("#arxiv-results button", "保存题录到论文库")
    tab.click("#arxiv-results a", "查看题录")
    tab.when("q('#papers:not([hidden]) #registered-block .paper-record-abstract')?.innerText.includes('Short abstract.')")
    assert tab.eval("q('#registered-block').innerText.includes('Ada Example') && q('#source').hidden")
    assert len(init_catalog.list_papers(db)) == before + 1 and not paper_store.has_fulltext(db, PID)
    assert init_catalog.get_paper(db, PID)["status"] == "unread"
    tab.click("nav a", "阅读工作台")
    tab.when("rd('#view-papers span')?.innerText==='0'")
    picker = "#paper-membership "
    search = picker + "input[type=search]"
    def choose(value, name="operation"):
        field(tab, picker + f"[name={name}]", value, "change")
    def open_picker(selector):
        tab.click(selector)
        tab.when("q('#paper-membership[open] #membership-list input')")
    def save():
        tab.click(picker + "[data-save]")
        tab.when("!q('#paper-membership').open")
    def restore(status):
        tab.eval("location.hash='#papers?scope=trash'")
        tab.when("q('#trash-list li')?.innerText.includes('恢复到论文库和阅读工作台')")
        tab.click("#trash-list .paper-restore")
        tab.when("q('#trash-status')?.innerText==='回收站为空'")
        assert init_catalog.get_paper(db, PID)["status"] == status
        tab.click("nav a", "阅读工作台")
        tab.when("!q('#deep-reader').hidden && rd('#view-papers span')?.innerText==='2'")
    patch_id = "arxiv:2211.14730"
    patch_row = '#reading-home-list li:has(select[data-for-paper="arxiv:2211.14730"])'
    photon_row = '#reading-home-list li:has(select[data-for-paper="arxiv:1502.99991"])'
    open_picker("#from-library")
    assert tab.eval("q('#paper-membership [name=status]').value==='unread'")
    field(tab, search, "Ada Example")
    choose("no", "file")
    tab.when("qa('#membership-list input').length===1 && q('#membership-list input').dataset.id==='arxiv:1502.99991'")
    tab.click(picker + "[name=all]")
    tab.click(picker + "[data-clear]")
    assert tab.eval("q('#paper-membership [data-save]').disabled")
    tab.click(picker + "[name=all]")
    field(tab, search, "PatchTST")
    tab.click('#membership-list input[data-id="arxiv:2211.14730"]')
    tab.when("q('#membership-count').innerText.includes('已选 2 篇')")
    screenshot(tab, "16-从论文库导入")
    tab.cmd("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
    assert tab.eval("q('#paper-membership').scrollWidth <= q('#paper-membership').clientWidth")
    screenshot(tab, "16-窄屏从论文库导入")
    tab.cmd("Emulation.clearDeviceMetricsOverride")
    save()
    tab.when("rd('#view-papers span')?.innerText==='2' && rd('#paper-list').innerText.includes('待补全文')")
    assert not tab.eval("rd('#paper-list a.paper-original-link')")
    assert all(init_catalog.get_paper(db, pid)["status"] == "to_read" for pid in (PID,patch_id))
    tab.click("#from-library")
    tab.when("q('#paper-membership[open] #membership-list')?.innerText.includes('没有符合条件')")
    choose("", "status")
    field(tab, search, "1502.99991")
    tab.when("q('#membership-list input')?.disabled && q('#paper-membership [name=all]').disabled")
    tab.click(picker + "[data-cancel]")
    tab.eval("""window.row=id=>rd('.paper-row:has(.paper-link[href*="'+id+'"])');
              window.photons=()=>row('1502.99991');window.patchRow=()=>row('2211.14730')""")
    tab.eval("photons().querySelector('.review-entry,.review-badge').click()")
    tab.when("rd('#reader:not([hidden])') && location.hash.includes('sec-review')")
    assert tab.eval("rd('#prepare-actions').hidden && rd('#reading-tools').hidden")
    tab.when("!rd('#review-supplement').hidden && rd('#saved-fulltext').hidden")
    tab.eval("rd('#review-supplement').click()")
    tab.when("q('#paper-supplement[open] input[type=file]')")
    tab.click("#paper-supplement button","关闭")
    tab.when("!q('#paper-supplement')")
    tab.eval("rd('#library-link').click()")
    tab.when("patchRow()?.innerText.includes('待补全文')")
    tab.eval("location.hash='#source?mode=original&groupBy=topic'")
    tab.when("qa('.reading-home__card').length===2 && qa('#reading-graph .pg-widget > .pg-map .pg-point').length===2")
    field(tab, patch_row+" select","skimmed","change")
    tab.when("q('#reading-home select[data-for-paper=\"arxiv:2211.14730\"] + span')?.innerText==='已保存'")
    field(tab, photon_row+" select","deep_read","change")
    tab.when("q('#reading-home select[data-for-paper=\"arxiv:1502.99991\"] + span')?.innerText==='已保存'")
    screenshot(tab, "16-待补全文")
    tab.click("nav a", "阅读工作台")
    tab.when("!q('#deep-reader').hidden && patchRow()?.innerText.includes('略读') && photons()?.innerText.includes('精读')")
    tab.eval("rd('#desk-status').value='skimmed';rd('#desk-status').dispatchEvent(new Event('change'))")
    tab.when("patchRow() && !photons()")
    tab.eval("rd('#desk-status').value='';rd('#desk-status').dispatchEvent(new Event('change'))")
    tab.eval("rd('#desk-query').value='1502.99991';rd('#desk-query').dispatchEvent(new Event('input'))")
    tab.when("photons() && !patchRow()")
    tab.eval("rd('#desk-query').value='';rd('#desk-query').dispatchEvent(new Event('input'))")
    tab.when("patchRow() && photons()")
    tab.eval("patchRow().querySelector('button.paper-original-link').click()")
    tab.when("q('#paper-supplement[open] input[type=file]')")
    tab.click("#paper-supplement button", "关闭")
    tab.when("!q('#paper-supplement')")
    tab.eval("patchRow().querySelector('.paper-link').click()")
    tab.when("rd('#review-supplement:not([hidden])') && rd('#saved-fulltext').hidden")
    tab.eval("rd('#review-supplement').click()")
    tab.when("q('#paper-supplement[open] input[type=file]')")
    local = db.parent / "patch.pdf"
    local.write_bytes(sample_pdf(2, "arXiv:2211.14730v2 [cs.LG]"))
    tab.click("#paper-supplement button","上传 PDF")
    tab.attach("#paper-supplement input[type=file]",local)
    tab.when("!q('#paper-supplement') && rd('#prepare-summary:enabled')?.getClientRects().length")
    assert tab.eval("[...rd('#prepare-actions').querySelectorAll('button:enabled')].map(b=>b.innerText)") == ["仅摘要","仅翻译","精读"]
    assert init_catalog.get_paper(db, patch_id)["status"] == "skimmed"
    assert paper_store.source_pdf(db, patch_id).read_bytes() == local.read_bytes()
    tab.when("rd('#prepare-actions:not([hidden])') && !rd('#reading-tools').hidden")
    assert tab.eval("rd('#statuses button[aria-pressed=true]').value==='skimmed'")
    targets = {"methods": "dialog[open]", "figures": ".figure-gallery:not([hidden])",
               "outline": "[data-collect-type=outline]", "paper_outline": "[data-collect-type=paper_outline]"}
    for tool, target in targets.items():
        tab.eval("rd('#reading-tools summary').click()")
        tab.eval(f"rd('#reading-tools [data-tool={tool}]').click()")
        tab.when(f"q('#paper-reader:not([hidden]) {target}')")
        tab.click("#paper-reader .full-reader-back")
        tab.when("!q('#deep-reader').hidden && rd('#prepare-reading:enabled')")
    tab.eval("rd('#read-original').click()")
    tab.when("q('#paper-reader:not([hidden]) .full-reader-image')?.naturalWidth>0")
    tab.eval("location.hash='#source?mode=original&groupBy=topic'")
    tab.when("qa('.reading-home__card').length===2")
    done = Event()
    pdf = sample_pdf(2, "arXiv:" + ID + "v1 [cs.LG]")
    def download(url):
        assert url.endswith(ID) and done.wait(30)
        return pdf, url, None
    # Keep a review-only page open while a second tab finishes the download.
    review = tab.new_tab()
    try:
        page(review, base, "#source?paper=arxiv%3A1502.99991&mode=reading&reading_section=sec-review")
        review.eval("window.rd=s=>q('#deep-reader iframe')?.contentDocument?.querySelector(s)")
        review.when("!rd('#review-supplement').hidden && rd('#reader:not([hidden])')")
        tab.cmd("Page.bringToFront")
        with patch.object(paper_store, "_download_pdf", side_effect=download) as fetch:
            try:
                tab.click(photon_row+" button", "下载全文")
                tab.when(f"q('{photon_row}').innerText.includes('下载中')")
                assert not paper_store.has_fulltext(db, PID)
            finally:
                done.set()
            tab.when(f"q('{photon_row}').innerText.includes('阅读原文')")
            assert fetch.call_count == 1
        assert init_catalog.get_paper(db, PID)["status"] == "deep_read"
        assert paper_store.source_pdf(db, PID).read_bytes() == pdf
        assert len(init_catalog.list_papers(db)) == before + 1
        review.cmd("Page.bringToFront")
        review.when("rd('#review-supplement').hidden && !rd('#review-choices').hidden && !rd('#reading-tools').hidden")
        review.eval("rd('#review-choices').click()")
        review.when("rd('#prepare-summary:enabled') && rd('#prepare-translate:enabled') && rd('#prepare-reading:enabled')")
        assert review.eval("rd('#statuses button[aria-pressed=true]').value==='deep_read'")
        assert not review.errors and not review.bad_assets
    finally:
        review.socket.close()
        tab.cmd("Page.bringToFront")
    tab.click(photon_row+" .paper-delete")
    tab.click("#paper-delete-cancel")
    tab.click(photon_row+" .paper-delete")
    tab.click("#paper-delete-confirm", "直接删除")
    tab.when("qa('.reading-home__card').length===1")
    restore("deep_read")
    tab.eval("photons().querySelector('.paper-delete').click()")
    tab.when("rd('#delete-paper-dialog[open]')")
    tab.eval("rd('#delete-paper-cancel').click(); photons().querySelector('.paper-delete').click();rd('#move-paper-back').click()")
    tab.when("rd('#view-papers span')?.innerText==='1' && !photons()")
    assert init_catalog.get_paper(db, PID)["status"] == "unread"
    tab.eval("location.hash='#source?mode=original&groupBy=topic'")
    open_picker("#from-library")
    tab.click('#membership-list input[data-id="arxiv:1502.99991"]')
    save()
    tab.when("qa('.reading-home__card').length===2")
    tab.click(photon_row+" .paper-delete")
    tab.click("#paper-move-back")
    tab.when("qa('.reading-home__card').length===1")
    assert paper_store.source_pdf(db, PID).read_bytes() == pdf
    tab.click("nav a","论文库")
    open_picker("#catalog-bulk")
    tab.click('#membership-list input[data-id="arxiv:1502.99991"]')
    choose("deep_read")
    save()
    tab.click("nav a","阅读工作台")
    tab.when("!q('#deep-reader').hidden && photons()?.innerText.includes('精读')")
    tab.eval("photons().querySelector('.paper-delete').click();rd('#delete-paper-confirm').click()")
    tab.when("rd('#view-papers span')?.innerText==='1' && !photons()")
    restore("deep_read")
    def select_desk(selector, action):
        tab.click("#desk-bulk")
        tab.when("rd('#desk-selection:not([hidden])') && rd('.desk-pick')")
        tab.eval(f"rd({json.dumps(selector)}).click();rd('#desk-operation').value={json.dumps(action)};"
                 "rd('#desk-operation').dispatchEvent(new Event('change'));rd('#desk-apply').click()")
    select_desk("#desk-all", "skimmed")
    tab.when("photons()?.innerText.includes('略读') && patchRow()?.innerText.includes('略读') && q('#desk-bulk[aria-pressed=false]')")
    select_desk('.desk-pick[data-id="arxiv:1502.99991"]', "trash")
    assert tab.eval("rd('#desk-apply').innerText==='确认移入回收站'")
    tab.eval("rd('#desk-apply').click()")
    tab.when("!photons() && patchRow()")
    restore("skimmed")
    assert paper_store.source_pdf(db, PID).read_bytes() == pdf
    # New files go through the catalog. A direct bookmark opens the integrated desk.
    assert tab.eval("rd('#upload').hidden && !rd('#view-trash') && !q('#source [data-intake]')")
    tab.click("nav a","论文库")
    local = db.parent / "one-more.pdf"
    local.write_bytes(sample_pdf(3))
    tab.attach("#catalog-import input",local)
    tab.when("q('#catalog-saved:not([hidden]) a')")
    assert len(init_catalog.list_papers(db)) == before + 2
    assert sum(p["status"] != "unread" for p in init_catalog.list_papers(db)) == 2
    tab.cmd("Page.navigate", url=base + "/reading/")
    tab.when("location.pathname==='/' && document.querySelector('#deep-reader iframe')?.contentDocument?.querySelector('#view-papers span')?.textContent==='2'")
    assert not tab.errors and not tab.bad_assets, (tab.errors, tab.bad_assets)


if __name__ == "__main__":
    with (TemporaryDirectory() as folder, patch.object(server.Handler, "log_request"),
          patch.object(arxiv_search, "urlopen", side_effect=lambda *a, **kw: atom(ID)),
          patch.object(pipeline, "start_upload", side_effect=AssertionError("Unexpected model task")) as model):
        root = Path(folder)
        db = root / "test.sqlite3"
        with offline_workbench(db) as base, browser(base, root / "downloads") as tab:
            check(tab, base, db)
            assert not model.called and not list((root / "downloads").iterdir())
    print("Metadata, workbench scopes, pending download, navigation and explicit PDF import passed.")
