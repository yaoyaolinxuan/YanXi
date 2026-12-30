"""阅读工作台接口。"""

import hashlib
import json
import os
import re
from importlib import import_module
from inspect import iscoroutinefunction
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal

import pymupdf
from fastapi import APIRouter, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, StringConstraints
from starlette.concurrency import run_in_threadpool

from . import pipeline, reviews, segment, store
from .llm import LLMError

router = APIRouter(prefix="/api/reading")


class StatusBody(BaseModel):
    status: store.Status


class PrepareBody(BaseModel):
    mode: Literal["full", "summary", "translate"] = "full"


class SectionBody(BaseModel):
    start_id: Annotated[str, StringConstraints(pattern=r"^p[1-9][0-9]*-b[1-9][0-9]*$", max_length=40)]


class MaterialBody(BaseModel):
    paper_id: str
    block_id: str
    tags: list[str] = Field(default_factory=list)
    note: str = ""


class QuestionBody(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def require_paper(paper_id):
    paper = store.get_paper(paper_id)
    if paper is None:
        raise HTTPException(404, "找不到这篇论文")
    return paper


@router.get("/papers")
def papers(scope: str | None = None):
    if store.team and scope == "reading":
        return store.team.papers(reading_only=True)
    return store.list_papers()


@router.get("/reviews/availability")
def review_availability():
    return reviews.availability()


def _inspect_pdf(path):
    try:
        with segment._PDF_LOCK, pymupdf.open(path) as doc:
            if not doc.is_pdf or doc.needs_pass or not len(doc):
                raise HTTPException(400, "请上传可读取的 PDF")
            first = doc[0].get_text()
            if not first.strip() and not any(doc[i].get_text().strip() for i in range(1, len(doc))):
                raise HTTPException(400, "暂不支持扫描版 PDF")
            match = re.search(r"\barxiv\s*:\s*(\d{4}\.\d{4,5})(?:v\d+)?\b", first, re.I)
            return match[1] if match else None, (doc.metadata.get("title") or "").strip()
    except (pymupdf.FileDataError, RuntimeError, ValueError) as exc:
        raise HTTPException(400, "请上传可读取的 PDF") from exc


def _discard_previous_version(paper_id, directory):
    # 新版本的同名块可能对应不同原文。保留用户的素材、阅读状态和非提取组件。
    with store._connection() as db:
        for table in ("blocks", "summaries"):
            db.execute(f"DELETE FROM {table} WHERE paper_id=?", (paper_id,))
        db.execute("DELETE FROM components WHERE paper_id=? AND origin='extracted'", (paper_id,))
        if store.team:
            db.execute("DELETE FROM reading_shared_ids WHERE paper_id=?", (paper_id,))
    for pattern in ("blocks.json", "glossary.json", "summary.json", "components.json", "processed-document",
                    "seg/p*.json", "tr/p*.json", store.qa_cache_filename()):
        for old in directory.glob(pattern):
            old.unlink()


@router.post("/papers")
def upload_paper(file: UploadFile):
    if store.team:
        # In the integrated workbench only an explicit /prepare starts reading.
        return {"paper_id": store.team.import_pdf(file)}
    root = store.ROOT / "data" / "papers"
    root.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=root, suffix=".pdf", delete_on_close=False) as tmp:
        incoming = Path(tmp.name)
        digest = hashlib.sha1()
        while chunk := file.file.read(1024 * 1024):
            tmp.write(chunk)
            digest.update(chunk)
        tmp.close()
        arxiv_id, title = _inspect_pdf(incoming)
        paper_id = "arxiv:" + arxiv_id if arxiv_id else "local:" + digest.hexdigest()[:10]
        directory = root / store.paper_folder(paper_id)
        path = directory / "paper.pdf"

        def prepare(running):
            same = False
            if path.exists():
                with path.open("rb") as existing:
                    same = hashlib.file_digest(existing, "sha1").digest() == digest.digest()
            if running:
                if not same:
                    raise HTTPException(409, "这篇论文正在处理中，请在结束后上传新版本")
                return
            paper = store.get_paper(paper_id) or {}
            filename = Path(file.filename or "").stem
            store.upsert_paper({"id": paper_id, "arxiv_id": arxiv_id,
                                "title": paper.get("title") or title or filename or paper_id,
                                "short_name": paper.get("short_name") or directory.name})
            if not same:
                directory.mkdir(parents=True, exist_ok=True)
                if path.exists():
                    _discard_previous_version(paper_id, directory)
                incoming.replace(path)

        pipeline.start_upload(paper_id, path, prepare)
    return {"paper_id": paper_id}


