"""Shared tables and source lookup for the local workbench."""
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

from backend.library.init_catalog import ARXIV_ID, OPENREVIEW_ID, ROOT
from backend.library.materials import Problem


def initialize(db):
    schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
    with closing(sqlite3.connect(db)) as con, con:
        con.executescript(schema)


def block_source(db, paper_id, block_id):
    with closing(sqlite3.connect(db)) as con:
        con.row_factory = sqlite3.Row
        row = con.execute("""SELECT b.*,p.title AS paper_title,p.short_name AS paper_name
                            FROM blocks b JOIN papers p ON p.id=b.paper_id
                            WHERE b.paper_id=? AND b.id=?""", (paper_id, block_id)).fetchone()
    if row is None:
        raise Problem(404, "block_not_found", "原文块尚未登记。")
    result = dict(row)
    for key in ("notes", "bbox"):
        result[key] = json.loads(result[key])
    img = result.pop("img")
    result["image_url"] = ""
    if img:
        token, _, name = img.partition("/")
        if (re.fullmatch(r"[0-9a-f]{64}", token) and block_id.startswith("reading-")
                and name == block_id + ".png"):
            result["document_id"] = token
            result["source_url"] = f"/api/library/documents/{token}/paper.pdf#page={result['page']}"
        result["image_url"] = ("/api/library/block-image?paper_id=" + quote(paper_id, safe="")
                                   + "&block_id=" + quote(block_id, safe=""))
    return result


def list_blocks(db, paper_id):
    with closing(sqlite3.connect(db)) as con:
        con.row_factory = sqlite3.Row
        rows = con.execute("""SELECT id,page,kind FROM blocks WHERE paper_id=?
                              ORDER BY page,CAST(substr(id,instr(id,'-b')+2) AS INTEGER)""", (paper_id,))
        return [dict(row) for row in rows]


def block_image(db, paper_id, block_id):
    if re.fullmatch(r"reading-[0-9a-f]{64}-p[1-9]\d*-b[1-9]\d*", block_id or ""):
        with closing(sqlite3.connect(db)) as con:
            row = con.execute("SELECT img FROM blocks WHERE paper_id=? AND id=?", (paper_id, block_id)).fetchone()
        base = Path(db).resolve().with_name(Path(db).name + ".reading") / "sources"
        if row and row[0]:
            token, _, name = row[0].partition("/")
            if re.fullmatch(r"[0-9a-f]{64}", token) and name == block_id + ".png":
                path = base / name
                if path.resolve() == path and path.is_file():
                    return path
        raise Problem(404, "image_not_found", "此原文块的截图尚未同步。")
    prefix, _, identifier = paper_id.partition(":")
    paper_format = {"arxiv": ARXIV_ID, "openreview": OPENREVIEW_ID}.get(prefix)
    if not paper_format or not paper_format.fullmatch(identifier) or not re.fullmatch(r"p[1-9]\d*-b[1-9]\d*", block_id):
        raise Problem(404, "image_not_found", "截图不存在。")
    with closing(sqlite3.connect(db)) as con:
        row = con.execute("SELECT img FROM blocks WHERE paper_id=? AND id=?", (paper_id, block_id)).fetchone()
    directory = ROOT / "data" / "papers" / paper_id.replace(":", "-") / "img"
    path = directory / (block_id + ".png")
    if not row or not row[0] or not path.is_file() or not path.resolve().is_relative_to((ROOT / "data/papers").resolve()):
        raise Problem(404, "image_not_found", "此原文块的截图尚未同步。")
    return path
