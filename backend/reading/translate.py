"""按页翻译并解读切好的论文块。"""

import argparse
import csv
import json
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import store
from .glossary import PROMPTS, build_glossary, object_schema, paper_lock, write_json
from .llm import call_json
from .summary import numeric_tokens


ROOT = store.ROOT
NOTE_SCHEMA = object_schema({
    "type": {"type": "string", "enum": ["key", "insight", "doubt"]},
    "title": {"type": "string"},
    "body": {"type": "string"},
})
BLOCK_SCHEMA = object_schema({
    "id": {"type": "string"},
    "zh": {"type": "string"},
    "notes": {"type": "array", "items": NOTE_SCHEMA},
})
PAGE_SCHEMA = object_schema({"blocks": {"type": "array", "items": BLOCK_SCHEMA}})
REPAIR_SCHEMA = object_schema({"repairs": {"type": "array", "items": object_schema({
    "id": {"type": "string"}, "index": {"type": "integer"},
    "title": {"type": "string"}, "body": {"type": "string"},
})}})


def _block_images(blocks):
    images = {}
    for block in blocks:
        if block["kind"] in ("figure", "table") and block.get("img"):
            path = ROOT / block["img"]
            if path.is_file():
                images[block["id"]] = path
    return images


def _supported_body(body, evidence):
    return "按本块数字计算" in body or all(
        value in evidence for _, value in numeric_tokens(body, claims=True)
    )


def check_notes(block):
    """返回正文含无出处数字的原解读，保持原顺序。"""
    evidence = {value for _, value in numeric_tokens(block["en"])}
    return [note for note in block["notes"] if not _supported_body(note["body"], evidence)]


def repair_page(page_blocks):
    """就地修正本页解读，返回成功重写和删除的条数。"""
    issues = []
    sources = []
    for block in page_blocks:
        bad = check_notes(block)
        if bad:
            sources.append(block)
            issues.append({
                "id": block["id"], "kind": block["kind"], "en": block["en"],
                "notes": [dict(note, index=i) for i, note in enumerate(block["notes"]) if note in bad],
            })
    if not issues:
        return 0, 0

    images = _block_images(sources)
    instructions = (PROMPTS / "repair_notes.md").read_text(encoding="utf-8")
    prompt = instructions + "\n" + json.dumps({"blocks": issues, "image_ids": list(images)}, ensure_ascii=False)
    response = call_json(prompt, REPAIR_SCHEMA, images=list(images.values()))
    replacements = {(r["id"], r["index"]): r for r in response["repairs"]}
    repaired = deleted = 0
    for block, issue in zip(sources, issues):
        evidence = {value for _, value in numeric_tokens(block["en"])}
        notes = list(block["notes"])
        # 倒序删除，保证之后处理的序号仍对应请求里的原解读。
        for note in reversed(issue["notes"]):
            index = note["index"]
            replacement = replacements.get((block["id"], index))
            body = replacement["body"].strip() if replacement else ""
            if body and _supported_body(body, evidence):
                notes[index] = dict(notes[index], title=replacement["title"], body=body)
                repaired += 1
            else:
                del notes[index]
                deleted += 1
        block["notes"] = notes
    return repaired, deleted


def continuations(blocks):
    """Adjacent-page sentence pairs. Keep source blocks and their IDs intact."""
    previous = None
    for block in blocks:
        text = block["en"].strip()
        # Floating captions, figures and author footnotes can sit between two
        # halves of the same sentence. Headings and displayed equations cannot.
        if block["kind"] in {"figure", "table"} or re.match(r"^[∗*†‡]\s*[A-Z]", text):
            continue
        if block["kind"] != "text" or not text:
            previous = None
            continue
        if previous and block["page"] == previous["page"] + 1:
            tail = previous["en"].rstrip()
            open_paren = tail.count("(") > tail.count(")")
            if (len(tail) >= 12 and re.search(r"[A-Za-z]", tail)
                    and not re.search(r"[.!?。！？:：][\]）)’”'\" ]*$", tail)
                    and (re.match(r"^[a-z]", text) or open_paren and ")" in text[:160]
                         or re.search(r"\b(?:where|with|and|for|of|the|to|in|by|is|are)$", tail))):
                yield previous, block
        previous = block


def continuation_context(blocks):
    """Build both directions before the page workers start, even on partial retries."""
    context = defaultdict(dict)
    for left, right in continuations(blocks):
        context[left["id"]]["next"] = right["en"].strip()[:700]
        context[right["id"]]["previous"] = left["en"].strip()[-700:]
    return context


