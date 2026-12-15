"""生成并缓存逐篇论文的翻译术语表。"""

import json
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

if os.name == "nt":
    import msvcrt
    import time
else:
    import fcntl

from backend.shared.profile import get_profile
from .llm import call_json


def profile_terms():
    """留空时仅从本篇原文生成，显式配置的译法优先。"""
    return [{"en": en, "zh": zh, "note": "不译" if zh == en else ""}
            for en, zh in get_profile()["glossary"].items()]


PROMPTS = Path(__file__).with_name("prompts")


def object_schema(properties):
    """构造模型接口要求的严格对象 schema。"""
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


TERM_SCHEMA = object_schema({key: {"type": "string"} for key in ("en", "zh", "note")})
GLOSSARY_SCHEMA = object_schema({"terms": {"type": "array", "items": TERM_SCHEMA}})


def write_json(path, value):
    """在同一目录内原子替换，读者始终读到完整的 JSON。"""
    with TemporaryDirectory(dir=path.parent) as tmp:
        tmp_path = Path(tmp) / path.name
        tmp_path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp_path.replace(path)


@contextmanager
def paper_lock(paper_dir):
    """锁定稳定的目录，避免 JSON 原子替换后锁落在旧文件上。"""
    if os.name == "nt":
        # Windows 不能用 flock 锁目录。所有参与者锁定同一文件的第一个字节。
        with (Path(paper_dir) / ".reading.lock").open("a+b") as lock:
            lock.seek(0)
            while True:
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except PermissionError:
                    time.sleep(0.05)
            try:
                yield
            finally:
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        return
    fd = os.open(paper_dir, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def build_glossary(paper_dir, blocks, force=False) -> list[dict]:
    paper_dir = Path(paper_dir)
    path = paper_dir / "glossary.json"
    with paper_lock(paper_dir):
        if path.exists() and not force:
            return json.loads(path.read_text(encoding="utf-8"))

        text = "\n\n".join(b["en"] for b in blocks if b["kind"] in ("text", "title"))[:40000]
        terms = profile_terms()
        by_en = {t["en"].casefold(): t for t in terms}
        prompt = (PROMPTS / "glossary.md").read_text(encoding="utf-8")
        payload = {"base": terms, "text": text}
        response = call_json(prompt + "\n" + json.dumps(payload, ensure_ascii=False), GLOSSARY_SCHEMA)
        for term in response["terms"]:
            en, zh, note = (term[key].strip() for key in ("en", "zh", "note"))
            if note == "不译":
                zh = en
            if en and zh:
                by_en.setdefault(en.casefold(), {"en": en, "zh": zh, "note": note})
        result = list(by_en.values())
        write_json(path, result)
        return result
