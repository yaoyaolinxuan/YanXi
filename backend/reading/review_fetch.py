"""先在本地归档按论坛号或完整标题匹配，再按需查询 OpenReview 的公开接口。"""

import json
import os
import re
import sqlite3
import zlib

import httpx

from . import review_archive, review_extract
from .glossary import write_json
from .summary import paper_dir


class ReviewUnavailable(Exception):
    """本次没有可采纳的公开审稿，说明可直接展示给读者。"""


_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_KINDS = {
    "official_review": "Official_Review", "review": "Official_Review",
    "official_comment": "Official_Comment", "comment": "Official_Comment",
    "public_comment": "Official_Comment", "official_response": "Official_Comment",
    "rebuttal_comment": "Official_Comment", "reply_rebuttal_comment": "Official_Comment",
    "author_rebuttal": "Author_Rebuttal", "rebuttal": "Author_Rebuttal",
    "author_response": "Author_Rebuttal", "authors_response": "Author_Rebuttal",
    "meta_review": "Meta_Review", "metareview": "Meta_Review",
    "decision": "Decision", "paper_decision": "Decision",
}
_APIS = ("https://api2.openreview.net", "https://api.openreview.net")


def _public(note):
    return (isinstance(note, dict) and not note.get("ddate")
            and isinstance(note.get("readers"), list) and "everyone" in note["readers"]
            and "everyone" not in (note.get("nonreaders") or []))


def _content(note):
    # 公开帖里的单个字段也可能限定读者。旧版字段是直接值，新版是带 value 的对象。
    content = {}
    if not isinstance(note.get("content"), dict):
        return content
    for name, field in note["content"].items():
        if isinstance(field, dict):
            if (field.get("delete") or "everyone" in (field.get("nonreaders") or [])
                    or ("readers" in field and not _public(field))):
                continue
            field = field.get("value")
        if field is not None:
            content[name] = {"value": field}
    return content


def _kind(note):
    invitations = [note.get("_kind"), note.get("invitation"), *(note.get("invitations") or [])]
    for invitation in invitations:
        if isinstance(invitation, str):
            key = invitation.rsplit("/", 1)[-1].lower().replace("-", "_")
            if key in _KINDS:
                return _KINDS[key]


def normalize_notes(forum: str, notes: list[dict]) -> list[dict]:
    """统一两版字段，保留帖号、父帖、署名、原文和许可，不猜测作者回复的归属。"""
    result = {}
    for note in notes:
        if not _public(note) or note.get("forum") != forum or note.get("id") == forum:
            continue
        if not all(isinstance(note.get(key), str) and _ID.fullmatch(note[key]) for key in ("id", "replyto")):
            continue
        kind, content = _kind(note), _content(note)
        signatures = note.get("signatures")
        if not kind or not content or not isinstance(signatures, list) or not signatures:
            continue
        if not all(isinstance(s, str) and s for s in signatures):
            continue
        created = note.get("cdate") or note.get("tcdate")
        result[note["id"]] = {
            "id": note["id"], "forum": forum, "replyto": note["replyto"], "readers": ["everyone"],
            "signatures": signatures, "cdate": created if isinstance(created, int) else 0,
            "license": note.get("license") or "", "_kind": kind, "content": content,
        }
    return sorted(result.values(), key=lambda n: (n["cdate"], n["id"]))


def _titles(paper, blocks):
    """只取首页论文标题和已登记的完整标题，排除路径、邮件地址及明显的章节名。"""
    first = next((b.get("en") for b in blocks if b.get("page") == 1 and b.get("kind") == "title"), "")
    titles = []
    for value in (first, paper.get("title")):
        title = " ".join((value or "").split())
        if (len(review_archive.title_key(title)) < 12 or len(title) > 400 or
                re.search(r"@|[/\\]|\.pdf$|^arxiv[:\-]|^\d+\.?\s+introduction\b", title, re.I)):
            continue
        if title not in titles:
            titles.append(title)
    # 本地上传的登记标题可能是文件名，即使 PDF 上有 arXiv 编号也仅允许检索首页题名。
    online = None
    published = paper.get("venue") not in (None, "", "本地上传") and not paper["id"].startswith("local:")
    if titles and (titles[0] == " ".join((first or "").split()) or published):
        online = titles[0]
    return titles, online


