"""基于论文原文回答侧边栏问题，清理无效引用。"""

import argparse
import json
import os
import re
from sqlite3 import OperationalError

from . import llm, store
from .glossary import object_schema
from .llm import call_json
from .glossary import paper_lock, write_json
from .summary import (
    PROMPTS, STRING, STRINGS, block_text, paper_dir, read_blocks, seed_paper, valid_sources,
)


SCHEMA = object_schema({"answer": STRING, "sources": STRINGS})
BLOCK_ID = r"p[0-9]+-b[0-9]+"
CITATION = re.compile(rf"\[\s*{BLOCK_ID}(?:[\s,，、;；]+{BLOCK_ID})*\s*\]|{BLOCK_ID}")


def _answer(blocks, question):
    prompt = (PROMPTS / "qa.md").read_text(encoding="utf-8")
    prompt += "\n论文块\n" + block_text(blocks) + "\n读者问题\n" + question
    if store.team is not None:
        response = call_json(prompt, SCHEMA)
    else:
        model = os.environ.get("READING_QA_MODEL") or ("deepseek-v4-pro" if llm.deepseek_key() else "gpt-6.2-sol")
        effort = os.environ.get("READING_QA_EFFORT", "none" if model.startswith("deepseek") else "low")
        response = call_json(prompt, SCHEMA, model=model, effort=effort)
    known = {b["id"] for b in blocks}
    cited = []

    def clean(match):
        ids = valid_sources(re.findall(BLOCK_ID, match[0]), known)
        cited.extend(ids)
        return "".join(f"[{source}]" for source in ids)

    answer_text = CITATION.sub(clean, response["answer"]).strip()
    sources = valid_sources(cited + response["sources"], known)
    if not sources or not answer_text:
        return {"answer": "论文未报告", "sources": []}
    if not cited:
        answer_text += "".join(f"[{source}]" for source in sources)
    return {"answer": answer_text, "sources": sources}


def answer(paper_id, question):
    """缓存属于当前论文；联合模式下，各个 Codex 阅读模型分别保存答案。"""
    model = revision = None
    if store.team is not None:
        if store.team.models is None:
            raise llm.LLMError("Codex 模型未就绪，请打开模型设置检查登录状态。", 503)
        settings = store.team.models.settings()
        model = settings["effective"]["reading"]
        revision = settings["revision"]
    key = " ".join(question.split())
    cache = paper_dir(paper_id) / store.qa_cache_filename()

    def answers(saved):
        return saved.setdefault(model, {}) if model is not None else saved

    if cache.is_file():
        hit = answers(json.loads(cache.read_text(encoding="utf-8"))).get(key)
        if hit:
            return hit
    try:
        blocks = store.get_blocks(paper_id)
    except (LookupError, FileNotFoundError, OperationalError):
        blocks = None
    result = _answer(blocks or read_blocks(paper_id), question)
    # A concurrent settings change can alter the model selected by the shared runner.
    if model is not None and store.team.models.settings()["revision"] != revision:
        return result
    if result["sources"] and cache.parent.is_dir():
        with paper_lock(cache.parent):
            saved = json.loads(cache.read_text(encoding="utf-8")) if cache.is_file() else {}
            answers(saved)[key] = result
            write_json(cache, saved)
    return result


def main():
    parser = argparse.ArgumentParser(description="根据论文块回答问题")
    parser.add_argument("paper_id", help="论文 ID")
    parser.add_argument("question", help="要问论文的问题")
    args = parser.parse_args()
    paper = seed_paper(args.paper_id)
    result = _answer(read_blocks(paper["id"]), args.question)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
