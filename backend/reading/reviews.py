"""审稿整理的本地状态和原文索引。共享 reviews 表只保存约定的 Review 字段。"""

import hashlib
import json
import logging

from . import review_extract, review_fetch, store
from .glossary import write_json
from .summary import paper_dir


def _fingerprint(review):
    data = json.dumps(review, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def _cache(paper_id, review):
    try:
        data = json.loads((paper_dir(paper_id) / "review-cache.json").read_text(encoding="utf-8"))
        if (isinstance(data, dict) and data.get("paper_id") == paper_id
                and data.get("fingerprint") == _fingerprint(review)):
            return data
    except (OSError, ValueError):
        pass
    return {}


def status(paper_id, review, running=False):
    data = _cache(paper_id, review)
    return {
        "state": "running" if running else data.get("state", "ready" if review else "idle"),
        "message": "正在整理审稿意见…" if running else data.get("message", ""),
        "has_originals": bool(data.get("notes")),
    }


def originals(paper_id):
    data = _cache(paper_id, store.get_review(paper_id))
    if data.get("notes"):
        return {"notes": data["notes"], "sources": data["sources"]}
    return None


def preview(paper, blocks):
    """只读本地公开原帖，不触发在线检索、模型调用或写入。"""
    try:
        _, notes = review_fetch.fetch(paper, blocks, local_only=True)
        entries = [{"id": note["id"], **reviewer}
                   for note, reviewer in review_extract.official_reviews(notes)]
        return {"notes": notes, "entries": entries} if entries else None
    except review_fetch.ReviewUnavailable:
        return None


def availability():
    """以论文为单位列出可读的正式评审。单独的决定、讨论帖和空记录不计数。"""
    papers, saved = store.review_candidates()
    result = {}
    for paper in papers:
        key = paper["id"]
        review = saved.get(key)
        if review and review.get("reviews"):
            state = status(key, review)["state"]
            result[key] = {"state": state, "count": len(review["reviews"])}
            continue
        blocks = [{"page": 1, "kind": "title", "en": paper["first_title"]}]
        archive = preview(paper, blocks)
        if archive:
            result[key] = {"state": "original", "count": len(archive["entries"])}
    return result


def run(paper_id, emit, *, retry=False):
    """本步骤失败不回滚正文；没有公开审稿时不向共享表插入空白记录。"""
    previous = store.get_review(paper_id)
    if previous and not retry:
        return "已有审稿记录，已复用"
    directory = paper_dir(paper_id)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "review-cache.json"

    def failed(state, message):
        if previous:
            return message + "，保留原有审稿记录"
        write_json(path, {"paper_id": paper_id, "fingerprint": _fingerprint(None),
                          "state": state, "message": message})
        return message

    try:
        paper = store.get_paper(paper_id)
        forum, notes = review_fetch.fetch(paper, store.get_blocks(paper_id))
        if not any(review_extract.official_reviews(notes)):
            return failed("unavailable", "未找到公开的正式审稿意见")
        review_fetch.save_public(paper, forum, notes)
        emit("review", 1, 2, "已找到公开评审，正在整理意见与作者回复")
        review, sources, partial = review_extract.extract(paper, forum, notes)
        if not review["reviews"]:
            return failed("unavailable", "未找到可整理的审稿意见")
        if partial and previous and status(paper_id, previous)["state"] == "ready":
            return "本次中文整理不完整，保留原有审稿记录"
        count = len(review["reviews"])
        message = (f"已收录 {count} 位审稿人的意见，部分内容未能核实或生成中文，请参阅原帖。" if partial
                   else f"已整理 {count} 位审稿人的意见")
        data = {"paper_id": paper_id, "fingerprint": _fingerprint(review), "notes": notes,
                "sources": sources, "state": "partial" if partial else "ready", "message": message}
        # 发生文件或数据库写入错误时，旧记录仍能和原来的出处配套使用。
        with store._connection() as db:
            store.save_review(db, paper_id, review)
            db.execute("UPDATE papers SET openreview_forum=? WHERE id=?", (forum, paper_id))
            write_json(path, data)
        return message
    except review_fetch.ReviewUnavailable as exc:
        return failed("unavailable", str(exc))
    except Exception:
        logging.exception("整理审稿失败 %s", paper_id)
        return failed("error", "审稿整理暂时失败，可稍后重试")
