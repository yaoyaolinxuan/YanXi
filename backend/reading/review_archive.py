"""为公开 OpenReview 归档建立本地检索索引。无需解包到磁盘。

用法：.venv/bin/python -m backend.reading.review_archive iclr.tar.bz2
归档格式见 https://github.com/qhjqhj00/iclr-openreview-reviews/releases/tag/v1.0
"""
import argparse
import json
import os
import sqlite3
import tarfile
import unicodedata
import zlib
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from . import store


class AmbiguousTitle(ValueError):
    """相同标题对应不同论坛，不能自动选择。"""


def index_path():
    return Path(os.environ.get("READING_REVIEW_INDEX", store.ROOT / "data/openreview-index.sqlite3"))


def title_key(title):
    return "".join(c for c in unicodedata.normalize("NFKC", title).casefold() if c.isalnum())


def lookup(titles, forum=None):
    """已有论坛号时只认该号；仅凭题名时拒绝不同论坛重名的结果。"""
    path = index_path()
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not forum:
            ids = set()
            for title in titles:
                key = title_key(title)
                if len(key) < 12:
                    continue
                ids.update(row[0] for row in db.execute(
                    "SELECT forum FROM papers WHERE title_key=? LIMIT 2", (key,)))
            if len(ids) > 1:
                raise AmbiguousTitle("同名论文对应多个论坛，无法确定审稿归属。")
            if not ids:
                return None
            forum = ids.pop()
        notes = []
        for payload, in db.execute("SELECT payload FROM notes WHERE forum=?", (forum,)):
            notes.extend(json.loads(zlib.decompress(payload)))
        return (forum, notes) if notes else None


def _load(db, archive):
    db.executescript("""
        PRAGMA page_size = 32768;
        CREATE TABLE papers(forum TEXT PRIMARY KEY, title_key TEXT NOT NULL);
        CREATE TABLE notes(forum TEXT NOT NULL, payload BLOB NOT NULL);
    """)
    # 同一论坛的帖子一起压缩，按批次释放内存；不需要一次解压整个会议。
    batch = defaultdict(list)
    batch_size = total = 0

    def flush():
        for forum, rows in batch.items():
            payload = zlib.compress(b"[" + b",".join(rows) + b"]")
            db.execute("INSERT INTO notes VALUES (?,?)", (forum, payload))
        batch.clear()

    fields = ("id", "forum", "replyto", "signatures", "cdate", "license", "_kind",
              "readers", "content")
    with tarfile.open(archive, "r|bz2") as source:
        for file in source:
            kind = Path(file.name).name
            if not file.isfile() or kind not in ("papers.jsonl", "reviews.jsonl"):
                continue
            with source.extractfile(file) as rows:
                for line in rows:
                    obj = json.loads(line)
                    if ("everyone" not in (obj.get("readers") or []) or obj.get("ddate")
                            or "everyone" in (obj.get("nonreaders") or [])):
                        continue
                    if kind == "papers.jsonl":
                        title = obj["content"].get("title")
                        if isinstance(title, dict):
                            title = title.get("value")
                        if title:
                            db.execute("INSERT OR IGNORE INTO papers VALUES (?,?)",
                                       (obj["id"], title_key(title)))
                    else:
                        data = {k: obj[k] for k in fields if k in obj}
                        data["content"] = {
                            k: v for k, v in obj["content"].items()
                            if not isinstance(v, dict) or (
                                "everyone" in (v.get("readers", ["everyone"]) or [])
                                and "everyone" not in (v.get("nonreaders") or []) and not v.get("delete"))
                        }
                        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
                        batch[obj["forum"]].append(payload)
                        batch_size += len(payload)
                        total += 1
                        if batch_size >= 128 * 1024 * 1024:
                            flush()
                            batch_size = 0
            flush()
            batch_size = 0
            db.commit()
            print("已索引", file.name, flush=True)
    db.executescript("""
        CREATE INDEX title_match ON papers(title_key);
        CREATE INDEX note_match ON notes(forum);
    """)
    counts = db.execute("SELECT COUNT(*) FROM papers").fetchone()[0], total
    if not all(counts):
        raise ValueError("没有找到公开论文或审稿记录，保留原索引")
    return counts


def build(archive, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as tmp:
        path = Path(tmp) / "index.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            counts = _load(db, archive)
        path.replace(destination)
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--output", type=Path, default=index_path())
    args = parser.parse_args()
    papers, notes = build(args.archive, args.output)
    print(f"已索引 {papers} 篇论文、{notes} 条公开记录。")
