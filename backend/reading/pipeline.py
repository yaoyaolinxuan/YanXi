"""逐页发布论文的原文、翻译和解读，供阅读工作台与命令行共用。"""

import argparse
import asyncio
import json
import logging
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from threading import RLock, Thread, current_thread
from time import monotonic
from zoneinfo import ZoneInfo

import pymupdf

from . import components, glossary, reviews, segment, store, summary, translate

LABELS = {"segment": "切块", "glossary": "术语表", "translate": "翻译",
          "summary": "摘要", "components": "组件", "review": "审稿意见"}
JOBS = {}
_JOB_LOCK = RLock()


def _event(stage, done, total, message):
    return {"stage": stage, "done": done, "total": total, "message": message}


def _new_job(paper_id):
    first = _event("segment", 0, 0, "等待切块")
    job = {"started_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
           "finished": False, "errors": [], "progress": first, "events": [first]}
    JOBS[paper_id] = job
    return job


def _snapshot(job):
    with _JOB_LOCK:
        if job is None:
            return {"started_at": None, "finished": True, "errors": [],
                    "progress": _event("done", 0, 0, "没有运行中的任务")}
        return {"started_at": job["started_at"], "finished": job["finished"],
                "errors": list(job["errors"]), "progress": job["progress"].copy()}


def job_snapshot(paper_id):
    with _JOB_LOCK:
        return _snapshot(JOBS.get(paper_id))


async def job_events(paper_id):
    with _JOB_LOCK:
        job = JOBS.get(paper_id)
    if job is None:
        yield _event("done", 0, 0, "没有运行中的任务")
        return
    cursor = 0
    last_sent = monotonic()
    while True:
        with _JOB_LOCK:
            batch = job["events"][cursor:]
            cursor += len(batch)
        if not batch and monotonic() - last_sent >= 15:
            yield None
            last_sent = monotonic()
        for event in batch:
            last_sent = monotonic()
            yield event
            if event["stage"] == "done":
                return
        await asyncio.sleep(0.25)


def _launch(paper_id, path, prepare=None):
    """整篇处理和单独整理审稿共用同一篇论文的任务锁。"""
    with _JOB_LOCK:
        previous = JOBS.get(paper_id)
        running = previous is not None and not previous["finished"]
        if prepare:
            prepare(running)
        if running:
            return False
        worker = Thread(target=process_paper, args=(paper_id, path),
                        kwargs={"review_only": prepare is None}, daemon=True)
        job = _new_job(paper_id)
        if prepare is None:
            job["progress"] = _event("review", 0, 2, "等待整理审稿意见")
            job["events"] = [job["progress"]]
        job["worker"] = worker
        job["thread"] = worker
        try:
            worker.start()
        except Exception:
            del JOBS[paper_id]
            raise
        return True


def start_upload(paper_id, path, prepare):
    return _launch(paper_id, path, prepare)


def start_review(paper_id):
    return _launch(paper_id, None)


def selected_pages(pdf_path, pages):
    with segment._PDF_LOCK, pymupdf.open(pdf_path) as doc:
        last = len(doc)
        first = 1
        if pages == "body":
            for page in doc:
                if any(re.fullmatch(r"(?:\d+[.\s]+)?references\s*[:.]?", b["text"], re.I)
                       for b in segment.raw_blocks(page)):
                    last = page.number + 1
                    break
        elif pages not in (None, "all"):
            match = re.fullmatch(r"(\d+)(?:-(\d+))?", pages)
            if not match:
                raise ValueError("页码须为 all、body 或范围，例如 1-3")
            first, last = int(match[1]), int(match[2] or match[1])
        if not 1 <= first <= last <= len(doc):
            raise ValueError(f"页码必须在 1–{len(doc)} 之间，按升序填写")
        return list(range(first, last + 1))


