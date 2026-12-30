"""逐页发布论文的原文、翻译和解读，供阅读工作台与命令行共用。"""

import argparse
import asyncio
import json
import logging
import re
import shutil
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from threading import RLock, Thread, current_thread
from time import monotonic
from uuid import uuid4
from zoneinfo import ZoneInfo

import pymupdf

from . import components, glossary, reviews, segment, store, summary, translate

LABELS = {"segment": "切块", "glossary": "术语表", "translate": "翻译", "translate_section": "补译",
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
                "mode": job.get("mode", "full"),
                **({"section_start": job["section_start"]} if "section_start" in job else {}),
                "errors": list(job["errors"]), "progress": job["progress"].copy()}


def _visible_job(paper_id, job):
    # Reviews belong to the paper. Reading and translation belong to an exact PDF.
    if not store.team or job.get("mode") == "review":
        return True
    if not store.team.current_edition(paper_id):
        return False
    with _JOB_LOCK:
        return JOBS.get(paper_id) is job


def job_snapshot(paper_id, *, current_only=False):
    # Worker coordination must still see an older edition until its task finishes.
    with _JOB_LOCK:
        job = JOBS.get(paper_id)
    if current_only and job is not None and not _visible_job(paper_id, job):
        return _snapshot(None)
    return _snapshot(job)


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
        # A replacement can arrive after the reader has subscribed to the stream.
        if batch and store.team and not await asyncio.to_thread(_visible_job, paper_id, job):
            yield _event("done", 0, 0, "没有运行中的任务")
            return
        if not batch and monotonic() - last_sent >= 15:
            yield None
            last_sent = monotonic()
        for event in batch:
            last_sent = monotonic()
            yield event
            if event["stage"] == "done":
                return
        await asyncio.sleep(0.25)


def _launch(paper_id, path, prepare=None, *, section_start=None, mode="full"):
    """整篇处理、按需补译和整理审稿共用同一篇论文的任务锁。"""
    with _JOB_LOCK:
        previous = JOBS.get(paper_id)
        running = previous is not None and not previous["finished"]
        if prepare:
            prepare(running)
        if running:
            return False
        review_only = prepare is None and section_start is None
        worker = Thread(target=process_paper, args=(paper_id, path),
                        kwargs={"review_only": review_only, "section_start": section_start, "mode": mode}, daemon=True)
        job = _new_job(paper_id)
        job["mode"] = "section" if section_start else "review" if review_only else mode
        if section_start:
            job["section_start"] = section_start
            job["progress"] = _event("translate_section", 0, 0, "正在准备补译")
            job["events"] = [job["progress"]]
        elif review_only:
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


def start_upload(paper_id, path, prepare, *, mode="full"):
    return _launch(paper_id, path, prepare, mode=mode)


def start_review(paper_id):
    return _launch(paper_id, None)


def _sections(blocks):
    positions = {b["id"]: i for i, b in enumerate(blocks)}
    for section in segment.deferred_sections(blocks):
        start, end = positions[section["start_id"]], positions[section["end_id"]]
        yield section, blocks[start:end + 1]


def _missing(block):
    return bool(block["en"].strip()) and not block["zh"].strip()


def pending_sections(blocks):
    return [section for section, rows in _sections(blocks) if any(map(_missing, rows))]


def translation_scope(blocks, total_pages):
    """Report default translation coverage separately from the PDF and pending tail."""
    sections = list(_sections(blocks))
    # Deferred sections form a contiguous suffix and can start mid-page.
    body_end = len(blocks) - sum(len(rows) for _, rows in sections)
    body = blocks[:body_end]
    runs = [body] + [rows for section, rows in sections if section["kind"] != "references"]
    return {
        "total_pages": total_pages,
        "body_pages": sorted({b["page"] for b in body if b["en"].strip()}),
        "body_pending_pages": sorted({b["page"] for b in body if _missing(b)}),
        "section_count": len(sections),
        "continuations": [{"from_id": left["id"], "to_id": right["id"]}
                          for run in runs for left, right in translate.continuations(run)],
    }


