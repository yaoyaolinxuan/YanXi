"""SQLite storage for reading selections and reusable writing templates."""
import json
import re
import sqlite3
from contextlib import closing
from urllib.parse import quote
from uuid import uuid4

from .init_catalog import init_catalog
from . import figure_library, paper_store
from .paper_structure import build_structure


TYPES = ("figure_layout", "outline", "paper_outline", "source_clip")


class Problem(ValueError):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


def dump(value):
    return json.dumps(value, ensure_ascii=False)


def source_ref(block):
    keys = ("paper_id", "paper_name", "block_id", "page", "title", "section_title", "source_url", "image_url", "figure")
    ref = {key: block[key] for key in keys if key in block}
    if block.get("kind") in ("section_heading", "intro_paragraph") and block.get("reader_url"):
        details = ("kind", "reader_url", "excerpt", "page_end", "evidence_page", "evidence_reader_url", "evidence_source_url")
        ref.update({key: block[key] for key in details if key in block})
        return ref
    locator, value = "block", block["block_id"]
    if block.get("kind") == "section_heading":
        locator = "section"
        ref["kind"] = block["kind"]
    elif block.get("kind") == "paper_page":
        locator, value = "page", str(block["page"])
        ref["kind"] = block["kind"]
    elif block.get("kind") == "paper_figure":
        return dict(ref, kind="paper_figure", reader_url=block["reader_url"], bbox=block["bbox"])
    ref["reader_url"] = ("#source?paper=" + quote(block["paper_id"], safe="")
                         + "&" + locator + "=" + quote(value, safe=""))
    return ref


def _clip_original(block):
    return block.get("original") or block.get("excerpt") or ""


def template_for(kind, blocks):
    if kind == "figure_layout":
        if len(blocks) != 1 or blocks[0].get("kind") != "paper_figure":
            raise Problem(422, "figure_required", "请选择论文图集中的一张图。")
        figure = blocks[0]
        return figure["title"], {key:figure[key] for key in ("svg_url", "mode", "caption", "editable",
                                                            "content_kind", "object_counts") if key in figure}
    if kind == "source_clip":
        if len(blocks) != 1:
            raise Problem(422, "single_source", "原文收藏需要一个来源块。")
        return blocks[0]["title"], {"excerpt": blocks[0].get("translation", ""),
                                    "original": _clip_original(blocks[0])}
    raise Problem(422, "invalid_material", "请选择可用的写作模板。")


def read_sources(con, paper=None):
    query = "SELECT paper_id,block_id,details FROM material_sources"
    rows = con.execute(query) if paper is None else con.execute(query + " WHERE paper_id=?", (paper,))
    return {(pid, bid): json.loads(raw) for pid, bid, raw in rows}


def resolve_sources(con, payload, db):
    paper, block = payload.get("paper_id"), payload.get("block_id")
    sources = read_sources(con, paper) if isinstance(paper, str) else {}
    kind = payload.get("type", "source_clip")
    if (kind not in ("source_clip", "figure_layout") or not isinstance(paper, str)
            or not isinstance(block, str) or (paper, block) in sources):
        return sources
    info = con.execute("SELECT short_name FROM papers WHERE id=?", (paper,)).fetchone()
    if not info:
        return sources
    if kind == "figure_layout":
        figure = figure_library.figure(db, paper, block)
        manifest = paper_store.fulltext(db, paper)
        sources[paper, block] = dict(figure, paper_id=paper, block_id=block, paper_name=info[0],
                                     kind="paper_figure", figure=figure["label"], title=figure["label"],
                                     source_url=manifest["pdf_url"] + "#page=" + str(figure["page"]))
        return sources
    page_match = re.fullmatch(r"page-([1-9][0-9]{0,3})", block)
    if page_match:
        page = int(page_match[1])
        document = paper_store.fulltext(db,paper)
        if page <= document["page_count"]:
            item = document["pages"][page - 1]
            sources[paper, block] = dict(paper_id=paper, paper_name=info[0],
                                         block_id=block, page=page, kind="paper_page",
                                         title=f"{info[0]} · 原文第 {page} 页", image_url=item["image_url"],
                                         source_url=document["pdf_url"] + "#page=" + str(page),
                                         original=item.get("text", ""))
        return sources
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='blocks'").fetchone():
        return sources
    row = con.execute("""SELECT p.short_name,b.page,b.kind,b.en,b.zh,b.img FROM blocks b
                         JOIN papers p ON p.id=b.paper_id WHERE b.paper_id=? AND b.id=?""", (paper, block)).fetchone()
    if row:
        name, page, kind, en, zh, img = row
        sources[paper, block] = dict(paper_id=paper, paper_name=name, block_id=block, page=page, kind=kind,
                                     title=(zh or en or f"{name} · {block}")[:80], translation=zh or en, original=en,
                                     image_url=("/api/library/block-image?paper_id=" + quote(paper, safe="")
                                                + "&block_id=" + quote(block, safe="")) if img else "")
    return sources


