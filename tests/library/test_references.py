"""Cross-provider and reference export contracts with no network or personal data."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from urllib.parse import urlsplit, parse_qs

import pymupdf
import pytest

from backend.library import (bibliography, init_catalog as catalog, metadata_sources, paper_store,
                             publication, reference_export, references, zotero_local)
from backend.library.materials import Problem
from backend.shared import jobs


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "catalog.db"
    catalog.init_catalog(path)
    bibliography.initialize(path)
    paper_store.initialize(path)
    return path


def post(db, op, **body):
    return references.route(db, "POST", [op], body)[1]


def preview(db, doi="10.1234/example", **extra):
    row = {"type":"article-journal", "title":"Local experiment", "DOI":doi, "issued":{"date-parts":[[2023]]},
           "author":[{"given":"Mei", "family":"Ye"}], "container-title":"Examples", **extra}
    return post(db,"zotero-file",rows=[row])["items"][0]


def create(db, **extra):
    return post(db,"save",token=preview(db,**extra)["token"])["id"]


def test_provider_snapshot_expiration_and_workspace_isolation(db, monkeypatch):
    token = preview(db)["token"]
    for payload in ({"token":"not-a-result"}, {"token":token,"restore":1}, {"token":token,"id":"other"},
                    {"token":token,"title":"replace"}):
        with pytest.raises(Problem):
            post(db,"save",**payload)
    with pytest.raises(Problem, match="过期"):
        post(db.with_name("other.db"),"save",token=token)
    with pytest.raises(Problem, match="记录有变"):
        post(db,"save",token=token,restore=True)
    monkeypatch.setattr(references,"_TTL",0)
    with pytest.raises(Problem, match="过期"):
        post(db,"save",token=token)


@pytest.mark.parametrize("input", [{"provider":"invalid"},{"provider":[]},{"q":""},{"page":True},{"page":-1},
                                    {"sort":"random"},{"token":"x"},{"api_key":"x"}])
def test_invalid_query_rejected(db, input):
    with pytest.raises(Problem) as error:
        post(db,"search",**{"provider":"crossref","q":"forecast",**input})
    assert error.value.status==422


def test_parallel_save_and_trash_across_sources(db,monkeypatch):
    def provider_result(provider,*args):
        return dict(items=[dict(id=provider+":123", title="Forecast", year=2023, venue="Examples",
                                doi="10.1234/example", authors=["Mei Ye"], publication_type="article",
                                source_url="https://doi.org/10.1234/example")], total=1, has_more=False)
    monkeypatch.setattr(metadata_sources,"search",provider_result)
    n = len(catalog.list_papers(db))
    rows = [post(db,"search",provider=k,q="forecast")["items"][0] for k in ("crossref","ieee","wos")]
    rows.append(preview(db,doi="https://doi.org/10.1234/EXAMPLE"))
    def concurrent(restore):
        with ThreadPoolExecutor(max_workers=4) as pool:
            return list(pool.map(lambda item: post(db,"save",token=item["token"],restore=restore), rows))
    papers = concurrent(False)
    assert sorted(p["save_status"] for p in papers)==["created","existing","existing","existing"]
    assert len(catalog.list_papers(db))==n+1
    pid, = set(p["id"] for p in papers)
    catalog.set_paper_status(db,pid,"skimmed")
    catalog.set_trashed(db,pid,True)
    for r in rows:
        with pytest.raises(Problem,match="回收站"):
            post(db,"save",token=r["token"])
        assert catalog.get_paper(db,pid)["is_trashed"]
    assert sorted(p["save_status"] for p in concurrent(True))==["existing","existing","existing","restored"]
    assert catalog.get_paper(db,pid)["status"]=="skimmed"
    # Do not merge two works solely because their titles match.
    assert create(db,doi="10.1234/other")!=pid


def test_provenance_and_manual_corrections(db):
    pid = create(db)
    paper = publication.enrich(db,[catalog.get_paper(db,pid)])[0]
    assert paper["source"]=="zotero" and paper["publication_type"]=="article"
    paper, = publication.enrich(db, catalog.list_papers(db))
    assert paper["authors"] == ["Mei Ye"]
    bib = bibliography.route(db,"GET",[pid],{})[1]
    assert bib["entry"]["authors"]==["Mei Ye"] and bib["sources"]["authors"]=="zotero"
    bibliography.route(db,"PATCH",[pid],dict(doi="10.1234/new", authors=["Jane Doe"], title="Edited name"))
    paper, = publication.enrich(db, catalog.list_papers(db))
    assert paper["authors"] == ["Jane Doe"]
    assert preview(db,doi="10.1234/new")["personal_id"]==pid
    record, = post(db,"csl",ids=[pid,pid])["items"]
    assert record["title"]=="Edited name" and record["author"]==[{"literal":"Jane Doe"}]
    assert record["DOI"]=="10.1234/new"
    assert post(db,"zotero-file",rows=[record])["items"][0]["personal_id"]==pid
    assert "Edited name" in post(db,"obsidian-preview",id=pid)["markdown"]


def test_ambiguous_identifier_never_falls_back_to_title(db):
    first = create(db)
    second = create(db,doi="10.1234/other")
    bibliography.route(db,"PATCH",[second],dict(doi="10.1234/example"))
    item = preview(db)
    assert item["ambiguous"] and item["personal_id"] is None
    with pytest.raises(Problem,match="多个题录"):
        post(db,"save",token=item["token"])
    assert not catalog.get_paper(db,first)["is_trashed"]


def test_pdf_requires_cached_live_attachment_and_active_paper(db, monkeypatch):
    item = preview(db)
    def forbidden(*args):
        pytest.fail("unexpected Zotero PDF read")
    monkeypatch.setattr(zotero_local, "fetch_pdf", forbidden)
    with pytest.raises(Problem):
        post(db,"zotero-pdf",token=item["token"],attachment="AZ123456")
    item.update(zotero_key="ABCDEFGH",id="zotero:ABCDEFGH",attachments=[dict(key="AZ123456",title="a.pdf")])
    monkeypatch.setattr(zotero_local,"search",lambda *args: dict(items=[dict(item)]))
    row, = post(db,"zotero-search",q="")["items"]
    with pytest.raises(Problem,match="先将题录"):
        post(db,"zotero-pdf",token=row["token"],attachment="AZ123456")
    pid = post(db,"save",token=row["token"])["id"]
    with pytest.raises(Problem):
        post(db,"zotero-pdf",token=row["token"],attachment="ZZ000000")
    catalog.set_trashed(db,pid,True)
    with pytest.raises(Problem,match="回收站"):
        post(db,"zotero-pdf",token=row["token"],attachment="AZ123456")
    with pytest.raises(catalog.CatalogProblem,match="回收站"):
        paper_store.enqueue_import(db,b"%PDF-1.5",filename="x.pdf",paper_id=pid,zotero=True)
    with closing(catalog._connect(db)) as conn:
        assert not conn.execute("SELECT * FROM job_tasks").fetchall()


@pytest.mark.parametrize(("destination", "changed_during_fetch", "expected"), [
    (None, False, "unread"), ("library", False, "unread"),
    ("reading", False, "to_read"), ("reading", True, "unread"),
])
def test_zotero_attachment_preserves_newer_marks(db, monkeypatch, destination, changed_during_fetch, expected):
    item = preview(db)
    item.update(zotero_key="ABCDEFGH", id="zotero:ABCDEFGH",
                attachments=[dict(key="AZ123456", title="a.pdf")])
    monkeypatch.setattr(zotero_local, "search", lambda *args: dict(items=[dict(item)]))
    row, = post(db, "zotero-search", q="")["items"]
    pid = post(db, "save", token=row["token"])["id"]
    assert catalog.get_paper(db, pid)["status"] == "unread"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 84), "Local experiment")
        pdf = doc.tobytes()

    def fetch(*args, **kwargs):
        if changed_during_fetch:
            catalog.set_paper_status(db, pid, "skimmed")
            catalog.set_paper_status(db, pid, "unread")
        return pdf, "a.pdf"

    monkeypatch.setattr(zotero_local, "fetch_pdf", fetch)
    monkeypatch.setattr(paper_store, "_start_worker", lambda *args: None)
    options = {"destination": destination} if destination else {}
    task = post(db, "zotero-pdf", token=row["token"], attachment="AZ123456", **options)
    paper_store._drain(db, paper_store.IMPORT)
    done = jobs.get_task(db, task["id"])
    assert done["status"] == "succeeded", done["error"]
    assert done["result"]["status"] == catalog.get_paper(db, pid)["status"] == expected
    assert paper_store.source_pdf(db, pid).read_bytes() == pdf


@pytest.fixture
def vault(db,monkeypatch):
    root=db.parent/"Vault"
    (root/".obsidian").mkdir(parents=True)
    registry=db.parent/"obsidian.json"
    registry.write_text(json.dumps({"vaults":{"local":{"path":str(root),"open":True}}}))
    monkeypatch.setattr(reference_export,"_registry",lambda:registry)
    return root


def test_card_preview_exclusive_create_and_private_paths(db,vault):
    pid = create(db,title="../Example : Art #1", abstract="![read](https://example.org/image)\n[[extra]]")
    conf=post(db,"obsidian-vaults")
    assert conf["items"]==[dict(id="local",name="Vault")]
    previewed=post(db,"obsidian-preview",id=pid,vault="local")
    assert not (vault/reference_export.FOLDER).exists() and not previewed["exists"]
    assert not any(x in previewed["markdown"] for x in ("![read]","[[extra]]"))
    assert "[[论文索引]]" in previewed["markdown"]
    assert "#研析/论文卡片" in previewed["markdown"]
    assert "http://127.0.0.1:8780/#papers?paper=" in previewed["markdown"]
    assert conf["folder"] == "YanXi/paper_cards"
    with closing(catalog._connect(db)) as conn:
        assert not conn.execute("SELECT * FROM bibliography").fetchall()
    def save(_):
        try:
            return post(db,"obsidian-create",id=pid,vault="local",revision=previewed["revision"])
        except Problem as exc:
            assert exc.code=="note_exists"
    with ThreadPoolExecutor(max_workers=2) as pool:
        made, = filter(None, pool.map(save,range(2)))
    assert made["markdown"]==previewed["markdown"]
    assert str(vault) not in str(made)
    target=vault/reference_export.FOLDER/made["filename"]
    assert target.read_text()==made["markdown"] and target.parent==vault/reference_export.FOLDER
    assert parse_qs(urlsplit(made["open_url"]).query)=={"vault":["local"],"file":[target.relative_to(vault).as_posix()]}
    target.write_text("manual changes")
    with pytest.raises(Problem,match="已存在"):
        post(db,"obsidian-create",id=pid,vault="local",revision=previewed["revision"])
    assert target.read_text()=="manual changes"
    bibliography.route(db,"PATCH",[pid],dict(title="Changed title"))
    with pytest.raises(Problem,match="重新核对"):
        post(db,"obsidian-create",id=pid,vault="local",revision=previewed["revision"])
    assert list(target.parent.glob("*.md"))==[target]


def test_card_links_to_running_workbench_port_only(db):
    pid = create(db)
    _, previewed = references.route(db, "POST", ["obsidian-preview"], {"id":pid}, port=8901)
    assert "http://127.0.0.1:8901/#papers?paper=" in previewed["markdown"]
    with pytest.raises(Problem, match="检查检索条件"):
        post(db, "obsidian-preview", id=pid, port=8901)


def test_only_known_vault_and_no_redirected_folders(db,vault):
    pid=create(db)
    with pytest.raises(Problem):
        post(db,"obsidian-create",id=pid,vault=str(vault))
    with pytest.raises(Problem):
        post(db,"obsidian-create",id=pid,vault="local",filename="arbitrary.md")
    (vault/"YanXi").symlink_to(db.parent,target_is_directory=True)
    with pytest.raises(Problem,match="链接"):
        post(db,"obsidian-create",id=pid,vault="local")
    assert not (db.parent/"paper_cards").exists()
    catalog.set_trashed(db,pid,True)
    for op,params in (("obsidian-preview",dict(id=pid)),("csl",dict(ids=[pid]))):
        with pytest.raises(Problem,match="回收站"):
            post(db,op,**params)