def body_blocks(blocks):
    deferred = {b["id"] for _, rows in _sections(blocks) for b in rows}
    return [b for b in blocks if b["id"] not in deferred]


def reusable_pages(directory, by_page, selected):
    """Reuse committed source blocks, including legacy pages without a segmentation report."""
    ready = set()
    for n in selected:
        rows = by_page.get(n, [])
        report = directory / "seg" / f"p{n}.json"
        try:
            saved = json.loads(report.read_text(encoding="utf-8")) if report.is_file() else {}
        except (OSError, ValueError):
            saved = {}
        if not isinstance(saved, dict):
            saved = {}
        if rows:
            # Never make existing translations or annotations point at a different paragraph.
            if saved.get("fallback") and saved.get("errors") and not any(b["zh"] or b["notes"] for b in rows):
                continue
            ready.add(n)
        elif ("groups" in saved and not saved.get("errors") and
              all(g.get("kind") == "header_footer" for g in saved["groups"])):
            ready.add(n)
    return ready


def start_section(paper_id, start_id):
    with _JOB_LOCK:
        if not job_snapshot(paper_id)["finished"]:
            return False
        paper = store.get_paper(paper_id)
        if not paper or paper.get("is_trashed") or (store.team and not store.team.current_edition(paper_id)):
            raise ValueError("请先打开当前版本的论文")
        if not any(s["start_id"] == start_id for s in pending_sections(store.get_blocks(paper_id))):
            raise ValueError("该部分已翻译或章节已变化，请刷新论文")
        return _launch(paper_id, None, section_start=start_id)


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


def _all_blocks(pages):
    return [block for n in sorted(pages) for block in pages[n]]


def _preserve_file(path, *, detach=False):
    copy = path.with_name(f"{path.stem}.unverified-{uuid4().hex}{path.suffix}")
    if detach:
        # A translation file stores only IDs. Without the source index it must
        # not become eligible again just because the next job writes a new index.
        path.rename(copy)
    else:
        shutil.copyfile(path, copy)


def _disk_index(path, paper_id, selected):
    if not path.is_file():
        return {}
    disk = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(disk, list) or any(
            not isinstance(b, dict) or b.get("paper_id") != paper_id or b.get("page") not in selected
            or not re.fullmatch(rf'p{b["page"]}-b[1-9]\d*', b["id"])
            or b["kind"] not in segment.KINDS[:-1] or len(b["bbox"]) != 4
            or not all(isinstance(b[k], str) for k in ("en", "zh", "img"))
            or not isinstance(b["notes"], list) for b in disk):
        raise ValueError("无法核验原文块")
    index = {b["id"]: b for b in disk}
    if len(index) != len(disk):
        raise ValueError("原文块重复")
    return index


def _index_difference(existing, index):
    # Restore a missing block inside a page only if every remaining source
    # anchor on that page agrees. A regrouped paragraph can reuse an old ID.
    known, conflicts = set(), set()
    for row in existing:
        known.add(row["id"])
        old = index.get(row["id"])
        if not old or any(old[k] != row[k] for k in ("page", "kind", "en", "bbox")):
            conflicts.add(row["page"])
    additions = [b for key, b in index.items() if key not in known and b["page"] not in conflicts]
    return additions, conflicts


def recoverable_blocks(paper_id, directory, existing, selected):
    """Read-only completion check for a partially populated legacy database."""
    try:
        index = _disk_index(directory / "blocks.json", paper_id, selected)
    except (KeyError, TypeError, ValueError, OSError):
        return False
    return bool(_index_difference(existing, index)[0])


