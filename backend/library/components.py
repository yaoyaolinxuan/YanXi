"""Shared SQLite component library for research methods and evidence."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from urllib.parse import quote, urlencode
from uuid import uuid4

from . import component_passages, paper_store
from backend.shared.profile import get_profile
from .materials import Problem, dump


DETAILS = ("problem", "io", "formula", "procedure", "assumption", "scope", "limits", "transfer", "code_ref")
FIELDS = ("id", "name", "canonical", "tags", "paper_id", "sources", *DETAILS, "origin", "is_new", "run_id")
ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)+")
BLOCK_ID = re.compile(r"(?:reading-[a-f0-9]{64}-)?p[1-9][0-9]*-b[1-9][0-9]*")
INSERT = f"INSERT INTO components ({','.join(FIELDS)}) VALUES ({','.join('?' for _ in FIELDS)})"
SELECT = """SELECT c.*, p.short_name AS paper_name, p.title AS paper_title,
    p.arxiv_id, p.openreview_forum, p.doi
    FROM components c LEFT JOIN papers p ON p.id=c.paper_id"""


def tags():
    """Use the displayed string as the stable key for custom multilingual labels."""
    return {tag: tag for tag in (*component_passages.TAGS, *get_profile()["component_tags"])}


def connect(db):
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def initialize(db):
    with closing(connect(db)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        con.execute(f"""CREATE TABLE IF NOT EXISTS components (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            canonical TEXT NOT NULL,
            tags TEXT NOT NULL DEFAULT '[]',
            paper_id TEXT NOT NULL REFERENCES papers(id),
            sources TEXT NOT NULL DEFAULT '[]',
            {', '.join(f"{field} TEXT NOT NULL DEFAULT ''" for field in DETAILS)},
            origin TEXT NOT NULL DEFAULT 'extracted' CHECK(origin='extracted'),
            is_new INTEGER NOT NULL DEFAULT 0 CHECK(is_new=0),
            run_id TEXT CHECK(run_id IS NULL)
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS reading_extractions (
            paper_id TEXT NOT NULL REFERENCES papers(id) ON DELETE CASCADE, token TEXT NOT NULL,
            status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '', added INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(paper_id,token))""")
        con.execute("CREATE INDEX IF NOT EXISTS components_paper ON components(paper_id,canonical)")
        con.execute("""CREATE TABLE IF NOT EXISTS reading_component_sources (
            component_id TEXT PRIMARY KEY REFERENCES components(id) ON DELETE CASCADE,
            paper_id TEXT NOT NULL REFERENCES papers(id),
            document_id TEXT NOT NULL,
            page INTEGER NOT NULL CHECK(page > 0),
            excerpt TEXT NOT NULL,
            excerpt_key TEXT NOT NULL,
            source_url TEXT NOT NULL,
            UNIQUE(paper_id, document_id, page, excerpt_key)
        )""")


def _paper_url(row):
    if row["arxiv_id"]:
        return "https://arxiv.org/abs/" + quote(row["arxiv_id"], safe="/")
    if row["openreview_forum"]:
        return "https://openreview.net/forum?" + urlencode({"id": row["openreview_forum"]})
    if row["doi"]:
        return "https://doi.org/" + quote(row["doi"], safe="/")
    return ""


def _source(con, paper, block):
    row = con.execute("SELECT page,en FROM blocks WHERE paper_id=? AND id=?", (paper, block)).fetchone()
    if row is None:
        return None
    ref = {"paper_id": paper, "block_id": block, "page": row["page"]}
    if row["en"]:
        ref["excerpt"] = row["en"]
    reader_url = "/#source?" + urlencode({"paper": paper, "block": block})
    return dict(ref, reader_url=reader_url)


def _component(row):
    data = {key: row[key] for key in FIELDS}
    data.update(tags=json.loads(data["tags"]), sources=json.loads(data["sources"]), is_new=bool(data["is_new"]))
    return data


def _card(con, row, data):
    refs = [_source(con, data["paper_id"], block) for block in data["sources"]]
    provenance = data["origin"]
    if provenance == "extracted":
        reading = con.execute("""SELECT paper_id,document_id,page,excerpt,source_url
            FROM reading_component_sources WHERE component_id=?""", (data["id"],)).fetchone()
        if reading is not None:
            provenance = "reading"
            reader_url = "/#source?" + urlencode({"paper": reading["paper_id"], "page": reading["page"],
                                                    "display": "text", "component": data["id"]})
            refs.append(dict(reading, kind="reading_excerpt", reader_url=reader_url))
    return dict(data, provenance=provenance, paper_name=row["paper_name"], paper_title=row["paper_title"],
                paper_url=_paper_url(row),
                source_refs=[ref for ref in refs if ref],
                report_url=None)


def search(db, query="", tag="", paper_id="", new_only=False):
    terms = component_passages.fold(query).casefold().split()
    sql = SELECT + " WHERE (?='' OR c.paper_id=?) AND (?=0 OR c.is_new=1)"
    sql += " ORDER BY c.is_new DESC, c.id"
    result = []
    with closing(connect(db)) as con:
        for row in con.execute(sql, (paper_id, paper_id, bool(new_only))):
            data = _component(row)
            if tag and tag not in data["tags"]:
                continue
            text_fields = ("id", "name", "canonical", "paper_id", *DETAILS)
            words = [row["paper_name"] or "", row["paper_title"] or "", *data["tags"]]
            words.extend(data[field] for field in text_fields)
            card = _card(con, row, data)
            words.extend(ref["excerpt"] for ref in card["source_refs"] if ref.get("excerpt"))
            haystack = component_passages.fold(" ".join(words)).casefold()
            if all(term in haystack for term in terms):
                result.append(card)
    return result


def _get(con, component_id):
    row = con.execute(SELECT + " WHERE c.id=?", (component_id,)).fetchone()
    if row is None:
        raise Problem(404, "component_not_found", "找不到组件。")
    return _card(con, row, _component(row))


def get(db, component_id):
    with closing(connect(db)) as con:
        return _get(con, component_id)


def _validate(con, data):
    for field in ("name", "canonical", "paper_id", *DETAILS):
        value = data.get(field, "")
        if not isinstance(value, str) or (field not in DETAILS and not value.strip()):
            raise Problem(422, "invalid_component", f"请检查组件字段 {field}。")
        data[field] = value.strip()
    if not con.execute("SELECT 1 FROM papers WHERE id=?", (data["paper_id"],)).fetchone():
        raise Problem(404, "paper_not_found", "组件的来源论文尚未入库。")

    labels = data.get("tags", [])
    if (not isinstance(labels, list) or len(labels) > 80 or
            not all(isinstance(tag, str) and tag.strip() and len(tag) <= 80 and tag.isprintable()
                    for tag in labels)):
        raise Problem(422, "invalid_tags", "组件标签应为非空文字列表，每项最多 80 个字符。")
    data["tags"] = list(dict.fromkeys(tag.strip() for tag in labels))
    sources = data.get("sources", [])
    if not isinstance(sources, list) or not all(isinstance(b, str) and BLOCK_ID.fullmatch(b) for b in sources):
        raise Problem(422, "invalid_sources", "来源使用原文块 ID 列表，例如 p3-b2。")
    if any(_source(con, data["paper_id"], block) is None for block in sources):
        raise Problem(404, "block_not_found", "组件的来源块尚未入库。")
    data["sources"] = list(dict.fromkeys(sources))

    if data.setdefault("origin", "extracted") != "extracted":
        raise Problem(422, "invalid_origin", "组件应来自原文提取或阅读摘选。")
    if data.setdefault("is_new", False) is not False or data.setdefault("run_id", None) is not None:
        raise Problem(422, "invalid_component", "组件请关联原文出处。")


def _write(db, component_id, payload, require_existing=False):
    if (not isinstance(component_id, str) or len(component_id) > 128 or not ID.fullmatch(component_id)
            or not isinstance(payload, dict) or payload.get("id", component_id) != component_id):
        raise Problem(422, "invalid_component", "组件 ID 使用小写论文简称和组件短名。")
    with closing(connect(db)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT * FROM components WHERE id=?", (component_id,)).fetchone()
        if row is None and require_existing:
            raise Problem(404, "component_not_found", "找不到组件。")
        data = _component(row) if row else dict(id=component_id)
        if row is not None and con.execute(
                "SELECT 1 FROM reading_component_sources WHERE component_id=?", (component_id,)).fetchone():
            for field in ("paper_id", "sources", "origin", "is_new", "run_id"):
                if field in payload and payload[field] != data[field]:
                    raise Problem(409, "reading_source_locked", "阅读组件的论文和原文出处已固定。")
        data.update(payload)
        _validate(con, data)
        values = tuple(dump(data[key]) if key in ("tags", "sources") else data[key] for key in FIELDS)
        changed = ",".join(f"{key}=excluded.{key}" for key in FIELDS if key != "id")
        con.execute(INSERT + " ON CONFLICT(id) DO UPDATE SET " + changed, values)
        return (200 if row else 201), _get(con, component_id)


def save(db, payload):
    """Upsert a stable component ID, preserving fields omitted from a retry."""
    return _write(db, payload.get("id") if isinstance(payload, dict) else None, payload)


def update(db, component_id, payload):
    return _write(db, component_id, payload, require_existing=True)[1]


def _document_page(document, page):
    if type(page) is not int or not 1 <= page <= document["page_count"]:
        raise Problem(422, "invalid_page", "请选择原件范围内的 PDF 页码。")
    return document["pages"][page - 1]


def suggestions(db, paper_id, page=None):
    """Find reusable passages in the original, leaving the library unchanged."""
    document = paper_store.fulltext(db, paper_id)
    if page is not None:
        _document_page(document, page)
    return {"paper_id": paper_id, "document_id": document["document_id"], "page": page,
            "candidates": component_passages.suggest(document, page, get_profile()["component_tags"])}


def _reading_text(data, field, limit):
    text = data.get(field)
    if not isinstance(text, str) or not text.strip() or len(text) > limit:
        raise Problem(422, "invalid_component", f"请检查组件字段 {field}（限 {limit} 字符）。")
    return text.strip()


def _changed_document():
    return Problem(409, "reading_document_changed", "论文原件已更新，请在当前原件中重新选择原文。")


def collect_reading(db, paper_id, data):
    """Save a confirmed, verifiable reading passage once per PDF page and excerpt."""
    if not isinstance(data, dict):
        raise Problem(422, "invalid_component", "请提供阅读组件与原文选段。")
    name = _reading_text(data, "name", 120)
    procedure = _reading_text(data, "procedure", 2000)
    excerpt = _reading_text(data, "excerpt", 4000)
    document_id = data.get("document_id")
    if not isinstance(document_id, str) or not paper_store.SHA256.fullmatch(document_id):
        raise Problem(422, "invalid_document", "请提供当前阅读原件的编号。")
    document = paper_store.fulltext(db, paper_id)
    if document_id != document["document_id"]:
        raise _changed_document()
    page = _document_page(document, data.get("page"))
    normalized = component_passages.fold(excerpt)
    if sum(not char.isspace() for char in normalized) < 12:
        raise Problem(422, "excerpt_too_short", "请选择至少 12 个非空白字符的连续原文。")
    original = component_passages.match_excerpt(page["text"], normalized)
    if original is None:
        raise Problem(422, "excerpt_not_found", "在指定 PDF 页中找不到这段连续原文。")
    excerpt_key = hashlib.sha256(normalized.encode()).hexdigest()
    component_id = "reading-" + uuid4().hex
    item = dict(id=component_id, name=name, canonical=name, paper_id=paper_id,
                procedure=procedure, tags=data.get("tags", []))

    with closing(connect(db)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        _validate(con, item)
        current = con.execute("SELECT document_id FROM paper_fulltext WHERE paper_id=?", (paper_id,)).fetchone()
        if current is None or current["document_id"] != document_id:
            raise _changed_document()
        prior = con.execute("""SELECT component_id FROM reading_component_sources
            WHERE paper_id=? AND document_id=? AND page=? AND excerpt_key=?""",
            (paper_id, document_id, page["page"], excerpt_key)).fetchone()
        if prior:
            return 200, _get(con, prior["component_id"])
        values = tuple(dump(item[key]) if key in ("tags", "sources") else item[key] for key in FIELDS)
        con.execute(INSERT, values)
        con.execute("""INSERT INTO reading_component_sources
            (component_id,paper_id,document_id,page,excerpt,excerpt_key,source_url) VALUES (?,?,?,?,?,?,?)""",
            (component_id, paper_id, document_id, page["page"], original, excerpt_key, page["source_url"]))
        return 201, _get(con, component_id)


def delete(db, component_id):
    with closing(connect(db)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        if not con.execute("DELETE FROM components WHERE id=?", (component_id,)).rowcount:
            raise Problem(404, "component_not_found", "找不到组件。")
    return {"id": component_id}
