"""基于论文原文回答侧边栏问题，清理无效引用。"""

import argparse
import hashlib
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


def _standalone_model():
    return os.environ.get("READING_QA_MODEL") or ("deepseek-v4-pro" if llm.deepseek_key() else "gpt-6.2-sol")


def cache_key(blocks, question):
    digest = hashlib.sha256(block_text(blocks).encode("utf-8")).hexdigest()
    return digest + "\n" + " ".join(question.split())


def _answer(blocks, question, *, model=None):
    prompt = (PROMPTS / "qa.md").read_text(encoding="utf-8")
    prompt += "\n论文块\n" + block_text(blocks) + "\n读者问题\n" + question
    if store.team is not None:
        response = call_json(prompt, SCHEMA)
    else:
        model = model or _standalone_model()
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
    """按阅读模型、原文和问题缓存，迟到的回答只属于提问时的原文。"""
    revision = None
    if store.team is not None:
        if store.team.models is None:
            raise llm.LLMError("Codex 模型未就绪，请打开模型设置检查登录状态。", 503)
        settings = store.team.models.settings()
        model = settings["effective"]["reading"]
        revision = settings["revision"]
    else:
        model = _standalone_model()
    from .pipeline import _JOB_LOCK
    current = getattr(store.team, "current_document", None)
    changed = "论文版本已更新，请重新打开精读后提问"
    # Serialize the snapshot and cache write with PDF replacement, but never block on the model.
    with _JOB_LOCK:
        token = current(paper_id) if current else None
        if current and not token:
            raise llm.LLMError(changed, 409)
        try:
            blocks = store.get_blocks(paper_id)
        except (LookupError, FileNotFoundError, OperationalError):
            blocks = None
        blocks = blocks or read_blocks(paper_id)
        key = cache_key(blocks, question)
        cache = paper_dir(paper_id) / store.qa_cache_filename()
        if cache.is_file():
            hit = json.loads(cache.read_text(encoding="utf-8")).get(model, {}).get(key)
            if hit:
                return hit
    result = _answer(blocks, question, model=model)
    # A concurrent settings change can alter the model selected by the shared runner.
    if current and current(paper_id) != token:
        raise llm.LLMError(changed, 409)
    if revision is not None and store.team.models.settings()["revision"] != revision:
        return result
    if result["sources"] and cache.parent.is_dir():
        with paper_lock(cache.parent), _JOB_LOCK:
            if current and current(paper_id) != token:
                raise llm.LLMError(changed, 409)
            saved = json.loads(cache.read_text(encoding="utf-8")) if cache.is_file() else {}
            saved.setdefault(model, {})[key] = result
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
