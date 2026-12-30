"""Share the workbench catalog, clips and components while isolating reading's caches."""
import hashlib
import json
import shutil
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from time import sleep
from uuid import uuid4

from fastapi import HTTPException
import pymupdf

from backend.library import components, init_catalog as catalog, materials, paper_store, publication
from backend.shared import jobs
from . import store


db_path = None
models = None
extractions = None
_original_roots = None


def init_team(db):
    """Call after the library schema has been initialized, once per server process."""
    global db_path, _original_roots
    from . import summary, team, translate
    path = Path(db).resolve()
    if db_path is not None:
        if db_path != path:
            raise RuntimeError("此进程已经连接另一份工作台数据库。")
        return
    cache = path.with_name(path.name + ".reading")
    _original_roots = (store.ROOT, summary.ROOT, translate.ROOT)
    db_path = path
    store.team = team
    store.ROOT = summary.ROOT = translate.ROOT = cache
    try:
        store.init_db()
        with store._connection() as con:
            con.execute("""CREATE TABLE IF NOT EXISTS reading_shared_ids (
                paper_id TEXT NOT NULL, local_id TEXT NOT NULL, shared_id TEXT NOT NULL,
                PRIMARY KEY (paper_id, local_id))""")
    except Exception:
        close_team()
        raise


def close_team():
    global db_path, models, extractions, _original_roots
    if db_path is not None:
        from . import pipeline, summary, translate
        with pipeline._JOB_LOCK:
            workers = [job["thread"] for job in pipeline.JOBS.values() if job.get("thread")]
        for worker in workers:
            worker.join()
        with pipeline._JOB_LOCK:
            pipeline.JOBS.clear()
        if extractions:
            extractions.pool.shutdown(wait=True, cancel_futures=True)
            extractions = None
        store.ROOT, summary.ROOT, translate.ROOT = _original_roots
        store.team = None
        db_path = _original_roots = None
    models = None


def paper(paper_id):
    try:
        value = catalog.get_paper(db_path, paper_id)
    except catalog.CatalogProblem as exc:
        if exc.status == 404:
            return None
        raise
    document_id = paper_store.available_documents(db_path, paper_id).get(paper_id)
    return {**{key: value.get(key) for key in store.PAPER_FIELDS},
            "is_trashed": value["is_trashed"], "can_fetch": paper_store.can_fetch(value),
            "has_fulltext": bool(document_id), "document_id": document_id}


def papers(*, reading_only=False):
    available = paper_store.available_documents(db_path)
    rows = catalog.list_papers(db_path)
    if reading_only:
        from .component_jobs import snapshot
        rows = [p for p in rows if catalog.in_workbench(p)]
        visible = {p["id"]: available[p["id"]] for p in rows if p["id"] in available}
        counts = {}
        stages, running, failed = catalog_states(visible, block_counts=counts)
        methods = snapshot(db_path, {pid: visible[pid] for pid, state in stages.items()
                                     if state["full"]}) if extractions else {}
    else:
        # Legacy lists only need counts. Check versions against the same bulk
        # attachment lookup without opening a separate database per paper.
        current = _current_documents(available)
        with store._connection() as con:
            counts = {pid: n for pid, n in con.execute("SELECT paper_id,count(*) FROM blocks GROUP BY paper_id")
                      if pid in current}
    publication.enrich(db_path, rows)
    fields = ("id", "short_name", "title", "venue", "publication_venue", "publication_year", "status", "is_trashed")
    result = []
    for paper in rows:
        pid = paper["id"]
        item = {key: paper[key] for key in fields}
        item.update(has_fulltext=pid in available, can_fetch=paper_store.can_fetch(paper),
                    block_count=counts.get(pid, 0))
        if reading_only:
            item.update(authors=paper.get("authors", []), doi=paper.get("doi"),
                        component_extraction=methods.get(pid),
                        reading_stages=stages.get(pid, {"summary": False, "translate": False, "full": False}),
                        reading_running=pid in running, reading_failed=pid in failed)
        result.append(item)
    return result


def review_catalog(cached):
    # Reviews are available for catalog papers even before any PDF has been segmented.
    titles = {row["id"]: row["first_title"] for row in cached}
    return [{"id": p["id"], "title": p["title"], "venue": p.get("venue"),
             "openreview_forum": p.get("openreview_forum"),
             "first_title": titles.get(p["id"])} for p in catalog.list_papers(db_path)]


def set_status(paper_id, status):
    try:
        catalog.set_paper_status(db_path, paper_id, status)
    except catalog.CatalogProblem as exc:
        if exc.status == 404:
            return None
        raise HTTPException(exc.status, str(exc)) from exc
    return paper(paper_id)


