"""Store independent writing projects, including their original material snapshots."""

import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from uuid import uuid4

from . import bibliography
from .materials import Problem


SUMMARY = "id, title, venue, revision, created_at, updated_at, word_count, preview, experiment_ids, paper_ids"
EDITABLE = {"title", "venue", "blocks", "experiment_ids", "paper_ids"}
WORD = re.compile(r"[\u3400-\u9fff]|[^\W_\u3400-\u9fff]+")


def initialize(db):
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        con.execute("""CREATE TABLE IF NOT EXISTS drafts (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            venue TEXT NOT NULL,
            blocks TEXT NOT NULL,
            experiment_ids TEXT NOT NULL,
            paper_ids TEXT NOT NULL DEFAULT '[]',
            revision INTEGER NOT NULL CHECK (revision > 0),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            word_count INTEGER NOT NULL,
            preview TEXT NOT NULL
        )""")
        if "paper_ids" not in {row[1] for row in con.execute("PRAGMA table_info(drafts)")}:
            con.execute("ALTER TABLE drafts ADD COLUMN paper_ids TEXT NOT NULL DEFAULT '[]'")
        # A null id remembers a deliberate deletion even if the browser retries
        # migration after losing its local marker. Never retain the deleted text.
        con.execute("""CREATE TABLE IF NOT EXISTS draft_migrations (
            legacy_key TEXT PRIMARY KEY,
            draft_id TEXT REFERENCES drafts(id) ON DELETE SET NULL
        )""")


def _require(valid, message):
    if not valid:
        raise Problem(422, "invalid_draft", message)


def _json(value):
    try:
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        raw.encode("utf-8")
        return raw
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise Problem(422, "invalid_draft", "草稿含无效字符或非有限数值，无法保存。") from None


def _text(value, limit=None):
    return isinstance(value, str) and (limit is None or len(value) <= limit)


def _identifier(value):
    return _text(value, 512) and value.strip() and "\0" not in value


def _data_block(block):
    """Validate the fields used by the editor, without rebuilding the block."""
    kind = block.get("kind")
    if kind == "heading":
        _require(type(block.get("level")) is int and 1 <= block["level"] <= 3
                 and _text(block.get("title"), 500) and _text(block.get("hint", "")),
                 "章节需有标题和一至三级的层级，标题最多 500 字。")
        source = block.get("source", {})
        _require(isinstance(source, dict) and isinstance(source.get("sources", []), list),
                 "章节出处格式不正确。")
        for ref in [source, *source.get("sources", [])]:
            _require(isinstance(ref, dict) and all(_text(ref.get(key, "")) for key in
                     ("paper_id", "block_id", "url", "original_title", "reader_url", "source_url"))
                     and ("page" not in ref or type(ref["page"]) is int and ref["page"] > 0),
                     "章节出处或页码不正确。")
        return block["title"]
    if kind == "formula":
        bibliography.validate_formula(block)
        return ""
    if kind == "citation":
        bibliography.validate_citation(block)
        return ""
    if kind in ("experiment_table", "experiment_note"):
        _require(_identifier(block.get("experiment_id")) and _text(block.get("name"))
                 and type(block.get("version")) is int and block["version"] > 0, "实验引用缺少名称、编号或版本。")
        if kind == "experiment_note":
            _require(_text(block.get("text")), "实验说明应为文本。")
            return block["text"]
        columns, cells = block.get("columns"), block.get("cells")
        _require(isinstance(columns, list) and columns and all(map(_text, columns))
                 and isinstance(cells, list) and all(isinstance(row, list) and len(row) == len(columns)
                                                     and all(map(_text, row)) for row in cells), "实验表格的列和数据不匹配。")
        return ""

    card = block.get("card")
    _require(isinstance(card, dict), "素材块缺少原始卡片。")
    if "sources" in card:
        _require(isinstance(card["sources"], list) and all(isinstance(ref, dict) for ref in card["sources"]),
                 "素材的来源格式不正确。")
    if kind in ("chart", "figure_layout"):
        _require(isinstance(block.get("spec"), dict) and isinstance(block.get("edits", {}), dict), "图形设置不完整。")
        if kind == "chart":
            _require(_text(block.get("svg")), "花瓣图缺少已保存的图形。")
        else:
            _require(isinstance(card.get("template"), dict) and _text(card["template"].get("svg_url")),
                     "图版式缺少原图地址。")
        return ""

    content = block.get("content")
    _require(isinstance(content, dict), "素材块缺少内容。")
    if kind in ("outline", "paper_outline"):
        steps = content.get("steps")
        _require(isinstance(steps, list) and all(isinstance(s, dict) and _text(s.get("heading"))
                                                 and _text(s.get("prompt")) for s in steps), "提纲章节格式不正确。")
        return " ".join(s["heading"] + " " + s["prompt"] for s in steps)
    if kind == "experiment_idea":  # Keep the discontinued editor readable in old drafts.
        _require(all(isinstance(content.get(k), list) for k in ("comparisons", "controls", "metrics"))
                 and all(isinstance(item, dict) for item in content["comparisons"]), "旧实验块格式不正确。")
        return " ".join(v for v in (content.get("question"), content.get("results")) if _text(v))
    _require(kind == "reference" and _text(content.get("text")), "无法识别素材块。")
    return content["text"]


