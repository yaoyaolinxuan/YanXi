"""Persistent PDF originals, rendered pages and jobs for the paper catalog."""

import hashlib
import json
import logging
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from uuid import uuid4

from backend.shared import jobs

from . import init_catalog as catalog
from .paper_pdf import MAX_PDF_BYTES, clean_filename, download_pdf as _download_pdf
from .paper_pdf import has_pdf_header, render_pdf, validate_arxiv_identity
from .pdf_runtime import PDF_LOCK


LOGGER = logging.getLogger(__name__)
FETCH = "library.fetch_paper"
IMPORT = "library.import_paper"
SHA256 = re.compile(r"[a-f0-9]{64}")
_queue_lock = Lock()
_workers = set()

SCHEMA = """
CREATE TABLE IF NOT EXISTS paper_documents (
    id TEXT PRIMARY KEY,
    page_count INTEGER NOT NULL CHECK(page_count > 0)
);
CREATE TABLE IF NOT EXISTS paper_fulltext (
    paper_id TEXT PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
    document_id TEXT NOT NULL REFERENCES paper_documents(id),
    source TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS paper_fulltext_document ON paper_fulltext(document_id);
"""


def _connect(db):
    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    return connection


def _storage(db):
    db = Path(db).resolve()
    return db.with_name(db.name + ".papers")


def _artifact_ready(folder):
    return (folder / "paper.pdf").is_file() and (folder / "fulltext.json").is_file()


def _ready(db, document_id):
    return _artifact_ready(_storage(db) / document_id)


def _document_for_paper(connection, paper_id):
    return connection.execute("""
        SELECT d.id, d.page_count, f.source
        FROM paper_fulltext f JOIN paper_documents d ON d.id=f.document_id
        WHERE f.paper_id=?
    """, (paper_id,)).fetchone()


def _row_for_paper(db, paper_id):
    with closing(_connect(db)) as connection:
        return _document_for_paper(connection, paper_id)


def document_url(document_id):
    return f"/api/library/documents/{document_id}/paper.pdf"


def _missing_fulltext():
    return catalog.CatalogProblem(404, "fulltext_not_found", "这篇论文尚无本地全文，请先获取或上传 PDF。")