def _process(paper_id, pdf_path, pages, do_summary, do_components, force, emit):
    directory = pdf_path.parent
    path = directory / "blocks.json"
    (directory / store.qa_cache_filename()).unlink(missing_ok=True)  # 重新处理后旧答案可能不再成立
    paper = store.get_paper(paper_id)
    if paper is None:
        raise ValueError("请先导入论文元数据")
    selected = selected_pages(pdf_path, pages)
    by_page = defaultdict(list)
    existing = store.get_blocks(paper_id)
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            emit("error", 0, 1, f"读取块文件失败，使用库内数据：{exc}")
    for block in existing:
        by_page[block["page"]].append(block)

    def all_blocks(pages):
        return [block for n in sorted(pages) for block in pages[n]]

    def page_stage(stage, numbers, work):
        """首页单独完成并提交，其余页按完成顺序由当前线程写回。"""
        completed = set()
        total = len(numbers)
        emit(stage, 0, total, LABELS[stage] + "开始")

        def publish(page, future, count):
            try:
                rows = future.result()
                merged = dict(by_page)
                merged[page] = rows
                blocks = all_blocks(merged)
                glossary.write_json(path, blocks)
                try:
                    store.replace_blocks(paper_id, blocks)
                except Exception:
                    glossary.write_json(path, all_blocks(by_page))
                    raise
                by_page[page] = rows
                completed.add(page)
            except Exception as exc:
                emit("error", count, total, f"{LABELS[stage]}第 {page} 页失败：{exc}")
            emit(stage, count, total, f"第 {page} 页" + ("已入库" if page in completed else "失败"))

        if numbers:
            with ThreadPoolExecutor(max_workers=4) as pool:
                publish(numbers[0], pool.submit(work, numbers[0]), 1)
                futures = {pool.submit(work, n): n for n in numbers[1:]}
                for count, future in enumerate(as_completed(futures), 2):
                    publish(futures[future], future, count)
        return completed

    def sources(blocks):
        return [(b["id"], b["kind"], b["en"], b["bbox"]) for b in blocks]

    def cut(n):
        rows = segment.segment_page(pdf_path, paper_id, n, force=force)
        # 同一个块 ID 在重新分组后可能对应不同原文，旧译文不能按 ID 套用。

        if force or sources(rows) != sources(by_page.get(n, [])):
            (directory / "tr" / f"p{n}.json").unlink(missing_ok=True)
        return rows

    segmented = page_stage("segment", selected, cut)
    for n in sorted(segmented):
        report = directory / "seg" / f"p{n}.json"
        if report.is_file():
            try:
                saved = json.loads(report.read_text(encoding="utf-8"))
                if saved.get("fallback") and saved.get("errors"):
                    emit("error", len(selected), len(selected), f"切块第 {n} 页已回退到原始块：{saved['errors'][-1]}")
            except (OSError, ValueError) as exc:
                emit("error", 0, len(selected), f"无法读取第 {n} 页切块报告：{exc}")
    blocks = all_blocks(by_page)
    numbers = sorted(segmented)
    emit("glossary", 0, 1, "正在生成术语表")
    try:
        terms = glossary.build_glossary(directory, blocks, force=force)
        page_terms = translate._page_glossaries(by_page, terms, numbers)
        emit("glossary", 1, 1, f"已准备 {len(terms)} 个术语")
    except Exception as exc:
        emit("error", 1, 1, f"术语表失败：{exc}")
        terms = glossary.profile_terms()
        page_terms = dict.fromkeys(numbers, terms)

    def translate_one(n):
        cache = directory / "tr" / f"p{n}.json"
        page = by_page[n]
        if cache.is_file() and not force:
            result = json.loads(cache.read_text(encoding="utf-8"))
        else:
            previous = by_page.get(n - 1)
            context = previous[-1]["en"] if previous else ""
            result = translate.translate_page(n, page, page_terms[n], context, paper["title"])
            cache.parent.mkdir(exist_ok=True)
            glossary.write_json(cache, result)
        updates = {item["id"]: item for item in result["blocks"]}
        return [{**b, "zh": updates[b["id"]]["zh"], "notes": updates[b["id"]]["notes"]}
                for b in page]

    translated = page_stage("translate", numbers, translate_one)
    for n in sorted(translated):
        missing = [b["id"] for b in by_page[n] if b["en"].strip() and not b["zh"].strip()]
        if missing:
            emit("error", len(numbers), len(numbers), "以下块缺少译文：" + "、".join(missing))
    blocks = all_blocks(by_page)
    for stage, enabled, generate in (("summary", do_summary, summary.summarize),
                                     ("components", do_components, components.extract)):
        if enabled:
            emit(stage, 0, 1, "正在生成" + LABELS[stage])
            try:
                generate(paper, blocks)
                emit(stage, 1, 1, LABELS[stage] + "已生成")
            except Exception as exc:
                emit("error", 1, 1, f"{LABELS[stage]}失败：{exc}")