def initialize(db):
    init_catalog(db)
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        con.execute("""CREATE TABLE IF NOT EXISTS material_sources (
            paper_id TEXT NOT NULL, block_id TEXT NOT NULL, details TEXT NOT NULL,
            PRIMARY KEY (paper_id, block_id))""")
        con.execute("""CREATE TABLE IF NOT EXISTS materials (
            id TEXT PRIMARY KEY, paper_id TEXT NOT NULL, type TEXT NOT NULL,
            source_block_ids TEXT NOT NULL, tags TEXT NOT NULL, note TEXT NOT NULL,
            title TEXT, template_json TEXT, UNIQUE(paper_id, type, source_block_ids))""")
        existing = {r[1] for r in con.execute("PRAGMA table_info(materials)")}
        for column in ("title", "template_json"):
            if column not in existing:
                con.execute(f"ALTER TABLE materials ADD COLUMN {column} TEXT")
        sources = read_sources(con)
        for mid, pid, kind, ids in con.execute(
                "SELECT id,paper_id,type,source_block_ids FROM materials WHERE template_json IS NULL").fetchall():
            if kind not in TYPES:
                continue
            selected = [sources[(pid, bid)] for bid in json.loads(ids)]
            try:
                title, template = template_for(kind, selected)
            except Problem:
                # Old prototypes allowed saving any block as any type; retain the original evidence.
                title, template = selected[0]["title"], {}
            con.execute("UPDATE materials SET title=?,template_json=? WHERE id=?", (title, dump(template), mid))


def build_preview(payload, sources, structure=None):
    paper, first = payload.get("paper_id"), payload.get("block_id")
    kind = payload.get("type", "source_clip")
    ids = payload.get("source_block_ids", [first])
    preset = {"figure_layout":["论文配图"], "outline": ["引言"], "paper_outline": ["全文结构"]}
    tags, note = payload.get("tags", preset.get(kind, []) if isinstance(kind, str) else []), payload.get("note", "")
    if structure is not None:
        expected = [block["block_id"] for block in structure["blocks"]]
        first = payload.get("block_id", expected[0])
        ids = payload.get("source_block_ids", expected)
        if first != expected[0] or ids != expected:
            raise Problem(409, "structure_changed", "来源选区与当前 PDF 不一致，请重新打开结构预览后收藏。")
    if not isinstance(paper, str) or not isinstance(first, str) or not isinstance(kind, str) or kind not in TYPES:
        raise Problem(422, "invalid_material", "请选择论文、原文块和有效的素材类型。")
    if not isinstance(ids, list) or not ids or ids[0] != first or not all(isinstance(v, str) for v in ids):
        raise Problem(422, "invalid_selection", "首块应与 block_id 一致，请按原文顺序提供选区。")
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags) or not isinstance(note, str):
        raise Problem(422, "invalid_metadata", "标签应为文本列表，备注应为文本。")
    if any((paper, bid) not in sources for bid in ids):
        raise Problem(404, "block_not_found", "这篇论文的原文块尚未入库。")
    ids = list(dict.fromkeys(ids))
    blocks = [sources[(paper, bid)] for bid in ids]
    title, template = (structure["title"], structure["template"]) if structure is not None else template_for(kind, blocks)
    refs = [source_ref(b) for b in blocks]
    return dict(refs[0], title=title, template=template, sources=refs, type=kind, source_block_ids=ids,
                tags=tags, note=note)


