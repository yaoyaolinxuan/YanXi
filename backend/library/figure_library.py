"""Discover figure locations and cache graphics extracted by explicit request."""
import json
import logging
import math
import re
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from urllib.parse import quote, unquote, urlencode, urlsplit

from backend.shared import jobs
from . import figure_extraction, paper_store
from .init_catalog import CatalogProblem
from .pdf_runtime import PDF_LOCK


LOGGER = logging.getLogger(__name__)
INDEX_JOB = "library.extract_figures"  # Existing queued jobs now discover figure locations only.
EXTRACT_JOB = "library.extract_figure"
ACTIVE = {"queued", "running"}
_lock = threading.Lock()
_workers = set()


def _connect(db):
    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    return connection


def initialize(db):
    db = Path(db).resolve()
    with _lock, closing(_connect(db)) as con, con:
        con.executescript("""
            CREATE TABLE IF NOT EXISTS figure_scans(
                document_id TEXT PRIMARY KEY, task_id TEXT, ready INTEGER NOT NULL DEFAULT 0,
                version INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS document_figures(
                document_id TEXT NOT NULL, id TEXT NOT NULL, page INTEGER NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY(document_id,id));
            CREATE TABLE IF NOT EXISTS figure_candidates(
                document_id TEXT NOT NULL, id TEXT NOT NULL, page INTEGER NOT NULL,
                data TEXT NOT NULL, task_id TEXT, PRIMARY KEY(document_id,id));
        """)
        con.execute("BEGIN IMMEDIATE")
        if "version" not in {row["name"] for row in con.execute("PRAGMA table_info(figure_scans)")}:
            con.execute("ALTER TABLE figure_scans ADD COLUMN version INTEGER NOT NULL DEFAULT 0")
    with _lock:
        if _pending(db):
            _start(db)


def _folder(db, doc):
    if not re.fullmatch(r"[a-f0-9]{64}", doc):
        raise _not_found()
    return Path(db).parent / "paper-figures" / doc


def _doc_id(db, paper_id):
    return paper_store.fulltext(db, paper_id)["document_id"]


def _not_found():
    return CatalogProblem(404, "figure_not_found", "找不到这张图，请在当前论文图集中选择。")


def _asset_path(db, doc, item, suffix):
    key = {"svg": "svg_file", "png": "image_file"}.get(suffix)
    name = item.get(key)
    return _folder(db, doc) / Path(name).name if isinstance(name, str) and name else None


def _complete(db, doc, item):
    return item is not None and all(
        path is not None and path.is_file() for path in (_asset_path(db, doc, item, "png"),
                                                        _asset_path(db, doc, item, "svg"))
    )


def _asset(con, doc, figure_id):
    row = con.execute("SELECT data FROM document_figures WHERE document_id=? AND id=?", (doc, figure_id)).fetchone()
    return json.loads(row["data"]) if row else None


def _view(item, paper_id, doc, status, task=None):
    hidden = {"svg_file", "image_file", "svg_url", "image_url"}
    figure = {key: value for key, value in item.items() if key not in hidden}
    figure["status"] = status
    figure["reader_url"] = "#source?" + urlencode({"paper": paper_id, "figures": 1,
                                                 "figure": item["id"], "page": item["page"]})
    if status == "ready":
        base = "/api/library/figure-assets/" + doc + "/" + quote(item["id"], safe="")
        figure.update(image_url=base + ".png", svg_url=base + ".svg")
    elif status == "extracting":
        figure["task_id"] = task["id"]
    elif status == "error":
        figure["error"] = task["error"] or "图件文件不完整，请重新提取。"
    return figure


def _scan_row(con, doc):
    return con.execute("SELECT task_id,ready,version FROM figure_scans WHERE document_id=?", (doc,)).fetchone()


def _indexed(scan):
    return scan is not None and bool(scan["ready"]) and scan["version"] == figure_extraction.VERSION


def _candidate(con, doc, figure_id):
    if not _indexed(_scan_row(con, doc)):
        return None
    return con.execute("SELECT data,task_id FROM figure_candidates WHERE document_id=? AND id=?",
                       (doc, figure_id)).fetchone()


def _saved_legacy_asset(con, paper_id, figure_id):
    row = con.execute("SELECT details FROM material_sources WHERE paper_id=? AND block_id=?",
                      (paper_id, figure_id)).fetchone()
    if row:
        source = json.loads(row["details"])
        path = urlsplit(source.get("image_url") or "").path
        match = re.fullmatch(r"/api/library/figure-assets/([a-f0-9]{64})/([^/]+)\.png", path)
        if match and unquote(match[2]) == figure_id:
            return match[1], _asset(con, match[1], figure_id)
    return None, None