def process_paper(paper_id, pdf_path, pages=None, *, do_summary=True, do_components=True,
                  do_review=True, review_only=False, force=False, on_progress=None):
    with _JOB_LOCK:
        job = JOBS.get(paper_id)
        if job is None or job["finished"]:
            job = _new_job(paper_id)
        elif job.get("worker") is not current_thread():
            return job_snapshot(paper_id)
        job.pop("worker", None)

    def emit(stage, done, total, message):
        event = _event(stage, done, total, message)
        with _JOB_LOCK:
            job["progress"] = event
            job["events"].append(event)
            if stage == "error":
                job["errors"].append(message)
            job["finished"] = stage == "done"
        if on_progress:
            try:
                on_progress(event.copy())
            except Exception:
                logging.exception("进度回调失败")

    try:
        if not review_only:
            _process(paper_id, Path(pdf_path), pages, do_summary, do_components and store.team is None, force, emit)
        if do_review or review_only:
            emit("review", 0, 2, "正在匹配公开审稿记录")
            message = reviews.run(paper_id, emit, retry=review_only)
            emit("review", 2, 2, message)
        if store.team and not review_only and pages in (None, "all") and not job["errors"]:
            store.team.mark_complete(pdf_path)
    except Exception as exc:
        emit("error", 0, 1, f"处理论文失败：{exc}")
    finally:
        emit("done", 1, 1, f"处理结束，{len(job['errors'])} 项错误")
    return _snapshot(job)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paper_id", nargs="+", help="一个或多个已导入的论文 ID")
    parser.add_argument("--pages", default="all")
    parser.add_argument("--no-summary", action="store_true")
    parser.add_argument("--no-components", action="store_true")
    review_mode = parser.add_mutually_exclusive_group()
    review_mode.add_argument("--no-review", action="store_true", help="跳过审稿整理")
    review_mode.add_argument("--review-only", action="store_true", help="仅重试审稿，不重新生成论文内容")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    store.init_db()
    if store.SEED.is_file() and not store.list_papers():
        store.import_seed()
    papers = [(paper_id, args.pages) for paper_id in args.paper_id]

    def report(event):
        print(f"{event['stage']} {event['done']}/{event['total']} · {event['message']}", flush=True)

    failed = False
    for paper_id, pages in papers:
        if store.get_paper(paper_id) is None:
            parser.error("找不到该论文，请先上传或导入论文元数据")
        start = monotonic()
        print(f"{paper_id}（{pages}）", flush=True)
        result = process_paper(paper_id, summary.paper_dir(paper_id) / "paper.pdf", pages,
                               do_summary=not args.no_summary, do_components=not args.no_components,
                               do_review=not args.no_review, review_only=args.review_only,
                               force=args.force, on_progress=report)
        failed |= bool(result["errors"])
        print(f"{paper_id} 耗时 {monotonic() - start:.1f} 秒", flush=True)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
