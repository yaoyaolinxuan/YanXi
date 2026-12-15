"""生成带块级出处的整体摘要，并校验引文中的数字。"""

import argparse
import csv
import json
import re
from collections import defaultdict, deque
from decimal import Decimal
from pathlib import Path

from . import store
from .glossary import object_schema, paper_lock, write_json
from .llm import call_json


ROOT = store.ROOT
PROMPTS = Path(__file__).with_name("prompts")
FIELDS = ("problem", "method", "novelty", "result", "cost")
UNREPORTED = "论文未报告"
STRING = {"type": "string"}
STRINGS = {"type": "array", "items": STRING}
ITEM = object_schema({
    "field": {"type": "string", "enum": list(FIELDS)},
    "text": STRING,
    "sources": STRINGS,
})
SCHEMA = object_schema({"items": {"type": "array", "items": ITEM}})
NUMBER = re.compile(
    r"[+−-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
    r"(?:[eE][+−-]?\d+)?(?:[ \t]*[%％])?"
)


def paper_dir(paper_id):
    return ROOT / "data" / "papers" / store.paper_folder(paper_id)


def read_blocks(paper_id):
    return json.loads((paper_dir(paper_id) / "blocks.json").read_text(encoding="utf-8"))


def seed_paper(paper_id):
    if store.SEED.is_file():
        with store.SEED.open(encoding="utf-8-sig", newline="") as file:
            for row in csv.DictReader(file):
                if row["paper_id"] == paper_id:
                    return {**row, "id": paper_id}
    store.init_db()
    paper = store.get_paper(paper_id)
    if paper:
        return paper
    raise ValueError(f"请先导入论文 {paper_id}")


def block_text(blocks, limit=None):
    """每个块保留 ID 和类型；超长时按原文长度分摊可用字符。"""
    headers = [f"[{b['id']}] {b['kind']}\n" for b in blocks]
    lengths = [len(b["en"]) for b in blocks]
    total = sum(lengths)
    budget = total if limit is None else limit - sum(map(len, headers)) - max(0, len(blocks) - 1)
    if budget < 0:
        raise ValueError("块标识总长度超过摘要的输入上限")
    if total > budget:
        lengths = [size * budget // total for size in lengths]
    return "\n".join(h + b["en"][:n] for h, b, n in zip(headers, blocks, lengths))


def valid_sources(ids, known):
    return list(dict.fromkeys(i for i in ids if isinstance(i, str) and i in known))


def numeric_tokens(value, claims=False):
    for m in NUMBER.finditer(value):
        raw = m[0]
        literal = raw.rstrip("%％ \t").replace(",", "").replace("−", "-")
        single_digit = re.fullmatch(r"[+-]?\d", literal)
        if claims and single_digit and not raw.endswith(("%", "％")):
            continue
        yield raw, Decimal(literal)


def check_item(field, row, evidence):
    text = row.get("text", "").strip()
    fallback = {"field": field, "text": UNREPORTED, "sources": []}
    if text == UNREPORTED:
        return fallback, ""
    sources = valid_sources(row.get("sources", []), evidence)
    if not text or not sources:
        return fallback, "缺少摘要文字或有效的出处块"
    numbers = set().union(*(evidence[source] for source in sources))
    missing = [raw for raw, value in numeric_tokens(text, claims=True) if value not in numbers]
    if missing:
        return fallback, "所引块中没有这些数字：" + "、".join(missing)
    return {"field": field, "text": text, "sources": sources}, ""


def summarize(paper, blocks):
    paper_id = paper.get("id") or paper["paper_id"]
    evidence = {b["id"]: {n for _, n in numeric_tokens(b["en"])} for b in blocks}
    prompt = (PROMPTS / "summary.md").read_text(encoding="utf-8") + "\n" + block_text(blocks, 60000)
    rows = call_json(prompt, SCHEMA)["items"]
    items, issues = [], []
    for field in FIELDS:
        candidates = [row for row in rows if row["field"] == field][:2] or [{}]
        for row in candidates:
            item, problem = check_item(field, row, evidence)
            if problem:
                issues.append({"index": len(items), "field": field, "original": row, "problem": problem})
            items.append(item)
    if issues:
        feedback = json.dumps(issues, ensure_ascii=False)
        repairs = call_json(prompt + "\n校验问题（仅重写以下条目）\n" + feedback, SCHEMA)
        by_field = defaultdict(deque)
        for row in repairs["items"]:
            by_field[row["field"]].append(row)
        for issue in issues:
            field = issue["field"]
            if by_field[field]:
                items[issue["index"]], _ = check_item(field, by_field[field].popleft(), evidence)

    result = {"paper_id": paper_id, "items": items}
    directory = paper_dir(paper_id)
    directory.mkdir(parents=True, exist_ok=True)
    with paper_lock(directory):
        store.set_summary(paper_id, result)
        write_json(directory / "summary.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description="生成并保存论文整体摘要")
    parser.add_argument("paper_id", help="论文 ID")
    paper_id = parser.parse_args().paper_id
    result = summarize(seed_paper(paper_id), read_blocks(paper_id))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