def translate_page(page_no, page_blocks, glossary, context, title, adjacent=None) -> dict:
    """返回本页结果；每个遗漏的块有一次单独补译机会。"""
    instructions = (PROMPTS / "translate.md").read_text(encoding="utf-8")

    def request(blocks):
        images = _block_images(blocks)

        payload = {
            "page": page_no,
            "title": title,
            "glossary": glossary,
            "context": context,
            "blocks": [{key: b[key] for key in ("id", "kind", "en")} for b in blocks],
            "image_ids": list(images),
        }
        if adjacent:
            payload["continuations"] = {b["id"]: adjacent[b["id"]] for b in blocks if b["id"] in adjacent}
        prompt = instructions + "\n" + json.dumps(payload, ensure_ascii=False)
        response = call_json(prompt, PAGE_SCHEMA, images=list(images.values()))
        expected = {b["id"]: b["kind"] for b in blocks}
        found = {}
        for item in response["blocks"]:
            block_id = item["id"]
            if block_id in expected and block_id not in found:
                notes = [] if expected[block_id] == "title" else item["notes"]
                found[block_id] = {"id": block_id, "zh": item["zh"], "notes": notes}
        return found

    found = request(page_blocks) if page_blocks else {}
    for block in page_blocks:
        if block["id"] not in found:
            found.update(request([block]))
    translated = [{**b, **found.get(b["id"], {"zh": "", "notes": []})} for b in page_blocks]
    repair_page(translated)
    return {"blocks": [_translation_item(b) for b in translated]}


def _translation_item(block):
    return {key: block[key] for key in ("id", "zh", "notes")}