@router.post("/papers/{paper_id:path}/prepare")
def prepare_paper(paper_id: str, body: PrepareBody | None = None):
    if not store.team:
        raise HTTPException(409, "请在研析工作台打开已收藏的 PDF")
    return store.team.prepare(paper_id, body.mode if body else None)


@router.get("/papers/{paper_id:path}/job")
def paper_job(paper_id: str):
    return pipeline.job_snapshot(paper_id, current_only=True)


@router.post("/papers/{paper_id:path}/translate-section", status_code=202)
def translate_section(paper_id: str, body: SectionBody):
    require_paper(paper_id)
    try:
        started = pipeline.start_section(paper_id, body.start_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if not started:
        raise HTTPException(409, "论文正在处理中，请等待当前任务结束")
    return {"paper_id": paper_id, "section_start": body.start_id}


@router.get("/papers/{paper_id:path}/progress")
def paper_progress(paper_id: str):
    async def stream():
        async for event in pipeline.job_events(paper_id):
            if event is None:
                yield ": keep-alive\n\n"
            else:
                kind = "event: done\n" if event["stage"] == "done" else ""
                yield kind + "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _reading_scope(paper_id, token):
    """Opaque local-storage key. Never send a database path or paper text to the client."""
    if store.team:
        workspace = store.team.db_path
    else:
        from .summary import paper_dir
        workspace = Path(os.environ.get("APP_DB", store.ROOT / "data/app.db"))
        source = paper_dir(paper_id) / "paper.pdf"
        if not source.is_file():
            return None
        with source.open("rb") as pdf:
            token = hashlib.file_digest(pdf, "sha256").hexdigest()
    key = json.dumps([str(workspace.resolve()), paper_id, token])
    return hashlib.sha256(key.encode()).hexdigest()


@router.post("/papers/{paper_id:path}/review", status_code=202)
def prepare_review(paper_id: str):
    paper = require_paper(paper_id)
    if paper.get("is_trashed"):
        raise HTTPException(409, "论文已移入回收站，请先恢复")
    if store.team:
        store.upsert_paper(paper)
    if not pipeline.start_review(paper_id):
        raise HTTPException(409, "论文正在处理中，请等待当前任务结束")
    return {"paper_id": paper_id}


@router.get("/papers/{paper_id:path}/review/originals")
def review_originals(paper_id: str):
    require_paper(paper_id)
    data = reviews.originals(paper_id)
    if not data:
        raise HTTPException(404, "这篇论文暂无审稿原文")
    return data


@router.get("/papers/{paper_id:path}/review/preview")
def review_preview(paper_id: str):
    paper = require_paper(paper_id)
    return reviews.preview(paper, store.get_blocks(paper_id))


def _pdf_pages(paper_id):
    if store.team:
        from backend.library import paper_store
        return paper_store.fulltext_page_count(store.team.db_path, paper_id)
    from .summary import paper_dir
    source = paper_dir(paper_id) / "paper.pdf"
    try:
        return len(pipeline.selected_pages(source, None)) if source.is_file() else None
    except (OSError, ValueError, RuntimeError, pymupdf.FileDataError):
        return None


@router.get("/papers/{paper_id:path}/component-job")
def paper_component_job(paper_id: str):
    """Poll the independent queue without reading the manuscript or recomputing the catalog."""
    from .component_jobs import snapshot
    if not store.team or not store.team.extractions:
        raise HTTPException(503, "请在研析工作台中提取组件。")
    paper = require_paper(paper_id)
    token = store.team.current_document(paper_id)
    if not token or paper["is_trashed"]:
        raise HTTPException(409, "全文已变更或论文已移入回收站。")
    return {"reading_scope": _reading_scope(paper_id, token),
            "component_extraction": snapshot(store.team.db_path, {paper_id: token})[paper_id]}


@router.post("/papers/{paper_id:path}/status")
def change_status(paper_id: str, body: StatusBody):
    paper = store.set_status(paper_id, body.status)
    if paper is None:
        raise HTTPException(404, "找不到这篇论文")
    return paper


@router.post("/materials")
def save_material(body: MaterialBody):
    material = store.add_material(body.paper_id, body.block_id, body.tags, body.note)
    if material is None:
        raise HTTPException(404, "这篇论文中找不到该块")
    return material


@router.post("/papers/{paper_id:path}/qa")
async def ask(paper_id: str, body: QuestionBody):
    await run_in_threadpool(require_paper, paper_id)
    if store.team and (not await run_in_threadpool(store.team.current_edition, paper_id)
                       or not await run_in_threadpool(store.get_blocks, paper_id)):
        raise HTTPException(409, "请先开始精读并等待原文块就绪后提问")
    module = "backend.reading.qa"
    try:
        answer = getattr(import_module(module), "answer", None)
    except ModuleNotFoundError as exc:
        if exc.name != module:
            raise
        answer = None
    if not callable(answer):
        raise HTTPException(501, "问答还没接上")
    try:
        if iscoroutinefunction(answer):
            return await answer(paper_id, body.question)
        return await run_in_threadpool(answer, paper_id, body.question)
    except LLMError as exc:
        if store.team is None:
            raise
        raise HTTPException(exc.status, str(exc)) from exc


class ExtractionBody(BaseModel):
    paper_ids: list[str] = Field(min_length=1)


@router.get("/component-jobs")
def component_jobs():
    from .component_jobs import eligible, snapshot
    if not store.team or not store.team.extractions:
        raise HTTPException(503, "请在研析工作台中提取组件。")
    papers = eligible()
    states = snapshot(store.team.db_path, {pid: v[0] for pid, v in papers.items()})
    return [{"id": pid, "title": title, **states[pid]} for pid, (_, title) in papers.items()]


@router.post("/component-jobs")
def start_components(body: ExtractionBody):
    from .component_jobs import eligible
    if not store.team or not store.team.extractions:
        raise HTTPException(503, "请在研析工作台中提取组件。")
    papers = eligible()
    selected = {pid: papers[pid][0] for pid in body.paper_ids if pid in papers}
    return {"queued": store.team.extractions.enqueue(selected)}


# 带斜杠的 DOI 由 path 参数接收。详情路由放在带后缀的接口之后。
@router.get("/papers/{paper_id:path}")
def paper_detail(paper_id: str):
    paper = require_paper(paper_id)
    review = store.get_review(paper_id)
    job = pipeline.job_snapshot(paper_id)
    token = store.team.current_document(paper_id) if store.team else None
    current = not store.team or bool(token)
    running = (current or job.get("mode") == "review") and not job["finished"] and job["progress"]["stage"] == "review"
    blocks = store.get_blocks(paper_id, shared_ids=True) if current else []
    saved = store.get_summary(paper_id) if current else None
    info = reviews.status(paper_id, review, running)
    if (not review and info["state"] in ("idle", "unavailable") and reviews.preview(paper, blocks)):
        # 补录归档后，以当前可读原文为准，不再显示上一次在线检索的失败提示。
        info = {"state": "original", "message": "", "has_originals": True}
    stages = store.team.stage_state(paper_id, token, blocks, saved) if store.team else None
    extraction = None
    if stages and stages["full"] and store.team.extractions and not paper["is_trashed"]:
        from .component_jobs import snapshot
        extraction = snapshot(store.team.db_path, {paper_id: token})[paper_id]
    return {
        "paper": paper,
        "blocks": blocks,
        "reading_scope": _reading_scope(paper_id, token) if blocks else None,
        "pdf_scope": _reading_scope(paper_id, paper["document_id"]) if paper.get("document_id") else None,
        "deferred_sections": pipeline.pending_sections(blocks),
        "translation_scope": pipeline.translation_scope(blocks, _pdf_pages(paper_id)),
        "summary": saved,
        "stages": stages,
        "component_extraction": extraction,
        "review": review,
        "review_status": info,
        "components": store.list_components(paper_id),
    }
