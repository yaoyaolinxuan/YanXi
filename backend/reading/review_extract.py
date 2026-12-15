"""整理公开审稿讨论。按 replyto 隔离审稿人，原始评分、决定和回复出处由代码确定。"""

import json
import logging
import re
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor

from .glossary import PROMPTS, object_schema
from .llm import call_json


_STRING = {"type": "string"}
_OPTIONAL = {"type": ["string", "null"]}
_POINT = object_schema({
    "type": {"type": "string", "enum": ["W", "Q", "R"]},
    "text": _STRING, "review_id": _STRING, "issue_quote": _STRING,
    "response": _OPTIONAL, "note_id": _OPTIONAL, "quote": _OPTIONAL,
})
SCHEMA = object_schema({"points": {"type": "array", "items": _POINT}})
META_SCHEMA = object_schema({"meta": _STRING})


def _fields(note):
    values = {}
    for key, item in note["content"].items():
        value = item.get("value") if isinstance(item, dict) else item
        if isinstance(value, (str, float, int)) and str(value).strip():
            values[key.casefold()] = str(value).strip()
    return values


def _rating(note):
    fields = _fields(note)
    for key in ("rating", "recommendation", "overall_rating", "overall_recommendation"):
        match = re.match(r"^(\d+(?:\.\d+)?)\b", fields.get(key, ""))
        if match:
            return float(match[1]) if "." in match[1] else int(match[1])
    return None


def _signature(note):
    return (note.get("signatures") or [""])[0].split("/")[-1]


def _text(note):
    fields = _fields(note)
    if note["_kind"] == "Official_Review":
        # v1 常把优缺点合写，v2 通常分成 weaknesses 和 questions。
        fields = {k: v for k, v in fields.items() if k not in {
            "rating", "recommendation", "overall_rating", "overall_recommendation", "title", "confidence",
            "code_of_conduct", "flag_for_ethics_review"}}
        return "\n\n".join(f"{key}: {value}" for key, value in fields.items())
    return "\n\n".join(v for k, v in fields.items() if k != "title")


def _reply_anchor(text):
    """只含称呼、致谢或催回复的帖子仍可阅读，但不当作作者对问题的答复。"""
    for line in re.split(r"(?<=[.!?])\s+|\n+", text):
        line = line.strip()
        words = line.strip("*# ").lower()
        if not words or re.match(r"^(dear\b|best regards\b|sincerely\b|(?:the )?authors\W*$|"
                                 r"(?:we )?look(?:ing)? forward\b)", words):
            continue
        if re.match(r"^((?:many )?thank|we (?:would like to )?(?:thank|appreciate)|感谢|谢谢)", words):
            if not re.search(r"[,;:]\s*(?:we|the|our|yes|no)\b|\bwe (?:have|added|will)\b", words):
                continue
        return line[:100]
    return ""


def _thread(root, children):
    """回复只能认领所在分支最近的审稿帖，跳过其他审稿人、主席、无署名评论及其子树。"""
    posts = []
    queue = deque([(root, root["id"])])
    seen = set()
    while queue:
        note, issue = queue.popleft()
        key = note["id"]
        if key in seen:
            continue
        seen.add(key)
        if note is not root and note["_kind"] not in ("Official_Comment", "Author_Rebuttal"):
            continue
        signature = _signature(note)
        if note is root or (signature and signature == _signature(root)):
            role = "reviewer"
            issue = key
        elif signature.casefold() in {"authors", "author"}:
            role = "author"
        else:
            continue
        text = _text(note)
        if text and (role == "reviewer" or _reply_anchor(text)):
            posts.append({"id": key, "role": role, "review_id": issue,
                          "replyto": note["replyto"], "text": text})
        queue.extend((child, issue) for child in children[key])
    return posts


def _generate(data, schema):
    payload = json.dumps(data, ensure_ascii=False)
    # 超长线程保留整帖阅读，避免截断后错判作者未回复。
    if len(payload) > 120_000:
        raise ValueError("审稿讨论串过长")
    prompt = (PROMPTS / "review.md").read_text(encoding="utf-8")
    return call_json(prompt + "\n" + payload, schema, timeout=120)


def _chinese(text):
    if not isinstance(text, str) or not re.search(r"[\u3400-\u9fff]", text):
        raise ValueError("缺少中文整理")
    return text.strip()


def _quote(value, post):
    quote = (value or "").strip()
    if not 8 <= len(quote) <= 200:
        raise ValueError("原帖中找不到有效引文")
    if quote in post["text"]:
        return quote
    # 模型有时会合并换行或多余空格。定位索引仍然返回原帖中的实际片段。
    match = re.search(r"\s+".join(map(re.escape, quote.split())), post["text"])
    if not match:
        raise ValueError("原帖中找不到有效引文")
    return match[0]


def _response(item, issue, by_id):
    reply = by_id[item["note_id"]]
    if reply["role"] != "author" or reply["review_id"] != issue["id"]:
        raise ValueError("回复不属于该条审稿讨论")
    quote = _quote(item["quote"], reply)
    if not _reply_anchor(quote):
        raise ValueError("致谢不是回复依据")
    return _chinese(item["response"]), {"note_id": reply["id"], "quote": quote}