def _summarize(blocks):
    # Text on both sides of each object is essential to caret and deletion logic.
    _require(isinstance(blocks, list) and len(blocks) % 2 == 1, "草稿应以正文段落开始和结束。")
    count, preview = 0, ""
    for index, block in enumerate(blocks):
        _require(isinstance(block, dict), "正文块格式不正确。")
        if index % 2:
            text = _data_block(block)
        else:
            _require(block.get("kind") == "text" and _text(block.get("text")), "素材之间需要正文段落。")
            text = block["text"]
        count += sum(1 for _ in WORD.finditer(text))
        if len(preview) < 120:
            preview = (preview + " " + " ".join(text[:500].split())).strip()[:120]
    return count, preview


def _validate(data, allowed):
    _require(isinstance(data, dict) and data.keys() <= allowed, "含有不能修改的草稿字段。")
    _require(_text(data.get("title", ""), 180) and _text(data.get("venue", ""), 100),
             "草稿标题最多 180 字，目标会议最多 100 字。")
    for field, label in [("experiment_ids", "实验"), ("paper_ids", "论文")]:
        ids = data.get(field, [])
        _require(isinstance(ids, list) and all(map(_identifier, ids)), f"关联{label}需要非空的编号。")
    if "legacy_key" in data:
        _require(_identifier(data["legacy_key"]), "旧草稿的迁移标识无效。")
    _json(data)


def _decode(row):
    item = dict(row)
    for key in ("experiment_ids", "paper_ids", "blocks"):
        if key in item:
            item[key] = json.loads(item[key])
    return item


def _read(con, identifier):
    row = con.execute("SELECT * FROM drafts WHERE id=?", (identifier,)).fetchone()
    if row is None:
        raise Problem(404, "draft_not_found", "找不到这份草稿，可能已被删除。")
    return _decode(row)


def _save(con, data, current=None):
    blocks = data.get("blocks", [{"kind": "text", "text": ""}])
    count, preview = _summarize(blocks)
    now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    experiments = list(dict.fromkeys(data.get("experiment_ids", [])))
    values = (data.get("title", ""), data.get("venue", ""), _json(blocks),
              _json(experiments), _json(data.get("paper_ids", [])), count, preview, now)
    if current is None:
        identifier = uuid4().hex
        con.execute("""INSERT INTO drafts
            (title, venue, blocks, experiment_ids, paper_ids, word_count, preview, updated_at, created_at, id, revision)
            VALUES (?,?,?,?,?,?,?,?,?,?,1)""", (*values, now, identifier))
        if "legacy_key" in data:
            con.execute("INSERT INTO draft_migrations(legacy_key, draft_id) VALUES (?,?)",
                        (data["legacy_key"], identifier))
    else:
        identifier = current["id"]
        con.execute("""UPDATE drafts SET title=?, venue=?, blocks=?, experiment_ids=?, paper_ids=?, word_count=?,
                       preview=?, updated_at=?, revision=revision+1 WHERE id=?""", (*values, identifier))
    return _read(con, identifier)


def route(db, method, rest, params, data):
    with closing(sqlite3.connect(db, timeout=10)) as con, con:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        if method == "GET":
            if not rest:
                search = params.get("q", "").strip().casefold()
                rows = con.execute(f"SELECT {SUMMARY} FROM drafts ORDER BY updated_at DESC, rowid DESC")
                return 200, [_decode(row) for row in rows if not search or
                             any(search in row[key].casefold() for key in ("title", "venue", "preview"))]
            if len(rest) == 1:
                return 200, _read(con, rest[0])

        # Serialize read/check/write, including concurrent imports of the same legacy key.
        con.execute("BEGIN IMMEDIATE")
        if method == "POST" and not rest:
            _validate(data, EDITABLE | {"legacy_key"})
            if "legacy_key" in data:
                hit = con.execute("SELECT draft_id FROM draft_migrations WHERE legacy_key=?",
                                  (data["legacy_key"],)).fetchone()
                if hit is not None:
                    if hit["draft_id"] is None:
                        raise Problem(410, "legacy_draft_deleted", "已迁移的旧草稿已被删除，不会再次导入。")
                    return 200, _read(con, hit["draft_id"])
            return 201, _save(con, data)
        if method == "POST" and len(rest) == 2 and rest[1] == "duplicate":
            _validate(data, {"title"})
            original = _read(con, rest[0])
            suffix = " · 副本"
            title = (original["title"].strip() or "未命名草稿")[:180-len(suffix)] + suffix
            return 201, _save(con, dict(original, title=data.get("title", title)))
        if method in ("PATCH", "DELETE") and len(rest) == 1:
            current = _read(con, rest[0])
            revision = data.get("revision")
            if method == "DELETE":
                revision = params.get("revision", revision)
                if isinstance(revision, str) and re.fullmatch(r"[1-9][0-9]{0,18}", revision):
                    revision = int(revision)
            _require(type(revision) is int and revision > 0, "请提供有效的草稿版本号。")
            if current["revision"] != revision:
                raise Problem(409, "draft_conflict", "草稿已在其他窗口更新，请先保留本次修改或重新加载。")
            if method == "DELETE":
                con.execute("DELETE FROM drafts WHERE id=?", (rest[0],))
                return 200, {"id": rest[0], "deleted": True}
            _validate(data, EDITABLE | {"revision"})
            _require(EDITABLE.intersection(data), "请选择要更新的草稿内容。")
            return 200, _save(con, {**current, **data}, current)
        raise Problem(404, "not_found", "草稿接口不存在。")
