"""Check Zotero, offline import, and an isolated Obsidian vault in headless Chrome."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from reading_browser import offline_workbench
from reading_position_browser import browser
from tests.library.test_paper_store import example_pdf
from writer_browser import field, page, wait
from backend.library import init_catalog as catalog, paper_store, reference_export, server, zotero_local

LOCAL = "Local field notes"
DESKTOP = "Interview methods"
DOI = "10.1234/offline-notes"
KEY = "T6ABCDEF"
ATTACHMENT = "A12B56DH"
COLLECTION = "QW56AR23"


def desktop(root):
    paper = dict(key=KEY, data=dict(title=DESKTOP, itemType="journalArticle", date="2026",
                                    publicationTitle="Interview", DOI="10.1234/shift",
                                    creators=[dict(firstName="Jun", lastName="Li")]))
    child = dict(key=ATTACHMENT, data=dict(itemType="attachment", linkMode="imported_file",
                 parentItem=KEY, contentType="application/pdf", filename="访谈方法.pdf"))
    pdf = root / "storage" / ATTACHMENT / child["data"]["filename"]
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(example_pdf(stamp="Interview methods"))

    def get(path, params=None, *, text=False):
        if path == "collections":
            return [dict(key=COLLECTION, data=dict(name="访谈记录"))], 1
        if path == "items/top":
            assert "q" not in params
            return [paper], 1
        if path == f"collections/{COLLECTION}/items/top":
            assert params["q"] == "Interview"
            return [paper], 1
        if path == f"items/{KEY}/children":
            return [child], 1
        if path == f"items/{KEY}":
            return paper, None
        if path == f"items/{ATTACHMENT}":
            return child, None
        if path == f"items/{ATTACHMENT}/file/view/url" and text:
            return pdf.as_uri()
        raise AssertionError(path)

    return get, pdf


def narrow(tab, width=390):
    tab.cmd("Emulation.setDeviceMetricsOverride", width=width, height=844, deviceScaleFactor=1, mobile=True)
    tab.when("q('#references-dialog').clientWidth > 0")
    sizes = tab.eval("""qa('#references-dialog, #zotero-results, #obsidian-list, #obsidian-preview, #csl-list')
                       .filter(n=>n.clientWidth && n.scrollWidth > n.clientWidth+1)
                       .map(n=>[n.id,n.clientWidth,n.scrollWidth])""")
    assert not sizes, sizes


def open_manager(tab, base):
    page(tab, base, "#papers")
    tab.click("#papers [data-references]")
    tab.when("q('#references-dialog[open] #zotero-panel:not([hidden])')")


def files(tab, other, db, root):
    start = len(catalog.list_papers(db))
    assert start == 0
    bad = root / "broken.json"
    bad.write_text("not JSON", encoding="utf-8")
    tab.attach("#zotero-file", bad)
    tab.when("q('#zotero-notice').dataset.error === 'true'")
    assert len(catalog.list_papers(db)) == start

    rows = [{"type":"article-journal", "title":LOCAL, "DOI":DOI, "issued":{"date-parts":[[2024]]},
             "author":[{"family":"Wang","given":"An"}], "abstract":"An offline reference."},
            {"title":"Duplicate record", "DOI":DOI.upper()},
            {"itemType":"conferencePaper", "title":"A Study of Interview", "date":"2025",
             "proceedingsTitle":"Test Proceedings", "DOI":"10.1234/interviews"},
            *[{"itemType":"note"} for _ in range(27)], {"title":"Second page"}]
    export = root / "references.json"
    export.write_text(json.dumps({"items":rows}), encoding="utf-8")
    for target in (tab, other):
        target.attach("#zotero-file", export)
        target.when("qa('#zotero-results article').length===2 && !q('#zotero-import').disabled")
    assert len(catalog.list_papers(db)) == start
    tab.click("#zotero-next")
    tab.when("q('#zotero-results').textContent.includes('Second page')")
    tab.click("#zotero-prev")
    tab.when("qa('#zotero-results article').length===2")
    tab.click("#zotero-all")
    tab.when("q('#zotero-save').textContent.includes('2')")
    tab.click("#zotero-save")
    tab.when("q('#zotero-notice').textContent.includes('新增 2')")
    assert len(catalog.list_papers(db)) == start + 2
    pid = next(p["id"] for p in catalog.list_papers(db) if p["doi"] == DOI)
    assert catalog.get_paper(db, pid)["status"] == "unread"
    catalog.set_paper_status(db, pid, "deep_read")
    catalog.set_trashed(db, pid, True)
    other.cmd("Page.bringToFront")
    other.click("#zotero-all")
    other.click("#zotero-save")
    other.when("q('#zotero-results [data-restore]') && !q('#zotero-import').disabled")
    assert catalog.get_paper(db, pid)["is_trashed"]
    assert other.eval("q('#zotero-results').textContent.includes('无需重复保存')")
    other.click("#zotero-results [data-restore]")
    other.when("q('#zotero-results').textContent.includes('已恢复原记录')")
    assert catalog.get_paper(db, pid)["status"] == "deep_read"
    assert not catalog.get_paper(db, pid)["is_trashed"]
    assert len(catalog.list_papers(db)) == start + 2
    tab.cmd("Page.bringToFront")
    print("PASS JSON validation, multi-page CSL + Zotero preview, batch, duplicate DOI, stale save and restore.")


def import_pdf(tab, db, pdf):
    tab.click("#zotero-search")
    tab.when("q('#zotero-results h3')?.textContent === " + json.dumps(DESKTOP))
    tab.click("#zotero-collections")
    tab.when("qa('#zotero-collection option').length === 2")
    field(tab, "#zotero-collection", COLLECTION, "change")
    field(tab, "#zotero-query", "Interview")
    tab.click("#zotero-search")
    tab.when("!q('#zotero-import').disabled && q('#zotero-notice').textContent.includes('共 1 条')")
    assert tab.eval("q('#zotero-results a').href") == "zotero://select/library/items/" + KEY
    tab.click("#zotero-all")
    tab.click("#zotero-save")
    tab.when("q('#zotero-results [data-pdf]')")
    pid = "zotero:" + KEY
    assert not paper_store.has_fulltext(db, pid)
    assert catalog.get_paper(db, pid)["status"] == "unread"
    assert tab.eval("qa('#zotero-results button').map(n=>n.innerText)") == [
        "导入 PDF 到论文库", "导入 PDF 到工作台", "加入阅读工作台"]
    narrow(tab)
    tab.click("#zotero-results [data-pdf]")
    tab.when("q('#zotero-results').textContent.includes('阅读原文')")
    assert not tab.eval("!!q('#zotero-results [data-pdf]')")
    assert paper_store.source_pdf(db, pid).read_bytes() == pdf.read_bytes()
    assert catalog.get_paper(db, pid)["status"] == "unread"
    tab.click("#zotero-results button", "加入阅读工作台")
    tab.when("q('#zotero-results').textContent.includes('已加入阅读工作台')")
    assert catalog.get_paper(db, pid)["status"] == "to_read"
    print("PASS Zotero recent, collection query, item navigation, explicit PDF import and byte comparison.")


def export_items(tab, root):
    tab.click("[data-csl-open]")
    tab.when("!q('#csl-panel').disabled && q('#csl-list input')")
    field(tab, "#csl-query", LOCAL)
    assert tab.eval("qa('#csl-list input').length") == 1
    tab.click("#csl-all")
    field(tab, "#csl-query", DESKTOP)
    tab.click("#csl-all")
    tab.when("q('#csl-count').textContent.includes('2 /')")
    narrow(tab)
    tab.click("#csl-export")
    target = wait(lambda: next((root / "downloads").glob("*.json"), None))
    rows = json.loads(target.read_text(encoding="utf-8"))
    assert [row["title"] for row in rows] == [LOCAL, DESKTOP]
    assert rows[0]["DOI"] == DOI and rows[0]["author"][0]["literal"] == "An Wang"
    tab.click("[data-csl-open]")
    print("PASS filtered multiple selection and downloaded CSL JSON with author and DOI.")


def obsidian(tab, other, root, vault):
    other.cmd("Page.bringToFront")
    other.click('[data-ref-tab="obsidian"]')
    other.when("!q('#obsidian-panel').disabled && q('#obsidian-list button')")
    field(other, "#obsidian-query", LOCAL)
    other.when("q('#obsidian-preview').textContent.includes('An Wang') && !q('#obsidian-create').disabled")
    tab.cmd("Page.bringToFront")
    tab.click('[data-ref-tab="obsidian"]')
    tab.when("!q('#obsidian-panel').disabled && q('#obsidian-list button')")
    field(tab, "#obsidian-query", LOCAL)
    tab.when("q('#obsidian-preview').textContent.includes('An Wang') && !q('#obsidian-create').disabled")
    assert not list(vault.rglob("*.md"))
    assert "[[论文索引]]" in tab.eval("q('#obsidian-preview').textContent")
    narrow(tab)
    tab.click("#obsidian-create")
    tab.when("!q('#obsidian-open').hidden && q('#obsidian-create').disabled")
    target = next(vault.rglob("*.md"))
    assert target.parent == vault / "YanXi" / "paper_cards"
    markdown = target.read_text(encoding="utf-8")
    assert markdown == tab.eval("q('#obsidian-preview').textContent")
    assert LOCAL in markdown and "http://127.0.0.1:8780/#papers?paper=" in markdown
    link = urlsplit(tab.eval("q('#obsidian-open').href"))
    assert link.scheme == "obsidian" and link.netloc == "open"
    assert parse_qs(link.query) == {"vault":["mockvault"], "file":[target.relative_to(vault).as_posix()]}
    target.write_text(markdown + "\nMy own annotations", encoding="utf-8")
    other.cmd("Page.bringToFront")
    other.click("#obsidian-create")
    other.when("!q('#obsidian-open').hidden && q('#obsidian-create').disabled")
    assert other.eval("q('#obsidian-notice').textContent.includes('已存在')")
    tab.cmd("Page.bringToFront")
    tab.click("#obsidian-list button")
    tab.when("q('#obsidian-notice').textContent.includes('已存在')")
    assert tab.eval("q('#obsidian-create').disabled")
    tab.click("#obsidian-download")
    output = wait(lambda: next((root / "downloads").glob("*.md"), None))
    assert output.read_text(encoding="utf-8") == markdown
    assert target.read_text(encoding="utf-8").endswith("My own annotations")
    tab.cmd("Emulation.clearDeviceMetricsOverride")
    print("PASS preview without writes, create in isolated vault, Obsidian URI and return path, preserve notes, Markdown.")


def record_shortcut(tab, base, registry):
    tab.click("#references-dialog [data-close]")
    page(tab, base, "#papers?source=zotero")
    tab.when("qa('#paper-results .catalog-row').length === 3 && q('#paper-source').value==='zotero'")
    tab.click("#papers [data-references]")
    tab.click("#zotero-results a", "查看题录")
    tab.when("!q('#references-dialog').open && q('#registered-block h1')?.textContent === " + json.dumps(DESKTOP))
    assert tab.eval("qa('#registered-block a').some(n => n.href === 'zotero://select/library/items/" + KEY + "')")
    registry.write_text('{"vaults":{}}', encoding="utf-8")
    tab.click("#registered-block button", "导出到 Obsidian")
    tab.when("!q('#obsidian-panel').hidden && q('#obsidian-preview').textContent.includes('10.1234/shift')")
    assert tab.eval("q('#obsidian-create').disabled && !q('#obsidian-download').disabled")
    assert tab.eval("q('#obsidian-notice').textContent.includes('未找到本机仓库')")
    assert tab.eval("q('#obsidian-list [aria-pressed=true]').dataset.paper") == "zotero:" + KEY
    narrow(tab, 320)
    print("PASS Zotero source filter, record shortcut, no-vault fallback at 320px.")


def main():
    with TemporaryDirectory() as temp:
        root = Path(temp)
        db = root / "references.sqlite3"
        vault = root / "test-vault"
        (vault / ".obsidian").mkdir(parents=True)
        registry = root / "obsidian.json"
        registry.write_text(json.dumps({"vaults":{"mockvault":{"path":str(vault), "open":True}}}), encoding="utf-8")
        get, pdf = desktop(root)
        with (patch.object(reference_export, "_registry", return_value=registry),
              patch.dict(os.environ, YANXI_ZOTERO_STORAGE=str(root / "storage")),
              patch.object(zotero_local, "HTTPConnection", side_effect=AssertionError("Unexpected Zotero access")),
              patch.object(zotero_local._Client, "get", side_effect=get) as local,
              patch.object(server.Handler, "log_request"),
              offline_workbench(db) as base, browser(base, root / "downloads") as tab):
            other = tab.new_tab()
            open_manager(other, base)
            tab.cmd("Page.bringToFront")
            open_manager(tab, base)
            files(tab, other, db, root)
            assert not local.called
            import_pdf(tab, db, pdf)
            export_items(tab, root)
            obsidian(tab, other, root, vault)
            record_shortcut(tab, base, registry)
            assert not tab.errors and not other.errors, tab.errors + other.errors
            assert not tab.bad_assets and not other.bad_assets, tab.bad_assets + other.bad_assets
            other.socket.close()
    print("Reference manager offline browser checks passed.")


if __name__ == "__main__":
    main()