def _points(posts):
    by_id = {p["id"]: p for p in posts}
    points, links, issues = [], {}, {}
    counts = Counter()
    partial = False
    complete = 0
    for item in _generate({"thread": posts}, SCHEMA)["points"]:
        try:
            issue = by_id[item["review_id"]]
            if issue["role"] != "reviewer":
                raise ValueError("意见的署名不属于审稿人")
            original_quote = _quote(item["issue_quote"], issue)
            text = _chinese(item["text"])
            kind = item["type"]
            if kind not in {"W", "Q", "R"} or (kind == "R") != (issue["id"] != posts[0]["id"]):
                raise ValueError("初评和追问不匹配")
        except (KeyError, ValueError, TypeError, AttributeError):
            partial = True
            continue
        counts[kind] += 1
        key = f"{kind}{counts[kind]}"
        issues[key] = {"note_id": issue["id"], "quote": original_quote}
        response = None
        try:
            if any(item[k] is not None for k in ("response", "note_id", "quote")):
                response, links[key] = _response(item, issue, by_id)
            complete += 1
        except (KeyError, ValueError, TypeError, AttributeError):
            # 单条引文不匹配时保留可验证的中文问题，其他条目继续正常整理。
            partial = True
        points.append({"id": key, "text": text, "response": response})
    if not complete:
        raise ValueError("没有生成审稿意见")
    return points, links, issues, partial


def _original(root, posts):
    # 仅按整篇初评展示第一条直接回复，不将其拆分后强配给某个问题。
    fields = _fields(root)
    text = "\n\n".join(fields[k] for k in ("weaknesses", "questions", "strength_and_weaknesses",
                                           "strengths_and_weaknesses", "main_review", "review",
                                           "summary_of_the_review") if k in fields)
    point = {"id": "Q1", "text": text or posts[0]["text"], "response": None}
    links = {}
    for post in posts:
        if post["role"] == "author" and post["replyto"] == root["id"]:
            point["response"] = post["text"]
            links["Q1"] = {"note_id": post["id"], "quote": _reply_anchor(post["text"])}
            break
    return [point], links


def _organize(root, posts):
    try:
        return _points(posts)
    except Exception as exc:
        logging.warning("审稿帖 %s 暂用原文（%s）", root["id"], type(exc).__name__)
        points, links = _original(root, posts)
        return points, links, {}, True


def _meta(notes):
    # 优先独立的综合意见。ICLR 2023、2022 的综合意见分别在 Decision 的专用字段和 comment 中。
    candidates = [n for kind in ("Meta_Review", "Decision")
                  for n in reversed(notes) if n["_kind"] == kind]
    for note in candidates:
        if note["_kind"] == "Meta_Review":
            text = _text(note)
        else:
            text = "\n\n".join(v for k, v in _fields(note).items()
                               if k == "comment" or k.startswith(("metareview", "meta_review", "justification_for_")))
        if text:
            try:
                return _chinese(_generate({"meta": text}, META_SCHEMA)["meta"]), False
            except Exception as exc:
                logging.warning("领域主席意见暂用原文（%s）", type(exc).__name__)
                return text, True
    return None, False


def official_reviews(notes):
    """原文预览和中文整理共用同一批正式评审、署名和分数。"""
    seen = set()
    for note in notes:
        if note["_kind"] != "Official_Review" or not _text(note):
            continue
        name = re.sub(r"^(?:Anon(?:ymous)?_?)?Reviewer[_ #\-]*", "", _signature(note), flags=re.I)
        name = name or str(len(seen) + 1)
        if name in seen:
            name = f"{name}-{note['id']}"
        seen.add(name)
        yield note, {"reviewer": name, "rating": _rating(note)}


def extract(paper: dict, forum: str, notes: list[dict]) -> tuple[dict, dict, bool]:
    """返回共享 Review、独立的原文定位表、是否含原文降级。"""
    ordered = sorted((n for n in notes if n["forum"] == forum),
                     key=lambda n: (n.get("cdate") or 0, n["id"]))
    decision = next((_fields(n)["decision"] for n in reversed(ordered)
                     if n["_kind"] == "Decision" and "decision" in _fields(n)), None)
    result = {"paper_id": paper["id"], "forum_url": "https://openreview.net/forum?id=" + forum,
              "reviews": [], "meta": None, "decision": decision}
    children = defaultdict(list)
    for note in ordered:
        children[note["replyto"]].append(note)
    roots = list(official_reviews(ordered))
    if not roots:
        return result, {}, False

    sources = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(_organize, root, _thread(root, children)) for root, _ in roots]
        result["meta"], fallback = pool.submit(_meta, ordered).result()
        for (root, reviewer), job in zip(roots, jobs):
            points, links, issues, original = job.result()
            fallback |= original
            name = reviewer["reviewer"]
            sources[name] = {"review": root["id"], "points": links}
            if issues:
                sources[name]["issues"] = issues
            result["reviews"].append({**reviewer, "points": points})
    return result, sources, fallback