def _prepare(db, payload):
    paper = payload.get("paper_id")
    kind = payload.get("type")
    with closing(sqlite3.connect(db)) as con:
        if kind in ("outline", "paper_outline") and isinstance(paper, str):
            name = con.execute("SELECT short_name FROM papers WHERE id=?", (paper,)).fetchone()
            if not name:
                raise Problem(404, "paper_not_found", "找不到这篇论文，请从阅读工作台重新选择。")
            document = paper_store.fulltext(db, paper)
            original = paper_store.document_file(db, document["document_id"])
            structure = build_structure(document, kind, pdf_path=original)
            sources = {(paper, block["block_id"]): dict(block, paper_name=name[0]) for block in structure["blocks"]}
            return build_preview(payload, sources, structure), sources
        sources = resolve_sources(con, payload, db)
        return build_preview(payload, sources), sources


def preview(db, payload):
    return _prepare(db, payload)[0]


def as_card(row, sources):
    mid, pid, kind, ids, tags, note, title, template = row
    ids = json.loads(ids)
    refs = [source_ref(sources[(pid, bid)]) for bid in ids]
    data = json.loads(template)
    if kind == "source_clip" and "original" not in data:
        data["original"] = _clip_original(sources[pid, ids[0]])
    return dict(refs[0], id=mid, title=title, type=kind, source_block_ids=ids, sources=refs,
                tags=json.loads(tags), note=note, template=data)


SELECT = "SELECT id,paper_id,type,source_block_ids,tags,note,title,template_json FROM materials"


def collect(db, payload):
    card, sources = _prepare(db, payload)
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        paper = card["paper_id"]
        con.executemany("INSERT OR IGNORE INTO material_sources VALUES (?,?,?)",
                        [(paper, bid, dump(sources[paper, bid])) for bid in card["source_block_ids"]])
        identity = (card["paper_id"], card["type"], dump(card["source_block_ids"]))
        inserted = con.execute(
            "INSERT INTO materials(id,paper_id,type,source_block_ids,tags,note,title,template_json) "
            "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(paper_id,type,source_block_ids) DO NOTHING",
            (uuid4().hex, *identity, dump(card["tags"]), card["note"], card["title"], dump(card["template"]))).rowcount
        row = con.execute(SELECT + " WHERE paper_id=? AND type=? AND source_block_ids=?", identity).fetchone()
        return (201 if inserted else 200), as_card(row, read_sources(con, paper))


def search(db, query="", kind="", tag=""):
    needle = query.strip().casefold()
    with closing(sqlite3.connect(db)) as con:
        sources = read_sources(con)
        allowed = ", ".join("?" for _ in TYPES)
        rows = con.execute(SELECT + f" WHERE type IN ({allowed}) AND (?='' OR type=?) ORDER BY rowid DESC",
                           (*TYPES, kind, kind))
        cards = [as_card(row, sources) for row in rows]
    return [c for c in cards if (not tag or tag in c["tags"]) and needle in " ".join(
        [c["paper_name"], c["paper_id"], c["title"], c["note"], *c["tags"],
         *(s.get(field, "") for s in c["sources"] for field in ("title", "section_title", "figure"))]).casefold()]


def material(db, material_id, *, changes=None, remove=False):
    with closing(sqlite3.connect(db)) as con, con:
        if remove or changes is not None:
            con.execute("BEGIN IMMEDIATE")
        row = con.execute(SELECT + " WHERE id=?", (material_id,)).fetchone()
        if not row or row[2] not in TYPES:
            raise Problem(404, "material_not_found", "这张素材不存在。")
        if remove:
            con.execute("DELETE FROM materials WHERE id=?", (material_id,))
            return {"id": material_id, "deleted": True}
        card = as_card(row, read_sources(con, row[1]))
        if changes is not None:
            if not changes or changes.keys() - {"tags", "note", "title"}:
                raise Problem(422, "invalid_metadata", "可修改标题、标签和备注。")
            card.update(changes)
            if (not isinstance(card["tags"], list) or not all(isinstance(t,str) and t.strip() for t in card["tags"])
                    or not isinstance(card["title"], str) or not card["title"].strip() or not isinstance(card["note"], str)):
                raise Problem(422, "invalid_metadata", "请填写有效的标题、标签或备注。")
            card["tags"] = list(dict.fromkeys(t.strip() for t in card["tags"]))
            con.execute("UPDATE materials SET tags=?,note=?,title=? WHERE id=?",
                        (dump(card["tags"]), card["note"], card["title"], material_id))
        return card