def import_pdf(upload):
    data = upload.file.read(paper_store.MAX_PDF_BYTES + 1)
    try:
        task = paper_store.enqueue_import(db_path, data, filename=upload.filename or "paper.pdf", destination="reading")
    except catalog.CatalogProblem as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    while task["status"] in ("queued", "running"):
        sleep(0.1)
        task = jobs.get_task(db_path, task["id"])
    if task["status"] != "succeeded":
        raise HTTPException(422, task.get("error") or "论文导入失败")
    return task["result"]["paper_id"]


def source_token(original):
    folder = original.parent.name
    if paper_store.SHA256.fullmatch(folder):
        return folder
    with original.open("rb") as incoming:
        return hashlib.file_digest(incoming, "sha256").hexdigest()


def _matches_document(marker, token):
    try:
        return marker.read_text() == token
    except (OSError, UnicodeError):
        return False


def _current_documents(documents):
    from .summary import paper_dir
    return {pid: token for pid, token in documents.items()
            if _matches_document(paper_dir(pid) / "document-id", token)}


def current_document(paper_id):
    """Return the PDF token only if the reading cache is for this exact source."""
    from .summary import paper_dir
    marker = paper_dir(paper_id) / "document-id"
    if not marker.is_file():
        return None
    try:
        original = paper_store.source_pdf(db_path, paper_id)
    except catalog.CatalogProblem:
        return None
    token = source_token(original)
    return token if _matches_document(marker, token) else None


def current_edition(paper_id):
    return current_document(paper_id) is not None


def mark_complete(pdf_path):
    folder = Path(pdf_path).parent
    token = (folder / "document-id").read_text()
    (folder / "processed-document").write_text(token)


def stage_state(paper_id, token, blocks, saved):
    """The old processed-document marker describes the full workflow only."""
    from . import pipeline, summary
    state = {"summary": False, "translate": False, "full": False}
    if not token or not blocks:
        return state
    directory = summary.paper_dir(paper_id)
    state["summary"] = bool(saved and saved.get("items"))
    complete = directory / "processed-document"
    if not any(map(pipeline._missing, pipeline.body_blocks(blocks))):
        by_page = defaultdict(list)
        for row in blocks:
            by_page[row["page"]].append(row)
        pdf = directory / "paper.pdf"
        if pdf.is_file():
            try:
                selected = pipeline.selected_pages(pdf, None)
            except (OSError, ValueError, RuntimeError, pymupdf.FileDataError):
                return state  # Existing text stays readable until prepare repairs the local PDF.
            state["translate"] = (
                len(pipeline.reusable_pages(directory, by_page, selected)) == len(selected)
                and not pipeline.recoverable_blocks(paper_id, directory, blocks, set(selected)))
    state["full"] = state["summary"] and state["translate"] and _matches_document(complete, token)
    return state


def catalog_states(documents, *, block_counts=None):
    """Expose only reading results for the exact PDF currently shown in the catalog."""
    from . import pipeline
    current = _current_documents(documents)
    if not current:
        return {}, set(), set()
    with pipeline._JOB_LOCK:
        jobs = {pid: job for pid, job in pipeline.JOBS.items()
                if pid in current and job.get("mode") != "review"}
        running = {pid for pid, job in jobs.items() if not job["finished"]}
        failed = {pid for pid, job in jobs.items() if job["finished"] and job.get("errors")}
    blocks, saved = store.stage_inputs(current)
    if block_counts is not None:
        block_counts.update({pid: len(rows) for pid, rows in blocks.items()})
    stages = {pid: stage_state(pid, current[pid], rows, saved.get(pid)) for pid, rows in blocks.items()}
    return stages, running, failed


def _archive_version(paper_id, directory, incoming):
    """Keep old answers and manually edited data local before installing a different PDF."""
    archive = store.ROOT / "versions" / directory.name / uuid4().hex
    shutil.copytree(directory, archive, ignore=shutil.ignore_patterns(incoming.name))
    with store._connection() as db:
        components = [dict(row) for row in db.execute("SELECT * FROM components WHERE paper_id=?", (paper_id,))]
    record = {"paper_id": paper_id, "blocks": store.get_blocks(paper_id),
              "summary": store.get_summary(paper_id), "components": components}
    (archive / "reading-records.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")