def list_figures(db, paper_id, *, selected_id=None):
    doc = _doc_id(db, paper_id)
    with closing(_connect(db)) as con:
        scan = _scan_row(con, doc)
        ready = _indexed(scan)
        candidates = con.execute("SELECT data,task_id FROM figure_candidates WHERE document_id=? ORDER BY page,rowid",
                                 (doc,)).fetchall() if ready else []
        assets = {row["id"]: json.loads(row["data"]) for row in con.execute(
            "SELECT id,data FROM document_figures WHERE document_id=? ORDER BY page,rowid", (doc,))}
        selected_doc, selected_asset = doc, assets.get(selected_id)
        if selected_id and not _complete(db, doc, selected_asset):
            selected_doc, selected_asset = _saved_legacy_asset(con, paper_id, selected_id)

    figures = []
    for row in candidates:
        candidate = json.loads(row["data"])
        asset = assets.pop(candidate["id"], None)
        if _complete(db, doc, asset):
            figures.append(_view(asset, paper_id, doc, "ready"))
            continue
        task = jobs.get_task(db, row["task_id"]) if row["task_id"] else None
        status = "available"
        if task:
            status = "extracting" if task["status"] in ACTIVE else "error"
        figures.append(_view(candidate, paper_id, doc, status, task))
    figures.extend(_view(item, paper_id, doc, "ready") for item in assets.values()
                   if item.get("mode") == "manual" and _complete(db, doc, item))
    if selected_id and all(item["id"] != selected_id for item in figures) and _complete(db, selected_doc, selected_asset):
        figures.append(_view(selected_asset, paper_id, selected_doc, "ready"))

    manifest = {"ready": ready, "figures": sorted(figures, key=lambda item: item["page"])}
    if not ready and scan and scan["task_id"]:
        task = jobs.get_task(db, scan["task_id"])
        if task and task["status"] in ACTIVE:
            manifest["task_id"] = task["id"]
    return manifest


def figure(db, paper_id, figure_id):
    """Resolve a completed figure for materials that reference it."""
    doc = _doc_id(db, paper_id)
    with closing(_connect(db)) as con:
        item = _asset(con, doc, figure_id)
        if _complete(db, doc, item):
            return _view(item, paper_id, doc, "ready")
        if _candidate(con, doc, figure_id):
            raise CatalogProblem(409, "figure_not_ready", "请先提取这张图，再收藏或使用。")
    raise _not_found()


def asset_file(db, doc, figure_id, suffix):
    _folder(db, doc)
    with closing(_connect(db)) as con:
        item = _asset(con, doc, figure_id)
    if _complete(db, doc, item):
        path = _asset_path(db, doc, item, suffix)
        if path is not None:
            return path
    raise _not_found()


def _save(con, doc, item):
    con.execute("""INSERT INTO document_figures(document_id,id,page,data) VALUES (?,?,?,?)
        ON CONFLICT(document_id,id) DO UPDATE SET page=excluded.page,data=excluded.data""",
        (doc, item["id"], item["page"], json.dumps(item, ensure_ascii=False)))


def _scan(db, payload, progress):
    paper_id, doc = payload["paper_id"], payload["document_id"]
    original = paper_store.document_file(db, doc)
    with PDF_LOCK:
        result = figure_extraction.discover_figures(original, progress)
    candidates = result["figures"]
    with closing(_connect(db)) as con, con:
        con.execute("DELETE FROM figure_candidates WHERE document_id=?", (doc,))
        con.executemany("INSERT INTO figure_candidates(document_id,id,page,data) VALUES (?,?,?,?)", [
            (doc, candidate["id"], candidate["page"], json.dumps(candidate, ensure_ascii=False))
            for candidate in candidates
        ])
        con.execute("""INSERT INTO figure_scans(document_id,ready,version) VALUES (?,1,?)
            ON CONFLICT(document_id) DO UPDATE SET ready=1,version=excluded.version""",
            (doc, figure_extraction.VERSION))
    return {"paper_id": paper_id, "count": len(candidates)}