def _get(api, path, **params):
    try:
        response = httpx.get(api + path, params=params, timeout=4, follow_redirects=False)
        if (response.status_code in (401, 403) or response.is_redirect
                or "text/html" in response.headers.get("content-type", "")
                or b"ChallengeRequiredError" in response.content[:256]):
            raise ReviewUnavailable("OpenReview 要求验证，已停止自动获取。")
        if response.status_code == 429:
            raise ReviewUnavailable("OpenReview 请求过于频繁，请稍后再试。")
        if response.status_code == 404:
            return []
        response.raise_for_status()
        data = response.json()
        rows = data.get("notes") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ReviewUnavailable("OpenReview 返回的审稿数据格式异常。")
        if path == "/notes" and (data.get("count") or 0) > len(rows):
            raise ReviewUnavailable("OpenReview 未返回完整讨论，已暂停整理。")
        return rows
    except (httpx.HTTPError, ValueError) as exc:
        raise ReviewUnavailable("暂时无法读取 OpenReview，请稍后重试。") from exc


def _conference(venue):
    match = re.fullmatch(r"([a-zA-Z0-9]+)\s+(20\d{2})", (venue or "").strip())
    if match:
        return f"{match[1]}.cc/{match[2]}/Conference".casefold()


def _conflicting_venue(venue, notes):
    """旧的会议索引没有 venueid，仅在正式评审署名明确指向别次会议时排除。"""
    expected = _conference(venue)
    if expected:
        for note, _ in review_extract.official_reviews(notes):
            for signature in note["signatures"]:
                match = re.match(r"([a-z0-9]+\.cc/20\d{2}/Conference)/", signature, re.I)
                if match and match[1].casefold() != expected:
                    return True
    return False


def _match(api, title, venue=None):
    # 搜索仅用于找候选项，必须是唯一完整同名的公开投稿，不能拿相似度最高的结果。
    key = review_archive.title_key(title)
    found = {}
    for row in _get(api, "/notes/search", term=title, source="all", limit=100):
        if (not _public(row) or not isinstance(row.get("id"), str)
                or not _ID.fullmatch(row["id"]) or row["id"] != row.get("forum")):
            continue
        # OpenReview also indexes DBLP bibliography records. These are not review forums.
        invites = row.get("invitations")
        if not isinstance(invites, list):
            invites = []
        content = _content(row)
        venue_id = content.get("venueid", {}).get("value")
        if any(isinstance(v, str) and v.casefold().startswith("dblp.org/")
               for v in [*invites, row.get("invitation"), venue_id]):
            continue
        value = content.get("title", {}).get("value")
        if isinstance(value, str) and review_archive.title_key(value) == key:
            found[row["id"]] = venue_id.casefold() if isinstance(venue_id, str) else ""
    # 同一工作可能另投或撤稿。只有登记会议和年份能唯一确定投稿时才消歧。
    expected = _conference(venue)
    if expected and all(found.values()):
        matches = [key for key, value in found.items() if value == expected]
        if len(matches) == 1:
            return matches[0]
        if len(found) == 1:
            return None
    if len(found) > 1:
        raise ReviewUnavailable("找到多篇同名投稿，无法唯一确定审稿讨论。")
    return next(iter(found), None)


def _reviews(forum, raw):
    notes = normalize_notes(forum, raw)
    if any(review_extract.official_reviews(notes)):
        return forum, notes


def _forum(paper):
    paper_id = paper["id"]
    return paper.get("openreview_forum") or (
        paper_id.removeprefix("openreview:") if paper_id.startswith("openreview:") else None)


def save_public(paper, forum, notes):
    """单独保存已过滤的公开原帖，中文整理的成功与否不影响原文阅读。"""
    path = paper_dir(paper["id"]) / "review-public.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, {
        "paper_id": paper["id"], "forum": forum, "venue": paper.get("venue"),
        "title_key": review_archive.title_key(paper.get("title") or ""),
        "notes": notes,
    })