def _paper_title(blocks):
    if blocks:
        seeds = store.SEED
        if seeds.is_file():
            with seeds.open(encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    if row["paper_id"] == blocks[0]["paper_id"]:
                        return row["title"]
    return next((b["en"] for b in blocks if b["page"] == 1 and b["kind"] == "title"), "")


def _page_glossaries(by_page, glossary, selected):
    """按原文顺序标出前页出现过的词，使并发页也能处理术语首现。"""
    patterns = {
        t["en"]: re.compile(r"(?<!\w)" + re.escape(t["en"]) + r"(?!\w)", re.IGNORECASE)
        for t in glossary if t["en"] != t["zh"]
    }
    seen = set()
    result = {}
    for page in sorted(by_page):
        if page in selected:
            result[page] = [
                dict(t, note=(t["note"] + " 前页已出现。").strip()) if t["en"] in seen else t
                for t in glossary
            ]
        text = "\n".join(b["en"] for b in by_page[page])
        seen.update(en for en, pattern in patterns.items() if en not in seen and pattern.search(text))
    return result


def read_page_cache(cache):
    if not cache.is_file():
        return {}
    return {b["id"]: b for b in json.loads(cache.read_text(encoding="utf-8"))["blocks"]}


def translate_paper(paper_dir, pages=None, workers=4, force=False) -> list[dict]:
    """翻译指定页并返回合并后的完整 Block 列表。"""
    paper_dir = Path(paper_dir)
    path = paper_dir / "blocks.json"
    blocks = json.loads(path.read_text(encoding="utf-8"))
    glossary = build_glossary(paper_dir, blocks, force=force)
    by_page = defaultdict(list)
    for block in blocks:
        by_page[block["page"]].append(block)
    selected = set(by_page) if pages is None else set(by_page).intersection(pages)
    if not selected:
        return blocks

    title = _paper_title(blocks)
    glossaries = _page_glossaries(by_page, glossary, selected)
    adjacent = continuation_context(blocks)
    cache_dir = paper_dir / "tr"
    cache_dir.mkdir(exist_ok=True)

    def process_page(page):
        cache = cache_dir / f"p{page}.json"
        cached = {} if force else read_page_cache(cache)
        pending = [b for b in by_page[page] if b["id"] not in cached or
                   (b["en"].strip() and not cached[b["id"]]["zh"].strip())]
        if pending:
            previous = by_page.get(page - 1)
            context = previous[-1]["en"] if previous else ""
            result = translate_page(page, pending, glossaries[page], context, title, adjacent)
            cached.update({b["id"]: b for b in result["blocks"]})
            write_json(cache, {"blocks": [cached[b["id"]] for b in by_page[page]]})
        return page, cache

    with ThreadPoolExecutor(max_workers=workers) as pool:
        caches = dict(pool.map(process_page, sorted(selected)))

    # 模型请求期间其他任务可能已写回另一页，只在合并时加锁并重读。
    with paper_lock(paper_dir):
        updates = {}
        for page, cache in caches.items():
            items = json.loads(cache.read_text(encoding="utf-8"))["blocks"]
            updates[page] = {item["id"]: item for item in items}
        latest = json.loads(path.read_text(encoding="utf-8"))
        for block in latest:
            item = updates.get(block["page"], {}).get(block["id"])
            if item is not None:
                block.update(zh=item["zh"], notes=item["notes"])
        write_json(path, latest)
    return latest


def _sync_notes_cache(cache, page_blocks, changed_ids):
    """将修订合入最新页缓存，也恢复块文件已修好而缓存仍有错的条目。"""
    result = json.loads(cache.read_text(encoding="utf-8")) if cache.is_file() else {"blocks": []}
    cached = {b["id"]: b for b in result["blocks"]}
    stale = 0
    for block in page_blocks:
        row = cached.get(block["id"])
        if row is None or row["notes"] == block["notes"]:
            continue
        if block["id"] not in changed_ids:
            if check_notes(block) or not check_notes({**block, "notes": row["notes"]}):
                continue
            stale += 1
        row["notes"] = block["notes"]
    if changed_ids or stale:
        result["blocks"].extend(_translation_item(b) for b in page_blocks if b["id"] not in cached)
        cache.parent.mkdir(exist_ok=True)
        write_json(cache, result)
    return stale


def repair_paper_notes(paper_dir, pages=None, workers=4):
    """逐页修订已有解读，把同一份结果合并到块文件和翻译缓存。"""
    paper_dir = Path(paper_dir)
    path = paper_dir / "blocks.json"
    by_page = defaultdict(list)
    for block in json.loads(path.read_text(encoding="utf-8")):
        if pages is None or block["page"] in pages:
            by_page[block["page"]].append(block)

    def process_page(page):
        page_blocks = by_page[page]
        cache = paper_dir / "tr" / f"p{page}.json"
        while True:
            candidates = [b.copy() for b in page_blocks]
            repaired, deleted = repair_page(candidates)
            changed = [(old, new) for old, new in zip(page_blocks, candidates) if old["notes"] != new["notes"]]
            with paper_lock(paper_dir):
                latest = json.loads(path.read_text(encoding="utf-8"))
                page_blocks = [b for b in latest if b["page"] == page]
                current = {b["id"]: b for b in page_blocks}
                # 同一块在请求期间被重新切分或编辑时，以新版重新校验。
                if any(current.get(old["id"], {}).get(key) != old.get(key)
                       for old, _ in changed for key in ("en", "kind", "img", "notes")):
                    continue
                for _, new in changed:
                    current[new["id"]]["notes"] = new["notes"]

                stale = _sync_notes_cache(cache, page_blocks, {new["id"] for _, new in changed})
                if changed:
                    write_json(path, latest)
                return page, repaired, deleted, stale

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for page, repaired, deleted, stale in pool.map(process_page, sorted(by_page)):
            extra = f"，另同步 {stale} 个旧缓存块" if stale else ""
            print(f"第 {page} 页：修复 {repaired} 条，删除 {deleted} 条{extra}", flush=True)


def _parse_pages(value):
    pages = set()
    for part in value.split(","):
        match = re.fullmatch(r"([1-9]\d*)(?:-([1-9]\d*))?", part.strip())
        if not match:
            raise argparse.ArgumentTypeError("页码应为正整数或范围，例如 1-3,5")
        start = int(match[1])
        end = int(match[2] or match[1])
        if end < start:
            raise argparse.ArgumentTypeError("结束页不能小于起始页")
        pages.update(range(start, end + 1))
    return pages


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paper_dir", type=Path, help="含 blocks.json 的论文目录")
    parser.add_argument("--pages", type=_parse_pages, help="页码范围，例如 1-3,5，默认全部")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--force", action="store_true", help="重新生成术语表并翻译指定页")
    mode.add_argument("--repair-notes", action="store_true", help="修复已有解读中的无出处数字并同步页缓存")
    args = parser.parse_args()
    if args.repair_notes:
        repair_paper_notes(args.paper_dir, pages=args.pages)
    else:
        translate_paper(args.paper_dir, pages=args.pages, force=args.force)


if __name__ == "__main__":
    main()
