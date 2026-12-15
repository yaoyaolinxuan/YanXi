"""Share the workbench catalog, clips and components while isolating reading's caches."""
import hashlib
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from time import sleep
from uuid import uuid4

from fastapi import HTTPException

from backend.library import components, init_catalog as catalog, materials, paper_store
from backend.shared import jobs
from . import store


db_path = None
models = None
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
    global db_path, models, _original_roots
    if db_path is not None:
        from . import pipeline, summary, translate
        with pipeline._JOB_LOCK:
            workers = [job["thread"] for job in pipeline.JOBS.values() if job.get("thread")]
        for worker in workers:
            worker.join()
        with pipeline._JOB_LOCK:
            pipeline.JOBS.clear()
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
    return {**{key: value.get(key) for key in store.PAPER_FIELDS},
            "has_fulltext": paper_store.has_fulltext(db_path, paper_id)}


def papers():
    available = paper_store.available_paper_ids(db_path)
    with store._connection() as con:
        counts = dict(con.execute("SELECT paper_id,count(*) FROM blocks GROUP BY paper_id"))
    return [{**{k: p[k] for k in ("id", "short_name", "title", "venue", "status")},
             "has_fulltext": p["id"] in available,
             "block_count": counts.get(p["id"], 0) if p["id"] in counts and current_edition(p["id"]) else 0}
            for p in catalog.list_papers(db_path)]


def review_catalog(cached):
    # Reviews are available for catalog papers even before any PDF has been segmented.
    titles = {row["id"]: row["first_title"] for row in cached}
    return [{"id": p["id"], "title": p["title"], "venue": p.get("venue"),
             "openreview_forum": p.get("openreview_forum"),
             "first_title": titles.get(p["id"])} for p in catalog.list_papers(db_path)]


def set_status(paper_id, status):
    if paper(paper_id) is None:
        return None
    catalog.set_paper_status(db_path, paper_id, status)
    return paper(paper_id)


def import_pdf(upload):
    data = upload.file.read(paper_store.MAX_PDF_BYTES + 1)
    try:
        task = paper_store.enqueue_import(db_path, data, filename=upload.filename or "paper.pdf")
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


def current_edition(paper_id):
    from .summary import paper_dir
    marker = paper_dir(paper_id) / "document-id"
    if not marker.is_file():
        return False
    try:
        original = paper_store.source_pdf(db_path, paper_id)
    except catalog.CatalogProblem:
        return False
    return marker.read_text() == source_token(original)


def mark_complete(pdf_path):
    folder = Path(pdf_path).parent
    token = (folder / "document-id").read_text()
    (folder / "processed-document").write_text(token)


def prepare(paper_id):
    from . import pipeline, summary
    from .router import _discard_previous_version, _inspect_pdf
    record = paper(paper_id)
    if record is None:
        raise HTTPException(404, "论文不在工作台目录中")
    try:
        original = paper_store.source_pdf(db_path, paper_id)
    except catalog.CatalogProblem as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    directory = summary.paper_dir(paper_id)
    local_pdf = directory / "paper.pdf"
    token = source_token(original)
    marker = directory / "document-id"

    def current():
        return local_pdf.is_file() and marker.is_file() and marker.read_text() == token

    def install(running):
        if current():
            return
        if running:
            raise HTTPException(409, "此论文的旧版本仍在处理，请稍后开始新版精读")
        _inspect_pdf(original)
        directory.mkdir(parents=True, exist_ok=True)
        store.upsert_paper(record)
        temporary = directory / (uuid4().hex + ".pdf")
        try:
            shutil.copyfile(original, temporary)
            if local_pdf.exists():
                _discard_previous_version(paper_id, directory)
            temporary.replace(local_pdf)
            marker.write_text(token)
        finally:
            temporary.unlink(missing_ok=True)

    with pipeline._JOB_LOCK:
        completed = directory / "processed-document"
        if current() and completed.is_file() and completed.read_text() == token and store.get_blocks(paper_id):
            return {"paper_id": paper_id}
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