def _extract(db, payload, progress):
    paper_id, doc, figure_id = payload["paper_id"], payload["document_id"], payload["figure_id"]
    with closing(_connect(db)) as con:
        item = _asset(con, doc, figure_id)
        if _complete(db, doc, item):
            return {"figure": _view(item, paper_id, doc, "ready"), "cached": True}
        stored = _candidate(con, doc, figure_id)
    if not stored:
        raise _not_found()
    candidate = json.loads(stored["data"])
    original = paper_store.document_file(db, doc)
    with PDF_LOCK:
        item = figure_extraction.extract_selected_figure(original, _folder(db, doc), candidate, progress)
    if item["id"] != figure_id or not _complete(db, doc, item):
        raise CatalogProblem(500, "figure_incomplete", "未能生成这张图的完整文件，请重试。")
    with closing(_connect(db)) as con, con:
        _save(con, doc, item)
    return {"figure": _view(item, paper_id, doc, "ready"), "cached": False}


def _pending(db):
    with closing(_connect(db)) as con:
        return con.execute("SELECT 1 FROM job_tasks WHERE kind IN (?,?) AND status='queued' LIMIT 1",
                           (INDEX_JOB, EXTRACT_JOB)).fetchone() is not None


def _drain(db):
    handlers = {INDEX_JOB: lambda data, report: _scan(db, data, report),
                EXTRACT_JOB: lambda data, report: _extract(db, data, report)}
    try:
        while db.is_file():
            if jobs.work_one(db, handlers) is not None:
                continue
            with _lock:
                if not _pending(db):
                    _workers.discard(db)
                    return
    except sqlite3.OperationalError:
        if db.is_file():
            LOGGER.exception("Figure job queue could not be processed")
    with _lock:
        _workers.discard(db)


def _start(db):
    if db not in _workers:
        _workers.add(db)
        threading.Thread(target=_drain, args=(db,), name="library-figures", daemon=True).start()


def request_scan(db, paper_id):
    db = Path(db).resolve()
    doc = _doc_id(db, paper_id)
    with _lock, closing(_connect(db)) as con:
        row = _scan_row(con, doc)
        if _indexed(row):
            return 200, list_figures(db, paper_id)
        task = jobs.get_task(db, row["task_id"]) if row and row["task_id"] else None
        if not task or task["status"] not in ACTIVE:
            task = jobs.enqueue(db, INDEX_JOB, {"paper_id": paper_id, "document_id": doc})
            with con:
                con.execute("""INSERT INTO figure_scans(document_id,task_id,ready) VALUES (?,?,0)
                    ON CONFLICT(document_id) DO UPDATE SET task_id=excluded.task_id""", (doc, task["id"]))
        _start(db)
    return 202, {"task_id": task["id"]}


def request_extract(db, paper_id, figure_id):
    db = Path(db).resolve()
    doc = _doc_id(db, paper_id)
    with _lock, closing(_connect(db)) as con:
        item = _asset(con, doc, figure_id)
        if _complete(db, doc, item):
            return 200, {"figure": _view(item, paper_id, doc, "ready"), "cached": True}
        row = _candidate(con, doc, figure_id)
        if not row:
            raise _not_found()
        task = jobs.get_task(db, row["task_id"]) if row["task_id"] else None
        if not task or task["status"] not in ACTIVE:
            task = jobs.enqueue(db, EXTRACT_JOB, {"paper_id": paper_id, "document_id": doc, "figure_id": figure_id})
            with con:
                con.execute("UPDATE figure_candidates SET task_id=? WHERE document_id=? AND id=?",
                            (task["id"], doc, figure_id))
        _start(db)
    return 202, {"task_id": task["id"]}


def crop(db, paper_id, data):
    page, bbox = data.get("page"), data.get("bbox")
    manifest = paper_store.fulltext(db, paper_id)
    if type(page) is not int or not 1 <= page <= manifest["page_count"]:
        raise CatalogProblem(422, "invalid_page", "请选择论文中已有的页。")
    if (not isinstance(bbox, list) or len(bbox) != 4
            or not all(type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1 for v in bbox)
            or bbox[0] >= bbox[2] or bbox[1] >= bbox[3]):
        raise CatalogProblem(422, "invalid_crop", "请在页面内框出一个有宽度和高度的区域。")
    doc = manifest["document_id"]
    original = paper_store.document_file(db, doc)
    try:
        with PDF_LOCK:
            item = figure_extraction.extract_figure_region(original, _folder(db, doc), page, bbox)
    except ValueError as exc:
        raise CatalogProblem(422, "invalid_crop", str(exc)) from exc
    with closing(_connect(db)) as con, con:
        _save(con, doc, item)
    return _view(item, paper_id, doc, "ready")