def _restore_blocks(paper_id, directory, existing, selected):
    """Reconcile files written by older readers after the PDF version is verified."""
    path = directory / "blocks.json"
    try:
        index = _disk_index(path, paper_id, selected)
    except (KeyError, TypeError, ValueError):
        _preserve_file(path)
        index = {}
    additions, mismatched = _index_difference(existing, index)
    confirmed = {b["page"] for b in index.values()} - mismatched
    authoritative = {b["id"]: b for b in existing}
    for n in selected - confirmed:
        cache = directory / "tr" / f"p{n}.json"
        if cache.is_file():
            # A missing JSON mirror does not invalidate a complete translation
            # that already agrees with the committed database, including notes.
            try:
                cached = translate.read_page_cache(cache)
                if cached and all(k in authoritative and authoritative[k]["page"] == n
                                  and translate._translation_item(authoritative[k]) == v
                                  for k, v in cached.items()):
                    continue
            except (KeyError, TypeError, ValueError):
                pass
            _preserve_file(cache, detach=True)
    if not index:
        return existing
    rows = sorted(existing + additions,
                  key=lambda b: (b["page"], int(b["id"].split("-b")[1])))
    merged, translations = [], {}
    preserve_index = bool(mismatched)
    preserve_pages = set()
    for row in rows:
        n = row["page"]
        if n not in confirmed:
            merged.append(row)
            continue
        old = index[row["id"]]
        if n not in translations:
            cache = directory / "tr" / f"p{n}.json"
            try:
                translations[n] = translate.read_page_cache(cache)
                if any(key not in index or index[key]["page"] != n for key in translations[n]):
                    preserve_pages.add(n)
            except (KeyError, TypeError, ValueError):
                _preserve_file(cache, detach=True)
                translations[n] = {}
        cached = translations[n].get(row["id"], {})
        # A manual correction in the index takes priority over either mirror.
        value = {**row}
        for field, expected in (("zh", str), ("notes", list)):
            if not value[field]:
                candidate = old[field] or cached.get(field)
                if candidate and isinstance(candidate, expected):
                    value[field] = candidate
            if old[field] and value[field] != old[field]:
                preserve_index = True
            if cached.get(field) and value[field] != cached[field]:
                preserve_pages.add(n)
        merged.append(value)
    if preserve_index:
        _preserve_file(path)
    for n in preserve_pages:
        _preserve_file(directory / "tr" / f"p{n}.json")
    if merged != existing:
        store.replace_blocks(paper_id, merged)
    return merged


def _restore_summary(paper_id, directory, blocks, generating):
    path = directory / "summary.json"
    if not path.is_file() or (store.get_summary(paper_id) or {}).get("items"):
        return
    known = {b["id"] for b in blocks}
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if (saved["paper_id"] == paper_id and saved["items"] and all(
                item["field"] in summary.FIELDS and isinstance(item["text"], str)
                and isinstance(item["sources"], list) and set(item["sources"]) <= known
                for item in saved["items"])):
            store.set_summary(paper_id, saved)
            return
    except (ValueError, KeyError, TypeError):
        pass
    if generating:
        _preserve_file(path)


def _page_stage(stage, numbers, work, paper_id, directory, by_page, emit):
    """首页单独完成并提交，其余页按完成顺序由当前线程写回。"""
    path = directory / "blocks.json"
    completed = set()
    total = len(numbers)
    emit(stage, 0, total, LABELS[stage] + "开始")

    def publish(page, future, count):
        try:
            rows = future.result()
            merged = dict(by_page)
            merged[page] = rows
            blocks = _all_blocks(merged)
            glossary.write_json(path, blocks)
            try:
                store.replace_blocks(paper_id, blocks)
            except Exception:
                glossary.write_json(path, _all_blocks(by_page))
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