def _source(kind, filename, url=None, requested_url=None):
    return {
        "kind": kind, "filename": filename, "url": url, "requested_url": requested_url,
        "retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def initialize(db):
    """Initialize document storage and resume jobs that were queued before a restart."""
    db = Path(db).resolve()
    with closing(_connect(db)) as connection:
        connection.executescript(SCHEMA)
    jobs.initialize(db)
    with _queue_lock:
        for kind in (FETCH, IMPORT):
            if _queued(db, kind):
                _start_worker(db, kind)


def published_document(db, paper_id, document_id):
    """Check a catalog snapshot's attachment against the local PDF and page manifest."""
    if document_id and SHA256.fullmatch(document_id) and _ready(db, document_id):
        return document_id
    return None


def available_documents(db, paper_id=None):
    """Return each published paper's current PDF token."""
    with closing(_connect(db)) as connection:
        query = "SELECT paper_id, document_id FROM paper_fulltext"
        if paper_id is None:
            records = dict(connection.execute(query))
        else:
            records = dict(connection.execute(query + " WHERE paper_id=?", (paper_id,)))
    return {pid: token for pid, doc in records.items() if (token := published_document(db, pid, doc))}


def available_paper_ids(db):
    """Return catalog IDs backed by published originals and page manifests."""
    return set(available_documents(db))


def has_fulltext(db, paper_id):
    return paper_id in available_documents(db, paper_id)


def fulltext_page_count(db, paper_id):
    """Count published PDF pages without reading the full page manifest."""
    row = _row_for_paper(db, paper_id)
    return row["page_count"] if row and published_document(db, paper_id, row["id"]) else None


def document_file(db, document_id, page=None):
    """Resolve one published original PDF or one-based WebP page."""
    if not isinstance(document_id, str) or not SHA256.fullmatch(document_id):
        raise catalog.CatalogProblem(404, "document_not_found", "找不到这份 PDF 原件。")
    with closing(_connect(db)) as connection:
        row = connection.execute("SELECT page_count FROM paper_documents WHERE id=?", (document_id,)).fetchone()
    if row is None:
        raise catalog.CatalogProblem(404, "document_not_found", "找不到这份 PDF 原件。")
    folder = _storage(db) / document_id
    page_count = row["page_count"]
    if page is None:
        path = folder / "paper.pdf"
        if path.is_file():
            return path
        raise catalog.CatalogProblem(404, "document_not_found", "找不到这份 PDF 原件。")
    if type(page) is int and 1 <= page <= page_count:
        path = folder / "pages" / f"{page}.webp"
        if path.is_file():
            return path
    raise catalog.CatalogProblem(404, "page_not_found", "找不到这页论文原文。")


def source_pdf(db, paper_id):
    """Resolve the original for a catalog ID without reading the page manifest."""
    row = _row_for_paper(db, paper_id)
    if row is None:
        raise _missing_fulltext()
    return document_file(db, row["id"])


def _manifest_for(db, document_id):
    path = _storage(db) / document_id / "fulltext.json"
    return json.loads(path.read_text(encoding="utf-8"))


def fulltext(db, paper_id):
    paper = catalog.get_paper(db, paper_id)
    row = _row_for_paper(db, paper_id)
    if row is None or not _ready(db, row["id"]):
        raise _missing_fulltext()
    document_id = row["id"]
    try:
        manifest = _manifest_for(db, document_id)
    except FileNotFoundError as error:
        raise _missing_fulltext() from error
    pdf_url = document_url(document_id)
    page_base = f"/api/library/documents/{document_id}"
    return {
        "paper_id": paper_id, "document_id": document_id,
        "title": paper["title"], "authors": (paper.get("openalex") or {}).get("authors") or manifest["authors"],
        "venue": paper["venue"], "year": paper["year"], "summary_zh": "",
        "pdf_url": pdf_url, "pdf_sha256": document_id, "page_count": row["page_count"],
        "source": json.loads(row["source"]),
        "sections": [dict(item, source_url=f"{pdf_url}#page={item['page']}") for item in manifest["sections"]],
        "pages": [dict(page, image_url=f"{page_base}/pages/{page['page']}.webp",
                       source_url=f"{pdf_url}#page={page['page']}") for page in manifest["pages"]],
    }


def _official_sources(paper):
    sources = []
    arxiv_id = catalog.arxiv_id_for(paper)
    forum_id = paper.get("openreview_forum")
    if arxiv_id and catalog.ARXIV_ID.fullmatch(arxiv_id):
        sources.append(("arxiv", f"https://arxiv.org/pdf/{arxiv_id}", arxiv_id.replace("/", "-") + ".pdf"))
    if forum_id and catalog.OPENREVIEW_ID.fullmatch(forum_id):
        sources.append(("openreview", f"https://openreview.net/pdf?id={forum_id}", forum_id + ".pdf"))
    return sources


def can_fetch(paper):
    return bool(_official_sources(paper)) and not paper.get("is_trashed")


def import_intent(db, destination):
    """Capture user intent before I/O. The eventual paper ID may only be known after parsing."""
    if destination not in ("library", "reading"):
        raise catalog.CatalogProblem(422, "invalid_destination", "请选择论文库或阅读工作台。")
    with closing(_connect(db)) as conn:
        revision = conn.execute("SELECT COALESCE(MAX(id),0) FROM paper_status_changes").fetchone()[0]
    return {"destination": destination, "revision": revision}


def active_fetches(db):
    """Expose just enough of each pending PDF fetch to resume its progress display."""
    with closing(_connect(db)) as connection:
        rows = connection.execute("""
            SELECT id, status, progress, message, payload FROM job_tasks
            WHERE kind=? AND status IN ('queued', 'running')
        """, (FETCH,)).fetchall()
    tasks = {}
    for row in rows:
        payload = json.loads(row["payload"])
        task = {key: row[key] for key in ("id", "status", "progress", "message")}
        tasks[payload["paper_id"]] = dict(task, destination=payload.get("destination", "library"))
    return tasks


def _active_task(db, kind, paper_id, intent, document_id=None, *, zotero=False):
    with closing(_connect(db)) as connection:
        candidates = connection.execute("""
            SELECT id, payload FROM job_tasks WHERE kind=? AND status IN ('queued','running') ORDER BY rowid
        """, (kind,)).fetchall()
    for candidate in candidates:
        payload = json.loads(candidate["payload"])
        if any(payload.get(key) != value for key, value in intent.items()):
            continue
        if payload.get("batch") or bool(payload.get("zotero")) != zotero:
            continue  # Do not coalesce imports with different replacement policies.
        if payload["paper_id"] == paper_id and payload.get("document_id") == document_id:
            task = jobs.get_task(db, candidate["id"])
            if task and task["status"] not in jobs.TERMINAL:
                return task
    return None


def _require_active_for_fetch(trashed):
    if trashed:
        raise catalog.CatalogProblem(409, "in_trash", "这篇论文已在回收站中，请先恢复再下载全文。")


def enqueue_fetch(db, paper_id, *, destination="reading"):
    db = Path(db).resolve()
    intent = import_intent(db, destination)
    paper = catalog.get_paper(db, paper_id)
    _require_active_for_fetch(paper["is_trashed"])
    if not has_fulltext(db, paper_id) and not _official_sources(paper):
        raise catalog.CatalogProblem(422, "pdf_source_unknown", "该论文没有已登记的 arXiv 或 OpenReview 来源，请上传 PDF。")
    with _queue_lock:
        task = (_active_task(db, FETCH, paper_id, intent) or
                jobs.enqueue(db, FETCH, {"paper_id": paper_id, **intent}))
        _start_worker(db, FETCH)
        return task


def enqueue_import(db, data, *, filename, paper_id=None, batch=False, zotero=False,
                   destination="reading", revision=None):
    db = Path(db).resolve()
    intent = import_intent(db, destination)
    if revision is not None:
        intent["revision"] = revision
    if batch and paper_id is not None:
        raise catalog.CatalogProblem(400, "batch_target", "批量导入不能指定要替换的论文。")
    if not 0 < len(data) <= MAX_PDF_BYTES:
        raise catalog.CatalogProblem(413, "pdf_size", "PDF 文件为空或超过 50 MiB 上限。")
    if not has_pdf_header(data):
        raise catalog.CatalogProblem(415, "invalid_pdf", "请选择有效的 PDF 文件。")
    document_id = hashlib.sha256(data).hexdigest()
    if paper_id is not None:
        paper = catalog.get_paper(db, paper_id)
        if zotero:
            _require_active_for_fetch(paper["is_trashed"])
            if _row_for_paper(db, paper_id):
                raise catalog.CatalogProblem(409, "has_fulltext", "论文已关联全文，已保留原件。")
    elif zotero:
        raise catalog.CatalogProblem(422, "missing_target", "请先保存 Zotero 题录。")
    payload = {"paper_id": paper_id, "document_id": document_id, "filename": clean_filename(filename), **intent}
    if zotero:
        payload["zotero"] = True
    if batch:
        payload["batch"] = True
    with _queue_lock:
        # Each file gets its own outcome, even when two batches upload identical bytes.
        task = None if batch else _active_task(db, IMPORT, paper_id, intent, document_id, zotero=zotero)
        if task is None:
            incoming = None
            try:
                if not _ready(db, document_id):
                    inbox = _storage(db) / ".incoming"
                    inbox.mkdir(parents=True, exist_ok=True)
                    incoming = inbox / (uuid4().hex + ".pdf")
                    incoming.write_bytes(data)
                    payload["incoming"] = incoming.name
                task = jobs.enqueue(db, IMPORT, payload)
            except Exception:
                if incoming is not None:
                    incoming.unlink(missing_ok=True)
                raise
        _start_worker(db, IMPORT)
        return task


def _queued(db, kind):
    with closing(_connect(db)) as connection:
        return connection.execute("""
            SELECT 1 FROM job_tasks WHERE status='queued' AND kind=? LIMIT 1
        """, (kind,)).fetchone() is not None


def _start_worker(db, kind):
    key = (db, kind)
    if key not in _workers:
        _workers.add(key)
        Thread(target=_drain, args=key, name=kind, daemon=True).start()


def _drain(db, kind):
    key = (db, kind)
    handler = _fetch if kind == FETCH else _import
    handlers = {kind: lambda payload, report: handler(db, payload, report)}
    try:
        while db.is_file():
            if jobs.work_one(db, handlers) is not None:
                continue
            with _queue_lock:
                if not _queued(db, kind):
                    _workers.discard(key)
                    return
    except Exception:
        LOGGER.exception("PDF queue could not be processed")
    with _queue_lock:
        _workers.discard(key)


def _result(paper_id, document_id, page_count, *, cached):
    return {
        "paper_id": paper_id, "document_id": document_id, "page_count": page_count,
        "pdf_url": document_url(document_id), "cached": cached,
    }


def _finish(connection, result, intent, *, upload=False):
    """Publish the attachment and any membership change in the same transaction."""
    pid = result["paper_id"]
    revision = intent.get("revision")
    if _is_trashed(connection, pid):
        # An explicit re-import can restore a previous deletion, never a newer one.
        if not upload or revision is None or catalog.status_revision(connection, pid) > revision:
            raise catalog.CatalogProblem(409, "in_trash", "这篇论文已在回收站中，请先恢复。")
        catalog.restore_membership(connection, pid)
    if intent.get("destination") == "reading":
        status = catalog.join_workbench(connection, pid, expected_revision=revision)
    else:
        status = catalog._get_paper(connection, pid)["status"]
    return dict(result, status=status)


def _current(db, paper_id, intent, document_id=None, *, upload=False):
    # A cache hit must still honor the requested destination. Recheck ownership
    # under the write lock so a racing delete or PDF replacement cannot leak through.
    with closing(_connect(db)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        row = _document_for_paper(connection, paper_id)
        if not row or (document_id and row["id"] != document_id) or not _ready(db, row["id"]):
            return None
        result = _result(paper_id, row["id"], row["page_count"], cached=True)
        return _finish(connection, result, intent, upload=upload)


def _fetch(db, payload, report):
    paper_id = payload["paper_id"]
    current = _current(db, paper_id, payload)
    if current is not None:
        report(95, "已找到本地原件。")
        return current
    paper = catalog.get_paper(db, paper_id)
    _require_active_for_fetch(paper["is_trashed"])
    errors = []
    for kind, url, fallback_filename in _official_sources(paper):
        label = "arXiv" if kind == "arxiv" else "OpenReview"
        report(10, f"正在获取 {label} 原始 PDF。")
        try:
            data, final_url, filename = _download_pdf(url)
        except catalog.CatalogProblem as error:
            errors.append(f"{label}：{error}")
            current = _current(db, paper_id, payload)
            if current is not None:
                return current
            continue
        current = _current(db, paper_id, payload)
        if current is not None:
            return current
        source = _source(kind, filename or fallback_filename, final_url, url)
        document_id = hashlib.sha256(data).hexdigest()
        return _attach(db, paper_id, document_id, data, source, report, intent=payload)
    detail = " ".join(errors) or "未登记可用的官方 PDF 来源。"
    raise catalog.CatalogProblem(502, "pdf_unavailable", detail + " 可下载原件后手动上传 PDF。")


def _import(db, payload, report):
    paper_id = payload["paper_id"]
    document_id = payload["document_id"]
    incoming = _storage(db) / ".incoming" / payload["incoming"] if "incoming" in payload else None
    try:
        kind = "zotero" if payload.get("zotero") else "upload"
        if kind == "zotero":
            _require_active_for_fetch(catalog.get_paper(db, paper_id)["is_trashed"])
        current = (_current(db, paper_id, payload, document_id, upload=kind == "upload")
                   if paper_id is not None else None)
        if current is not None:
            report(95, "已找到相同的本地原件。")
            return current
        data = None
        if not _ready(db, document_id):
            if incoming is None or not incoming.is_file():
                raise catalog.CatalogProblem(404, "upload_missing", "上传的原件已丢失，请重新上传。")
            data = incoming.read_bytes()
            if hashlib.sha256(data).hexdigest() != document_id:
                raise catalog.CatalogProblem(422, "upload_changed", "上传的原件已变更，请重新上传。")
        return _attach(db, paper_id, document_id, data, _source(kind, payload["filename"]), report,
                       batch=payload.get("batch", False), intent=payload)
    finally:
        if incoming is not None:
            incoming.unlink(missing_ok=True)


@contextmanager
def _staged_pdf(db, document_id, data, report, *, expected_arxiv_id=None):
    target = _storage(db) / document_id
    target.parent.mkdir(parents=True, exist_ok=True)
    report(30, "正在解析正文和目录。")
    with PDF_LOCK:
        if _artifact_ready(target):
            yield _manifest_for(db, document_id), None
            return
        with TemporaryDirectory(dir=target.parent) as directory:
            staging = Path(directory) / "assets"
            pages = staging / "pages"
            pages.mkdir(parents=True)
            source = staging / "paper.pdf"
            source.write_bytes(data)
            manifest = render_pdf(source, pages, report, expected_arxiv_id=expected_arxiv_id)
            (staging / "fulltext.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            yield manifest, staging


def _publish(db, document_id, staging):
    target = _storage(db) / document_id
    try:
        staging.rename(target)
    except OSError:
        if not _artifact_ready(target):
            raise
        return False
    return True


def _render_and_publish(db, document_id, data, report, *, expected_arxiv_id=None):
    with _staged_pdf(db, document_id, data, report, expected_arxiv_id=expected_arxiv_id) as (manifest, staging):
        if staging is not None and not _publish(db, document_id, staging):
            return _manifest_for(db, document_id), True
        return manifest, staging is None


def _attach(db, paper_id, document_id, data, source, report, *, batch=False, intent=None):
    if intent is None:
        intent = import_intent(db, "reading")
    cached = _ready(db, document_id)
    if cached:
        manifest = _manifest_for(db, document_id)
    elif batch:
        # Render before taking the database write lock. Only publish if the
        # association is safe, so rejected versions leave no PDF or page cache.
        with _staged_pdf(db, document_id, data, report) as (manifest, staging):
            return _link_document(db, paper_id, document_id, source, report, manifest,
                                  cached=staging is None, batch=True, staging=staging, intent=intent)
    else:
        paper = catalog.get_paper(db, paper_id) if paper_id is not None else None
        if source["kind"] != "upload":
            _require_active_for_fetch(paper["is_trashed"])
        expected_id = catalog.arxiv_id_for(paper) if paper else None
        manifest, cached = _render_and_publish(db, document_id, data, report, expected_arxiv_id=expected_id)
    return _link_document(db, paper_id, document_id, source, report, manifest,
                          cached=cached, batch=batch, intent=intent)


def _is_trashed(connection, paper_id):
    return connection.execute("SELECT 1 FROM paper_trash WHERE paper_id=?", (paper_id,)).fetchone() is not None


def _link_document(db, paper_id, document_id, source, report, manifest, *, cached, batch, intent, staging=None):
    detected_id = manifest["arxiv_id"]
    report(95, "正在更新论文目录。")
    with closing(_connect(db)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        if source["kind"] != "upload":
            # The paper may have been deleted while the download was in flight.
            _require_active_for_fetch(_is_trashed(connection, paper_id))
            existing = _document_for_paper(connection, paper_id)
            if source["kind"] == "zotero" and existing and existing["id"] != document_id:
                raise catalog.CatalogProblem(409, "has_fulltext", "论文已关联其他全文，已保留原件。")
            if existing and _ready(db, existing["id"]):
                result = _result(paper_id, existing["id"], existing["page_count"], cached=True)
                return _finish(connection, result, intent)
        if paper_id is None:
            # A manual attachment can share a PDF with another paper. Batch
            # deduplication must not restore an alias while a live copy exists.
            existing = connection.execute("""
                SELECT p.id FROM paper_fulltext f JOIN papers p ON p.id=f.paper_id
                LEFT JOIN paper_trash t ON t.paper_id=p.id
                WHERE f.document_id=?
                ORDER BY (? AND t.paper_id IS NOT NULL), p.id LIKE 'local:%', p.id LIMIT 1
            """, (document_id, batch)).fetchone()
            if existing is not None:
                pid = existing["id"]
                result = _result(pid, document_id, manifest["page_count"], cached=True)
                if batch:
                    result["import_status"] = "restored" if _is_trashed(connection, pid) else "duplicate"
                if staging is not None:
                    _publish(db, document_id, staging)
                return _finish(connection, result, intent, upload=True)
            if batch:
                # A CSV entry may only have an arXiv DOI. Check every alias for
                # an existing attachment before linking the incoming batch file.
                local_id = "local:" + document_id
                candidates = connection.execute("""
                    SELECT p.id, p.arxiv_id, p.doi, f.document_id
                    FROM papers p LEFT JOIN paper_fulltext f ON f.paper_id=p.id
                    WHERE p.id=? OR lower(p.arxiv_id) LIKE ? || '%'
                       OR lower(p.doi) LIKE '10.48550/arxiv.' || ? || '%'
                    ORDER BY f.document_id IS NULL, p.id LIKE 'local:%', p.id
                """, (local_id, detected_id, detected_id))
                match = next((p for p in candidates if p["id"] == local_id
                              or catalog.arxiv_id_for(p) == detected_id), None)
                if match and match["document_id"]:
                    return {"paper_id": match["id"], "import_status": "conflict"}
            else:
                match = connection.execute("""
                    SELECT id FROM papers WHERE arxiv_id=?
                    ORDER BY id LIKE 'local:%', id LIMIT 1
                """, (detected_id,)).fetchone()
            paper_id = match["id"] if match is not None else "local:" + document_id
        paper = connection.execute("SELECT id, arxiv_id, doi FROM papers WHERE id=?", (paper_id,)).fetchone()
        if paper is None and paper_id == "local:" + document_id:
            short_name = Path(source["filename"]).stem.strip() or "上传论文"
            connection.execute("""
                INSERT INTO papers (id, short_name, title, arxiv_id, year, venue, status, is_classic)
                VALUES (?, ?, ?, ?, 0, '本地上传', 'unread', 0)
            """, (paper_id, short_name, manifest["title"] or short_name, detected_id))
        elif paper is None:
            raise catalog.CatalogProblem(404, "paper_not_found", "论文不存在。")
        else:
            validate_arxiv_identity(catalog.arxiv_id_for(paper), detected_id)
        if staging is not None:
            cached = not _publish(db, document_id, staging)
        connection.execute("INSERT OR IGNORE INTO paper_documents(id,page_count) VALUES (?,?)",
                           (document_id, manifest["page_count"]))
        connection.execute("""
            INSERT INTO paper_fulltext(paper_id,document_id,source) VALUES (?,?,?)
            ON CONFLICT(paper_id) DO UPDATE SET document_id=excluded.document_id, source=excluded.source
        """, (paper_id, document_id, json.dumps(source, ensure_ascii=False)))
        result = _result(paper_id, document_id, manifest["page_count"], cached=cached)
        if batch:
            result["import_status"] = "restored" if _is_trashed(connection, paper_id) else "imported"
        return _finish(connection, result, intent, upload=source["kind"] == "upload")