def prepare(paper_id, mode=None):
    from . import pipeline, summary
    from .router import _discard_previous_version, _inspect_pdf
    record = paper(paper_id)
    if record is None:
        raise HTTPException(404, "论文不在工作台目录中")
    if record.get("is_trashed"):
        raise HTTPException(409, "论文已移入回收站，请先恢复")
    if mode not in (None, "full", "summary", "translate"):
        raise HTTPException(422, "未知的精读处理方式")
    try:
        original = paper_store.source_pdf(db_path, paper_id)
    except catalog.CatalogProblem as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    directory = summary.paper_dir(paper_id)
    local_pdf = directory / "paper.pdf"
    token = source_token(original)
    marker = directory / "document-id"

    def current():
        return (local_pdf.is_file() and _matches_document(marker, token)
                and source_token(local_pdf) == token)

    def install(running):
        if current():
            store.upsert_paper(record)
            return
        if running:
            raise HTTPException(409, "此论文的旧版本仍在处理，请稍后开始新版精读")
        _inspect_pdf(original)
        directory.mkdir(parents=True, exist_ok=True)
        store.upsert_paper(record)
        temporary = directory / (uuid4().hex + ".pdf")
        try:
            shutil.copyfile(original, temporary)
            confirmed = _matches_document(marker, token) or (
                not marker.exists() and local_pdf.is_file() and source_token(local_pdf) == token)
            if not confirmed and (any(p != temporary for p in directory.iterdir()) or
                                  store.get_blocks(paper_id) or store.get_summary(paper_id)):
                _archive_version(paper_id, directory, temporary)
                _discard_previous_version(paper_id, directory)
            temporary.replace(local_pdf)
            marker.write_text(token)
        finally:
            temporary.unlink(missing_ok=True)

    with pipeline._JOB_LOCK:
        job = pipeline.job_snapshot(paper_id)
        if not job["finished"]:
            if current() and job.get("mode") == (mode or "full"):
                return {"paper_id": paper_id}
            raise HTTPException(409, "这篇论文有任务正在处理，请先等待当前任务结束")
        if current():
            blocks = store.get_blocks(paper_id)
            completed = directory / "processed-document"
            if mode is None and blocks and _matches_document(completed, token):
                return {"paper_id": paper_id}
            stages = stage_state(paper_id, token, blocks, store.get_summary(paper_id))
            if mode and stages[mode]:
                return {"paper_id": paper_id}
        if mode in ("summary", "translate"):
            pipeline.start_upload(paper_id, local_pdf, install, mode=mode)
        else:
            pipeline.start_upload(paper_id, local_pdf, install)
    return {"paper_id": paper_id}


def publish_blocks(cache, paper_id, blocks):
    """Keep durable source IDs and crops across PDF replacement and resegmentation."""
    from .summary import paper_dir
    root = paper_dir(paper_id)
    token = (root / "document-id").read_text()
    archive = db_path.with_name(db_path.name + ".reading") / "sources"
    archive.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as shared, shared:
        shared.execute("PRAGMA foreign_keys=ON")
        cache.execute("DELETE FROM reading_shared_ids WHERE paper_id=?", (paper_id,))
        for block in blocks:
            local_id = block["id"]
            identity = json.dumps([token, local_id, block["bbox"], block["kind"], block["en"]],
                                  ensure_ascii=False).encode()
            key = "reading-" + hashlib.sha256(identity).hexdigest() + "-" + local_id
            original = root / "img" / (local_id + ".png")
            target = archive / (key + ".png")
            if original.is_file() and not target.exists():
                temporary = archive / (uuid4().hex + ".tmp")
                try:
                    shutil.copyfile(original, temporary)
                    temporary.replace(target)
                finally:
                    temporary.unlink(missing_ok=True)
            shared.execute("""INSERT INTO blocks(paper_id,id,page,bbox,kind,img,en,zh,notes)
                VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(paper_id,id) DO UPDATE SET
                zh=excluded.zh, notes=excluded.notes, img=excluded.img""",
                (paper_id, key, block["page"], json.dumps(block["bbox"]), block["kind"],
                 token + "/" + target.name if target.is_file() else None, block["en"], block["zh"],
                 json.dumps(block["notes"], ensure_ascii=False)))
            cache.execute("INSERT INTO reading_shared_ids VALUES(?,?,?)", (paper_id, local_id, key))


def collect(paper_id, block_id, tags, note):
    if block_id.startswith("reading-"):
        with closing(sqlite3.connect(db_path)) as con:
            found = con.execute("SELECT 1 FROM blocks WHERE paper_id=? AND id=?", (paper_id, block_id)).fetchone()
        if not found:
            return None
    else:
        if not current_edition(paper_id):
            raise HTTPException(409, "论文版本已更新，请重新打开精读后收藏")
        with store._connection() as con:
            link = con.execute("SELECT shared_id FROM reading_shared_ids WHERE paper_id=? AND local_id=?",
                               (paper_id, block_id)).fetchone()
        if not link:
            return None
        block_id = link[0]
    return materials.collect(db_path, {"paper_id": paper_id, "block_id": block_id, "tags": tags,
                                       "note": note, "type": "source_clip"})[1]