def _translate_pages(paper, directory, by_page, target, terms, emit, *, stage="translate"):
    # 同一页可以横跨正文、参考文献和附录。只请求当前范围内缺少的块，保存时合并整页。
    pending = {n: [b for b in rows if b["id"] in target and
                   (_missing(b) or (not b["en"].strip() and not b["zh"] and not b["notes"]))]
               for n, rows in by_page.items()}
    numbers = sorted(n for n, rows in pending.items() if rows)
    selected = {n: [b for b in rows if b["id"] in target] for n, rows in by_page.items()}
    adjacent = translate.continuation_context(_all_blocks(selected))
    # A pre-existing glossary may have been built from the entire paper.
    request_text = "\n".join(b["en"] for n in numbers for b in pending[n]).casefold()
    configured = {term["en"] for term in glossary.profile_terms()}
    relevant = [t for t in terms if t["en"] in configured or
                (t["en"].strip() and t["en"].casefold() in request_text)]
    page_terms = translate._page_glossaries(selected, relevant, numbers)

    def translate_one(n):
        previous = by_page.get(n - 1)
        context = previous[-1]["en"] if previous and previous[-1]["id"] in target else ""
        if stage == "translate_section" and previous and previous[-1] not in pending[n - 1]:
            context = ""
        result = translate.translate_page(n, pending[n], page_terms[n], context, paper["title"], adjacent)
        requested = {b["id"] for b in pending[n]}
        updates = {item["id"]: item for item in result["blocks"] if item["id"] in requested}
        page = []
        for block in by_page[n]:
            item = updates.get(block["id"])
            if item:
                # A missing translation need not mean the user's annotations are empty.
                block = {**block, "zh": item["zh"], "notes": block["notes"] or item["notes"]}
            page.append(block)
        cache = directory / "tr" / f"p{n}.json"
        cache.parent.mkdir(exist_ok=True)
        glossary.write_json(cache, {"blocks": [translate._translation_item(b) for b in page
                                               if b["id"] in updates or b["zh"] or b["notes"]]})
        return page

    translated = _page_stage(stage, numbers, translate_one, paper["id"], directory, by_page, emit)
    for n in sorted(translated):
        missing = [b["id"] for b in by_page[n] if b["id"] in target and _missing(b)]
        if missing:
            emit("error", len(numbers), len(numbers), "以下块缺少译文：" + "、".join(missing))


def _process_section(paper_id, start_id, emit):
    paper = store.get_paper(paper_id)
    blocks = store.get_blocks(paper_id)
    directory = summary.paper_dir(paper_id)
    if store.team:
        source = directory / "paper.pdf"
        pages = set(selected_pages(source, None)) if source.is_file() else {b["page"] for b in blocks}
        blocks = _restore_blocks(paper_id, directory, blocks, pages)
    target = {b["id"] for section, rows in _sections(blocks)
              if section["start_id"] == start_id for b in rows}
    if not target or not paper or paper.get("is_trashed"):
        raise ValueError("论文或章节已变化，请刷新后重试")
    by_page = defaultdict(list)
    for block in blocks:
        by_page[block["page"]].append(block)
    cache = directory / "glossary.json"
    terms = (json.loads(cache.read_text(encoding="utf-8")) if cache.is_file() else
             glossary.profile_terms())
    _translate_pages(paper, directory, by_page, target, terms, emit, stage="translate_section")