def _cached(paper, forum):
    try:
        path = paper_dir(paper["id"]) / "review-public.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["paper_id"] != paper["id"] or not _ID.fullmatch(data["forum"]):
            return None
        if forum and forum != data["forum"]:
            return None
        if not forum and (data["venue"] != paper.get("venue")
                          or data["title_key"] != review_archive.title_key(paper.get("title") or "")):
            return None
        return _reviews(data["forum"], data["notes"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def import_thread(paper, thread):
    """从 OpenReview 的 note + replies 归档补录一篇，要求题名及投稿信息相符。"""
    note, raw = thread.get("note"), thread.get("replies")
    if not _public(note) or not isinstance(raw, list):
        raise ReviewUnavailable("归档中缺少公开投稿或讨论列表。")
    forum = note.get("id")
    content = _content(note)
    title = content.get("title", {}).get("value")
    venue = content.get("venueid", {}).get("value")
    known = _forum(paper)
    correct_venue = isinstance(venue, str) and _conference(paper.get("venue")) == venue.casefold()
    if (not isinstance(forum, str) or not _ID.fullmatch(forum) or note.get("forum") != forum
            or not isinstance(title, str) or not title.strip()
            or review_archive.title_key(title) != review_archive.title_key(paper["title"])
            or not (known == forum if known else correct_venue)):
        raise ReviewUnavailable("公开投稿与登记的论文题名、论坛或会议年份不匹配。")
    result = _reviews(forum, raw)
    if not result:
        raise ReviewUnavailable("未找到可阅读的公开正式审稿。")
    save_public(paper, *result)
    return sum(1 for _ in review_extract.official_reviews(result[1]))


def fetch(paper: dict, blocks: list, *, local_only=False) -> tuple[str, list[dict]]:
    paper_id = paper["id"]
    forum = _forum(paper)
    if forum and not _ID.fullmatch(forum):
        raise ReviewUnavailable("OpenReview 论坛编号无效。")
    titles, query = _titles(paper, blocks)
    if not forum and not titles:
        raise ReviewUnavailable("没有可用于匹配公开审稿的完整论文标题或论坛编号。")
    cached = _cached(paper, forum)
    if cached:
        # 已核实的逐篇归档可以消除大索引里的同名歧义，不能切换到别次投稿。
        forum = cached[0]
    try:
        local = review_archive.lookup(titles, forum)
    except review_archive.AmbiguousTitle as exc:
        raise ReviewUnavailable(str(exc)) from exc
    except (OSError, sqlite3.Error, ValueError, zlib.error) as exc:
        if cached:
            return cached
        raise ReviewUnavailable("本地审稿索引不可读，请检查归档。") from exc
    if local:
        result = _reviews(*local)
        if not result:
            forum = local[0]
        elif cached:
            # 预览和整理选用同一份完整讨论。旧索引不能覆盖逐篇补录或修订的原帖。
            indexed = {note["id"]: note for note in result[1]}
            if all(indexed.get(note["id"]) == note for note in cached[1]):
                return result
            return cached
        elif forum or not _conflicting_venue(paper.get("venue"), result[1]):
            return result
    if cached:
        return cached
    if local_only or os.environ.get("READING_REVIEW_ONLINE") == "0":
        raise ReviewUnavailable("本地归档未找到匹配的公开审稿，当前未开启在线查询。")
    arxiv = paper.get("arxiv_id") or paper_id.removeprefix("arxiv:")
    if not forum and not (query and re.fullmatch(r"\d{4}\.\d{4,5}(?:v\d+)?", arxiv)):
        raise ReviewUnavailable("本地归档未匹配到公开审稿，缺少可确认的公开论文信息，未联网查询。")
    # 较早会议优先使用旧版。只有正常返回但未命中时才检查另一版，遇到验证或限流立即结束。
    for api in (_APIS[::-1] if (paper.get("year") or 2024) < 2024 else _APIS):
        match = forum or _match(api, query, paper.get("venue"))
        if match:
            result = _reviews(match, _get(api, "/notes", forum=match, limit=1000))
            if result:
                return result
    raise ReviewUnavailable("没有找到可确认的公开审稿记录。")
