"""审稿整理的本地状态和原文索引。共享 reviews 表只保存约定的 Review 字段。"""

import hashlib
import json
import logging
import re
from collections import defaultdict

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


def _chinese(value):
    return isinstance(value, str) and bool(re.search(r"[\u3400-\u9fff]", value))


def _translated(entry):
    points = entry.get("points") if isinstance(entry, dict) else None
    return isinstance(points, list) and bool(points) and all(
        isinstance(p, dict) and _chinese(p.get("text")) and
        (not p.get("response") or _chinese(p["response"])) for p in points)


def _valid_source(entry, source, root, children):
    """校验旧定位表。早期中文摘编只有作者回复定位，没有逐条问题定位。"""
    if not isinstance(source, dict) or source.get("review") != root["id"]:
        return False
    posts = {p["id"]: p for p in review_extract._thread(root, children)}
    try:
        answers = source.get("points", {})
        if not isinstance(answers, dict) or set(answers) != {p["id"] for p in entry["points"] if p.get("response")}:
            return False
        for point in entry["points"]:
            key = point["id"]
            issue_id = root["id"] if not key.startswith("R") else None
            if "issues" in source:
                link = source["issues"][key]
                issue = posts[link["note_id"]]
                if issue["role"] != "reviewer" or not link["quote"] or link["quote"] not in issue["text"]:
                    return False
                issue_id = issue["id"]
            if point.get("response"):
                link = answers[key]
                reply = posts[link["note_id"]]
                if (reply["role"] != "author" or (issue_id and reply["review_id"] != issue_id)
                        or not link["quote"] or link["quote"] not in reply["text"]):
                    return False
    except (KeyError, TypeError):
        return False
    return True


def _archive(review, data):
    """只接纳与已存结果同一论坛、同一批审稿人的完整公开讨论。"""
    raw = data.get("notes")
    if not review or not isinstance(raw, list) or not raw:
        return None
    try:
        forum = raw[0]["forum"]
        if (not review_fetch._ID.fullmatch(forum)
                or review.get("forum_url") != "https://openreview.net/forum?id=" + forum):
            return None
        notes = review_fetch.normalize_notes(forum, raw)
        roots = {r["reviewer"]: n for n, r in review_extract.official_reviews(notes)}
        if (len(notes) != len(raw) or not roots or len(roots) != len(review["reviews"])
                or set(roots) != {r["reviewer"] for r in review["reviews"]}):
            return None
        children = defaultdict(list)
        for note in notes:
            children[note["replyto"]].append(note)
        sources = {}
        for entry in review["reviews"]:
            name = entry["reviewer"]
            source = data.get("sources", {}).get(name)
            if _valid_source(entry, source, roots[name], children):
                sources[name] = source
        return {"notes": notes, "sources": sources}
    except (KeyError, TypeError, AttributeError):
        return None


def status(paper_id, review, running=False):
    data = _cache(paper_id, review)
    archive = _archive(review, data)
    entries = (review or {}).get("reviews")
    state = data.get("state", "ready" if entries else "idle")
    message = data.get("message", "")
    if state == "ready" and not entries:
        state, message = "idle", ""
    elif state == "ready" and (not all(map(_translated, entries))
                               or (review.get("meta") and not _chinese(review["meta"]))
                               or (data.get("notes") and (not archive or len(archive["sources"]) != len(entries)))):
        state, message = "partial", "部分审稿内容尚未整理为中文或未能核实出处，可重试整理。"
    return {
        "state": "running" if running else state,
        "message": "正在整理审稿意见…" if running else message,
        "has_originals": bool(archive),
    }


def originals(paper_id):
    review = store.get_review(paper_id)
    return _archive(review, _cache(paper_id, review))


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


def _preserve(previous, archive, review, sources):
    """仅在原帖完全相同的前提下，按审稿人连同原文定位表一起保留，不能按 W1 等编号拼接。"""
    prior = {r["reviewer"]: r for r in previous["reviews"]}
    for index, entry in enumerate(review["reviews"]):
        name = entry["reviewer"]
        old = prior.get(name)
        source = archive["sources"].get(name)
        if not old or not source or source["review"] != sources[name]["review"] or not _translated(old):
            continue
        if (not _translated(entry) or len(entry["points"]) < len(old["points"])
                or len(sources[name]["points"]) < len(source.get("points", {}))):
            review["reviews"][index] = old
            sources[name] = source
    if _chinese(previous.get("meta")) and not _chinese(review.get("meta")):
        review["meta"] = previous["meta"]


def run(paper_id, emit, *, retry=False):
    """本步骤失败不回滚正文；没有公开审稿时不向共享表插入空白记录。"""
    previous = store.get_review(paper_id)
    has_reviews = bool(previous and previous.get("reviews"))
    if has_reviews and not retry:
        if status(paper_id, previous)["state"] == "ready":
            return "已有审稿记录，已复用"
        return "审稿意见尚未整理完成，可在审稿意见中单独重试"
    directory = paper_dir(paper_id)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "review-cache.json"

    def failed(state, message):
        if has_reviews:
            return message + "，保留原有审稿记录"
        write_json(path, {"paper_id": paper_id, "fingerprint": _fingerprint(previous),
                          "state": state, "message": message})
        return message

    try:
        paper = store.get_paper(paper_id)
        archive = _archive(previous, _cache(paper_id, previous))
        if archive:
            cached_forum = archive["notes"][0]["forum"]
            if review_fetch._forum(paper) not in (None, cached_forum):
                archive = None
        blocks = store.get_blocks(paper_id)
        if archive:
            # 旧版工作台可能只有 review-cache.json。仍先查询本地新版归档，避免错过新增原帖。
            try:
                forum, notes = review_fetch.fetch(paper, blocks, local_only=True)
            except review_fetch.ReviewUnavailable:
                forum, notes = cached_forum, archive["notes"]
        else:
            forum, notes = review_fetch.fetch(paper, blocks)
        if not any(review_extract.official_reviews(notes)):
            return failed("unavailable", "未找到公开的正式审稿意见")
        review_fetch.save_public(paper, forum, notes)
        emit("review", 1, 2, "已找到公开评审，正在整理意见与作者回复")
        review, sources, partial = review_extract.extract(paper, forum, notes)
        if not review["reviews"]:
            return failed("unavailable", "未找到可整理的审稿意见")
        if partial and previous and status(paper_id, previous)["state"] == "ready":
            return "本次中文整理不完整，保留原有审稿记录"
        if archive and forum == cached_forum and notes == archive["notes"]:
            _preserve(previous, archive, review, sources)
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