def _process(paper_id, pdf_path, pages, do_summary, do_components, force, emit, *, mode="full"):
    directory = pdf_path.parent
    path = directory / "blocks.json"
    reuse = store.team is not None and pages is None and not force
    if not reuse:
        (directory / store.qa_cache_filename()).unlink(missing_ok=True)
    paper = store.get_paper(paper_id)
    if paper is None:
        raise ValueError("请先导入论文元数据")
    selected = selected_pages(pdf_path, pages)
    by_page = defaultdict(list)
    existing = store.get_blocks(paper_id)
    if reuse:
        existing = _restore_blocks(paper_id, directory, existing, set(selected))
    elif path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            emit("error", 0, 1, f"读取块文件失败，使用库内数据：{exc}")
    for block in existing:
        by_page[block["page"]].append(block)

    def sources(blocks):
        return [(b["id"], b["kind"], b["en"], b["bbox"]) for b in blocks]

    def cut(n):
        rows = segment.segment_page(pdf_path, paper_id, n, force=force)
        # 同一个块 ID 在重新分组后可能对应不同原文，旧译文不能按 ID 套用。
        cache = directory / "tr" / f"p{n}.json"
        previous = by_page.get(n, [])
        if force or sources(rows) != sources(previous):
            if reuse and cache.is_file():
                _preserve_file(cache, detach=True)
            else:
                cache.unlink(missing_ok=True)
            return rows
        cached = translate.read_page_cache(cache)
        for row, old in zip(rows, previous):
            row.update(translate._translation_item(cached.get(row["id"], old)))
        return rows

    cached = reusable_pages(directory, by_page, selected) if reuse else set()
    needed = [n for n in selected if n not in cached]
    newly_cut = _page_stage("segment", needed, cut, paper_id, directory, by_page, emit) if needed else set()
    segmented = newly_cut | cached
    failed = len(segmented) < len(selected)
    for n in sorted(newly_cut):
        report = directory / "seg" / f"p{n}.json"
        if report.is_file():
            try:
                saved = json.loads(report.read_text(encoding="utf-8"))
                if saved.get("fallback") and saved.get("errors"):
                    failed = True
                    emit("error", len(selected), len(selected), f"切块第 {n} 页已回退到原始块：{saved['errors'][-1]}")
            except (OSError, ValueError) as exc:
                failed = True
                emit("error", 0, len(selected), f"无法读取第 {n} 页切块报告：{exc}")
    blocks = _all_blocks(by_page)
    if reuse and failed:
        # Do not cache a partial summary or infer tail boundaries across missing pages.
        return
    if reuse and not blocks:
        raise ValueError("未提取到可读原文，请检查 PDF 的文字层")
    if reuse:
        _restore_summary(paper_id, directory, blocks, do_summary)
    # 默认精读保留全文原文。显式指定页码或 all 时，按用户选择翻译。
    body = body_blocks(blocks) if pages is None else blocks
    target = {b["id"] for b in body if b["page"] in segmented}
    if mode != "summary" and (not reuse or any(_missing(b) for b in body)):
        emit("glossary", 0, 1, "正在生成术语表")
        try:
            terms = glossary.build_glossary(directory, body, force=force)
            emit("glossary", 1, 1, f"已准备 {len(terms)} 个术语")
        except Exception as exc:
            emit("error", 1, 1, f"术语表失败：{exc}")
            terms = glossary.profile_terms()
        _translate_pages(paper, directory, by_page, target, terms, emit)
    included = {b["id"] for b in body}
    blocks = [b for b in _all_blocks(by_page) if b["id"] in included]
    if reuse and (store.get_summary(paper_id) or {}).get("items"):
        do_summary = False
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
                  do_review=True, review_only=False, force=False, on_progress=None, section_start=None, mode="full"):
    with _JOB_LOCK:
        job = JOBS.get(paper_id)
        if job is None or job["finished"]:
            job = _new_job(paper_id)
            job["mode"] = "section" if section_start else "review" if review_only else mode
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

    review_message = None
    try:
        if section_start:
            _process_section(paper_id, section_start, emit)
        elif mode in ("summary", "translate"):
            _process(paper_id, Path(pdf_path), pages, mode == "summary", False, force, emit, mode=mode)
        elif not review_only:
            _process(paper_id, Path(pdf_path), pages, do_summary, do_components and store.team is None, force, emit)
        if not section_start and (review_only or (do_review and mode == "full")):
            emit("review", 0, 2, "正在匹配公开审稿记录")
            review_message = reviews.run(paper_id, emit, retry=review_only)
            emit("review", 2, 2, review_message)
        if (store.team and mode == "full" and not section_start and not review_only
                and pages in (None, "all") and not job["errors"]):
            store.team.mark_complete(pdf_path)
            if do_components and store.team.extractions:
                try:
                    token = (Path(pdf_path).parent / "document-id").read_text()
                    store.team.extractions.enqueue({paper_id: token})
                except Exception:
                    logging.exception("无法排队提取组件，可从组件库补提取")
    except Exception as exc:
        action = "补译" if section_start else "处理论文"
        emit("error", 0, 1, f"{action}失败：{exc}")
    finally:
        # 仅整理审稿时，即使保留旧结果，也要把本次任务的实际结果显示给读者。
        result = review_message if review_only else None
        emit("done", 1, 1, result or f"处理结束，{len(job['errors'])} 项错误")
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
