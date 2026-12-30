"""将有出处的方法卡片写入论文目录和共享组件库。"""

import argparse
import hashlib
import json
import re
import unicodedata

from backend.library import components as library_components

from backend.shared.component_tags import extracted_tags
from . import store
from .glossary import object_schema, paper_lock, write_json
from .llm import call_json
from .summary import (
    PROMPTS, STRING, STRINGS, block_text, paper_dir, read_blocks, seed_paper, valid_sources,
)


CARD_FIELDS = ("problem", "io", "formula", "procedure", "assumption", "scope", "limits",
               "transfer", "code_ref")


def name_key(name):
    return "".join(unicodedata.normalize("NFKC", name).casefold().split())


def schema_for(tags):
    card = object_schema({
        **{field: STRING for field in ("id", "name", "canonical", *CARD_FIELDS)},
        "tags": {"type": "array", "items": {"type": "string", "enum": list(tags)}},
        "sources": STRINGS,
    })
    return object_schema({"components": {"type": "array", "items": card}})


def _card(row, paper_id, prefix, known, allowed_tags):
    name = row["name"].strip()
    canonical = row["canonical"].strip()
    sources = valid_sources(row["sources"], known)
    tags = valid_sources(row["tags"], allowed_tags)
    if not (name and canonical and tags and sources):
        return None
    short = row["id"].strip().lower().removeprefix(prefix + "-")
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", short):
        return None
    component_id = f"{prefix}-{short}"

    return {
        "id": component_id, "name": name, "canonical": canonical,
        "tags": extracted_tags(name, canonical, tags),
        "paper_id": paper_id, "sources": sources,
        **{field: row[field].strip() or "论文未报告" for field in CARD_FIELDS},
        "origin": "extracted", "is_new": False, "run_id": None,
    }


def generate(paper, blocks):
    paper_id = paper.get("id") or paper["paper_id"]
    short_name = paper.get("short_name") or paper.get("title") or paper_id
    # 使用稳定的论文标识，纯中文题名和同名论文也可分别入库。
    prefix = "paper-" + hashlib.sha256(paper_id.encode()).hexdigest()[:16]
    tags = list(library_components.tags())
    schema = schema_for(tags)
    known = {b["id"] for b in blocks}
    prompt = (PROMPTS / "components.md").read_text(encoding="utf-8")
    prompt += "\n" + json.dumps({"short_name": short_name, "id_prefix": prefix,
                                 "tags": tags}, ensure_ascii=False)
    prompt += "\n论文块\n" + block_text(blocks)
    cards = {}
    names = set()
    feedback = ""
    for _ in range(2):
        for row in call_json(prompt + feedback, schema)["components"]:
            card = _card(row, paper_id, prefix, known, tags)
            if not card or card["id"] in cards:
                continue
            keys = {name_key(card[k]) for k in ("name", "canonical")}
            if keys & names:
                continue
            cards[card["id"]] = card
            names.update(keys)
            if len(cards) == 4:
                break
        if cards:
            break
        feedback = "\n请检查输出，每项需含名称、规范名、合规 ID、至少一个标签及有效出处。原文无依据时返回空数组。"
    if not cards:
        raise ValueError(f"{paper_id} 未找到有出处的合格组件")

    return list(cards.values())


def extract(paper, blocks):
    paper_id = paper.get("id") or paper["paper_id"]
    result = generate(paper, blocks)
    directory = paper_dir(paper_id)
    directory.mkdir(parents=True, exist_ok=True)
    with paper_lock(directory):
        store.upsert_components(result)
        write_json(directory / "components.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description="提取并保存论文的方法组件")
    parser.add_argument("paper_id", help="论文 ID")
    paper_id = parser.parse_args().paper_id
    result = extract(seed_paper(paper_id), read_blocks(paper_id))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
