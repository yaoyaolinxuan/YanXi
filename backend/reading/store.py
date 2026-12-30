"""独立阅读数据库和统一工作台的阅读缓存。"""

import argparse
import csv
import hashlib
import json
import os
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Literal, get_args

PROJECT = Path(__file__).resolve().parents[2]
SEED = PROJECT / "data/reading-seed.csv"

# 独立阅读服务使用单独的数据目录。
_DEFAULT_ROOT = PROJECT / "data/reading" if (PROJECT / "backend/library").is_dir() else PROJECT
ROOT = Path(os.environ.get("READING_DEMO_ROOT", _DEFAULT_ROOT)).resolve()
if ROOT == PROJECT and _DEFAULT_ROOT != PROJECT:
    raise RuntimeError("独立阅读服务的数据目录不能指向团队仓库根目录。")
team = None
Status = Literal["unread", "to_read", "skimmed", "deep_read"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS papers (
    id TEXT PRIMARY KEY NOT NULL, short_name TEXT, title TEXT NOT NULL, year INTEGER,
    venue TEXT, arxiv_id TEXT, doi TEXT,
    status TEXT NOT NULL DEFAULT 'to_read' CHECK (status IN ('unread','to_read','skimmed','deep_read')),
    is_classic INTEGER NOT NULL DEFAULT 0, openreview_forum TEXT
);
CREATE TABLE IF NOT EXISTS blocks (
    id TEXT NOT NULL, paper_id TEXT NOT NULL REFERENCES papers(id), page INTEGER NOT NULL,
    bbox TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('text','figure','table','equation','title')),
    img TEXT NOT NULL, en TEXT NOT NULL, zh TEXT NOT NULL, notes TEXT NOT NULL,
    PRIMARY KEY (paper_id, id)
);
CREATE TABLE IF NOT EXISTS summaries (
    paper_id TEXT PRIMARY KEY NOT NULL REFERENCES papers(id), items TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS components (
    id TEXT PRIMARY KEY NOT NULL, name TEXT, canonical TEXT, tags TEXT NOT NULL DEFAULT '[]',
    paper_id TEXT NOT NULL REFERENCES papers(id), sources TEXT NOT NULL DEFAULT '[]',
    problem TEXT, io TEXT, formula TEXT, procedure TEXT, assumption TEXT, scope TEXT,
    limits TEXT, transfer TEXT, code_ref TEXT,
    origin TEXT CHECK (origin IN ('extracted','reproduced','combined')),
    is_new INTEGER NOT NULL DEFAULT 0, run_id TEXT
);
CREATE TABLE IF NOT EXISTS materials (
    id INTEGER PRIMARY KEY, paper_id TEXT NOT NULL REFERENCES papers(id), block_id TEXT NOT NULL,
    img TEXT NOT NULL, tags TEXT NOT NULL, note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews (
    paper_id TEXT PRIMARY KEY NOT NULL REFERENCES papers(id), forum_url TEXT,
    reviews TEXT NOT NULL DEFAULT '[]', meta TEXT, decision TEXT
);
"""
PAPER_FIELDS = "id short_name title year venue arxiv_id doi status is_classic openreview_forum".split()
COMPONENT_FIELDS = (
    "id name canonical tags paper_id sources problem io formula procedure assumption "
    "scope limits transfer code_ref origin is_new run_id"
).split()
JSON_FIELDS = {"tags", "sources", "items", "notes", "bbox", "reviews"}


@contextmanager
def _connection():
    path = ROOT / "data/app.db" if team else Path(os.environ.get("APP_DB", ROOT / "data/app.db"))
    if path.resolve() == (PROJECT / "data/research.sqlite3").resolve():
        raise RuntimeError("独立阅读服务不能直接使用团队数据库，请检查 APP_DB。")
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    try:
        db.row_factory = sqlite3.Row
        # 即使拷贝或改名也不能用 A 的临时表结构操作 B 的数据。
        if db.execute("SELECT 1 FROM pragma_table_info('papers') WHERE name='openalex_id'").fetchone():
            raise RuntimeError("检测到团队数据库，请把 APP_DB 指向独立阅读库。")
        db.execute("PRAGMA foreign_keys = ON")
        with db:
            yield db
    finally:
        db.close()


def paper_folder(paper_id):
    """保留简单 ID 的目录兼容性，含路径字符的 DOI 等只使用摘要。"""
    if not paper_id or "\0" in paper_id or paper_id in (".", ".."):
        raise ValueError("无效的论文 ID")
    if re.fullmatch(r"(?:local|arxiv|seed|openreview):[a-zA-Z0-9_.-]{1,150}", paper_id):
        return paper_id.replace(":", "-")
    return "paper-" + hashlib.sha256(paper_id.encode()).hexdigest()


def init_db():
    with _connection() as db:
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        schema = db.execute("SELECT sql FROM sqlite_master WHERE name='papers'").fetchone()[0]
        fields = {row["name"] for row in db.execute("PRAGMA table_info(papers)")}
        if team:
            # Never create a second source of truth. Drop only the obsolete
            # cache field, retaining papers as FK targets for reader artifacts.
            if "status" in fields:
                db.execute("ALTER TABLE papers DROP COLUMN status")
        elif "status" not in fields:
            raise RuntimeError("此缓存属于联合工作台，请通过统一入口启动。")
        elif "reread" in schema.lower():
            db.execute("""ALTER TABLE papers ADD COLUMN next_status TEXT NOT NULL DEFAULT 'to_read'
                          CHECK (next_status IN ('unread','to_read','skimmed','deep_read'))""")
            db.execute("UPDATE papers SET next_status=status WHERE status!='reread'")
            db.execute("ALTER TABLE papers DROP COLUMN status")
            db.execute("ALTER TABLE papers RENAME COLUMN next_status TO status")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise sqlite3.IntegrityError("阅读缓存关联记录异常，已取消阅读状态升级。")


def qa_cache_filename():
    return "qa_codex_cache.json" if team is not None else "qa_cache.json"


def _json(value):
    return json.dumps(value, ensure_ascii=False)


def _record(row):
    if row is None:
        return None
    result = dict(row)
    for field in JSON_FIELDS.intersection(result):
        result[field] = json.loads(result[field])
    for field in {"is_classic", "is_new"}.intersection(result):
        result[field] = bool(result[field])
    return result


def _upsert(db, table, fields, record):
    # 列名取自契约白名单；缺省的列保留原值。状态只在首次建档时取初值。
    columns = [field for field in fields if field in record and not (team and table == "papers" and field == "status")]
    values = [_json(record[k]) if k in JSON_FIELDS else record[k] for k in columns]
    updates = [f"{k}=excluded.{k}" for k in columns if k not in {"id", "status"}]
    db.execute(
        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)}) "
        f"ON CONFLICT(id) DO UPDATE SET {', '.join(updates)}", values,
    )


def upsert_paper(paper):
    with _connection() as db:
        _upsert(db, "papers", PAPER_FIELDS, paper)


def get_paper(paper_id):
    if team:
        return team.paper(paper_id)
    with _connection() as db:
        return _record(db.execute("SELECT * FROM papers WHERE id=?", (paper_id,)).fetchone())


def list_papers():
    if team:
        return team.papers()
    with _connection() as db:
        rows = db.execute("""
            SELECT p.id, p.short_name, p.title, p.venue, p.year, p.status, count(b.id) AS block_count
            FROM papers p LEFT JOIN blocks b ON b.paper_id=p.id
            GROUP BY p.id ORDER BY p.short_name COLLATE NOCASE, p.id
        """)
        return [dict(row) for row in rows]


def review_candidates():
    """批量取出匹配审稿所需的题名、论坛号和已保存的结果，不加载整篇论文。"""
    with _connection() as db:
        rows = db.execute("""
            SELECT p.id, p.title, p.venue, p.openreview_forum,
                   (SELECT en FROM blocks WHERE paper_id=p.id AND page=1 AND kind='title'
                    ORDER BY CAST(substr(id, instr(id, '-b') + 2) AS INTEGER) LIMIT 1) AS first_title
            FROM papers p
        """)
        papers = [dict(row) for row in rows]
        saved = {row["paper_id"]: _record(row) for row in db.execute("SELECT * FROM reviews")}
        return (team.review_catalog(papers) if team else papers), saved


def replace_blocks(paper_id, blocks):
    with _connection() as db:
        db.execute("DELETE FROM blocks WHERE paper_id=?", (paper_id,))
        for block in blocks:
            if block["paper_id"] != paper_id:
                raise ValueError("块不属于这篇论文")
            match = re.fullmatch(r"p([1-9][0-9]*)-b[1-9][0-9]*", block["id"])
            if not match or int(match[1]) != block["page"]:
                raise ValueError("块 ID 与页码不符")
            db.execute("""
                INSERT INTO blocks (id, paper_id, page, bbox, kind, img, en, zh, notes)
                VALUES (:id, :paper_id, :page, :bbox, :kind, :img, :en, :zh, :notes)
            """, {**block, "bbox": _json(block["bbox"]), "notes": _json(block["notes"])})
        if team:
            team.publish_blocks(db, paper_id, blocks)


def get_blocks(paper_id, *, shared_ids=False):
    with _connection() as db:
        if team and shared_ids:
            rows = db.execute("""
                SELECT b.*, s.shared_id FROM blocks b LEFT JOIN reading_shared_ids s
                ON b.paper_id=s.paper_id AND b.id=s.local_id WHERE b.paper_id=?
                ORDER BY page, CAST(substr(b.id, instr(b.id, '-b') + 2) AS INTEGER)
            """, (paper_id,))
            return [_record(row) for row in rows]
        rows = db.execute("""
            SELECT * FROM blocks WHERE paper_id=?
            ORDER BY page, CAST(substr(id, instr(id, '-b') + 2) AS INTEGER)
        """, (paper_id,))
        return [_record(row) for row in rows]


def stage_inputs(paper_ids):
    """Read the same committed blocks and summaries as paper_detail in batches."""
    ids = list(paper_ids)
    blocks, saved = {}, {}
    with _connection() as db:
        db.execute("BEGIN")
        for start in range(0, len(ids), 500):
            batch = ids[start:start + 500]
            placeholders = ",".join("?" for _ in batch)
            for row in db.execute(f"SELECT * FROM summaries WHERE paper_id IN ({placeholders})", batch):
                saved[row["paper_id"]] = _record(row)
            for row in db.execute(f"""
                SELECT id, paper_id, page, bbox, kind, en, zh, notes FROM blocks
                WHERE paper_id IN ({placeholders})
                ORDER BY paper_id, page, CAST(substr(id, instr(id, '-b') + 2) AS INTEGER)
            """, batch):
                blocks.setdefault(row["paper_id"], []).append(_record(row))
    return blocks, saved


def set_summary(paper_id, summary):
    if summary["paper_id"] != paper_id:
        raise ValueError("摘要不属于这篇论文")
    with _connection() as db:
        db.execute("""
            INSERT INTO summaries (paper_id, items) VALUES (?, ?)
            ON CONFLICT(paper_id) DO UPDATE SET items=excluded.items
        """, (paper_id, _json(summary["items"])))


def get_summary(paper_id):
    with _connection() as db:
        return _record(db.execute("SELECT * FROM summaries WHERE paper_id=?", (paper_id,)).fetchone())


def save_review(db, paper_id, review):
    if review["paper_id"] != paper_id:
        raise ValueError("审稿意见不属于这篇论文")
    db.execute("""
        INSERT INTO reviews (paper_id, forum_url, reviews, meta, decision) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(paper_id) DO UPDATE SET forum_url=excluded.forum_url,
            reviews=excluded.reviews, meta=excluded.meta, decision=excluded.decision
    """, (paper_id, review.get("forum_url"), _json(review["reviews"]),
          review.get("meta"), review.get("decision")))


def set_review(paper_id, review):
    with _connection() as db:
        save_review(db, paper_id, review)


def get_review(paper_id):
    with _connection() as db:
        return _record(db.execute("SELECT * FROM reviews WHERE paper_id=?", (paper_id,)).fetchone())


def upsert_components(components):
    with _connection() as db:
        for component in components:
            _upsert(db, "components", COMPONENT_FIELDS, component)


def list_components(paper_id=None):
    if team:
        return team.components.search(team.db_path, paper_id=paper_id or "")
    with _connection() as db:
        if paper_id is None:
            rows = db.execute("SELECT * FROM components ORDER BY id")
        else:
            rows = db.execute("SELECT * FROM components WHERE paper_id=? ORDER BY id", (paper_id,))
        return [_record(row) for row in rows]


def add_material(paper_id, block_id, tags, note):
    if team:
        return team.collect(paper_id, block_id, tags, note)
    # 存入时对同一篇论文取图，整篇重新导入后也保留已收藏的素材记录。
    with _connection() as db:
        row = db.execute("""
            INSERT INTO materials (paper_id, block_id, img, tags, note)
            SELECT paper_id, id, img, ?, ? FROM blocks WHERE paper_id=? AND id=?
            RETURNING *
        """, (_json(tags), note, paper_id, block_id)).fetchone()
        return _record(row)


def list_materials(paper_id=None):
    with _connection() as db:
        if paper_id is None:
            rows = db.execute("SELECT * FROM materials ORDER BY id")
        else:
            rows = db.execute("SELECT * FROM materials WHERE paper_id=? ORDER BY id", (paper_id,))
        return [_record(row) for row in rows]


def set_status(paper_id, status):
    if status not in get_args(Status):
        raise ValueError("无效的阅读状态")
    if team:
        return team.set_status(paper_id, status)
    with _connection() as db:
        row = db.execute("UPDATE papers SET status=? WHERE id=? RETURNING *", (status, paper_id)).fetchone()
        return _record(row)


def import_seed(csv_path=None):
    csv_path = csv_path or SEED
    with Path(csv_path).open(encoding="utf-8-sig", newline="") as source, _connection() as db:
        for row in csv.DictReader(source):
            year = re.search(r"\b\d{4}\b", row["venue"])
            paper = {
                "id": row["paper_id"], "short_name": row["short_name"], "title": row["title"],
                "venue": row["venue"], "year": int(year[0]) if year else None,
                "arxiv_id": row["arxiv_id"] or None, "openreview_forum": row["openreview_id"] or None,
                "status": "to_read" if row["status"] == "reread" else row["status"],
                "is_classic": row["is_classic"].lower() == "true",
            }
            if not paper["openreview_forum"]:
                del paper["openreview_forum"]  # 保留自动匹配的论坛编号。
            _upsert(db, "papers", PAPER_FIELDS, paper)


def import_blocks_json(paper_id, path):
    blocks = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(blocks, list):
        raise ValueError("blocks.json 应为块数组")
    replace_blocks(paper_id, blocks)


def main():
    parser = argparse.ArgumentParser(description="导入阅读工作台数据")
    commands = parser.add_subparsers(dest="command", required=True)
    seed = commands.add_parser("import-seed", help="导入种子论文")
    seed.add_argument("csv_path", nargs="?", default=SEED)
    blocks = commands.add_parser("import-blocks", help="整篇替换论文块")
    blocks.add_argument("paper_id")
    blocks.add_argument("path")
    args = parser.parse_args()
    init_db()
    if args.command == "import-seed":
        import_seed(args.csv_path)
    else:
        import_blocks_json(args.paper_id, args.path)


if __name__ == "__main__":
    main()
