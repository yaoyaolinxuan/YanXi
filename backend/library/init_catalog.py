"""The shared SQLite paper catalog and its offline OpenAlex enrichment."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path


if __package__:
    from .openalex_cache import SEED_CSV, WORK_ID, load_cache, read_catalog_rows
else:
    from openalex_cache import SEED_CSV, WORK_ID, load_cache, read_catalog_rows


ROOT = Path(__file__).absolute().parents[2]
DB = ROOT / "data" / "research.sqlite3"
READ_STATUSES = ("skimmed", "deep_read")
WORKBENCH_STATUSES = ("to_read", *READ_STATUSES)
STATUSES = ("unread", *WORKBENCH_STATUSES)
ARXIV_ID = re.compile(r"([0-9]{4}\.[0-9]{4,5}|[a-z][a-z0-9.-]*/[0-9]{7})(?:v[1-9][0-9]*)?", re.IGNORECASE)
OPENREVIEW_ID = re.compile(r"[a-zA-Z0-9_-]+")
PUBMED_ID = re.compile(r"pubmed:([1-9][0-9]{0,8})")
PUBMED_TYPES = {"PubMed · 期刊论文": "article", "PubMed · 预印本": "preprint", "PubMed · 图书": "book"}
REQUIRED_METADATA = {"short_name", "title", "year", "venue"}
OPTIONAL_METADATA = ("doi", "openreview_forum", "openalex_id", "is_classic")
PAPER_SELECT = """
    SELECT p.id, p.short_name, p.title, p.year, p.venue, p.arxiv_id, p.doi,
           p.openreview_forum, p.openalex_id, p.status, p.is_classic,
           CASE WHEN o.matches_catalog=1 THEN o.cited_by_count END AS cited_by_count,
           o.matches_catalog AS openalex_matches_catalog, t.trashed_at
    FROM papers p LEFT JOIN paper_openalex o ON p.id=o.paper_id
        AND o.openalex_id IN (p.openalex_id, 'https://openalex.org/' || p.openalex_id)
    LEFT JOIN paper_trash t ON t.paper_id=p.id
"""


def in_workbench(paper):
    """Membership is a personal choice, independent of PDF and model availability."""
    return (not paper.get("is_trashed") and not paper.get("is_public")
            and paper["status"] in WORKBENCH_STATUSES)


class CatalogProblem(ValueError):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


def _connect(db_path):
    connection = sqlite3.connect(db_path)
    connection.execute("PRAGMA foreign_keys=ON")
    connection.row_factory = sqlite3.Row
    return connection


def _doi(value):
    if not isinstance(value, str):
        return None
    doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value.strip().lower())
    if len(doi) <= 508 and re.fullmatch(r"10\.\d{4,9}/\S+", doi):
        return doi
    return None


def _openalex_metadata(connection, seed, record):
    work = record["work"]
    paper_id = seed["paper_id"]
    # A DOI conflict is evidence that an OpenAlex record describes a different edition.
    local = connection.execute("SELECT doi FROM papers WHERE id=?", (paper_id,)).fetchone()
    local_doi = _doi(local[0])
    work_doi = _doi(work.get("doi"))
    matches_catalog = not (local_doi and work_doi and local_doi != work_doi)
    authors = [author["author"]["display_name"] for author in (work.get("authorships") or [])]
    abstract_index = work.get("abstract_inverted_index") or {}
    abstract_tokens = sorted(
        (index, token) for token, positions in abstract_index.items() for index in positions
    )
    abstract = " ".join(token for _, token in abstract_tokens) or work.get("abstract") or None
    connection.execute("""
        INSERT INTO paper_openalex (paper_id, openalex_id, title, doi, publication_year,
            publication_date, authors, abstract, cited_by_count, referenced_works,
            referenced_works_count, source_url, fetched_at, matches_catalog)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(paper_id) DO UPDATE SET
            openalex_id=excluded.openalex_id,
            title=excluded.title,
            doi=excluded.doi,
            publication_year=excluded.publication_year,
            publication_date=excluded.publication_date,
            authors=excluded.authors,
            abstract=excluded.abstract,
            cited_by_count=excluded.cited_by_count,
            referenced_works=excluded.referenced_works,
            referenced_works_count=excluded.referenced_works_count,
            source_url=excluded.source_url,
            fetched_at=excluded.fetched_at,
            matches_catalog=excluded.matches_catalog
        WHERE excluded.fetched_at >= paper_openalex.fetched_at
    """, (
        paper_id, work["id"], work["title"], work.get("doi"), work.get("publication_year"),
        work.get("publication_date"), json.dumps(authors, ensure_ascii=False), abstract,
        work["cited_by_count"], json.dumps(work["referenced_works"]), work["referenced_works_count"],
        record["source_url"], record["fetched_at"], matches_catalog,
    ))
    if matches_catalog and work_doi:
        connection.execute("UPDATE papers SET doi=? WHERE id=? AND doi IS NULL", (work_doi, paper_id))


def _migrate_reading_marks(connection, db_path, seeds):
    """Upgrade the old status CHECK in the catalog's startup transaction.

    Only implicit, metadata-only to_read rows were outside the old workbench.
    Keep user marks, rowids, FK targets and the order of status history intact.
    """
    schema = connection.execute("SELECT sql FROM sqlite_master WHERE name='papers'").fetchone()[0]
    if "reread" not in schema.lower():
        return

    if __package__:
        from . import paper_store
    else:
        # Also support running this file directly to initialize a catalog.
        import sys
        sys.path.insert(0, str(ROOT))
        from backend.library import paper_store

    documents = {}
    if connection.execute("SELECT 1 FROM sqlite_master WHERE name='paper_fulltext'").fetchone():
        documents = dict(connection.execute("SELECT paper_id, document_id FROM paper_fulltext"))
    history = {}
    for pid, old, new in connection.execute(
            "SELECT paper_id, old_status, new_status FROM paper_status_changes ORDER BY id"):
        history[pid] = old if new == "reread" else new

    # The public edition also accepts explicit reading plans in papers.csv.
    # Seeded rows have no status history until the user edits them in the app.
    planned = {seed["id"] for seed in seeds if seed["status"] == "to_read"}
    migrated = []
    for pid, mark in connection.execute("SELECT id, status FROM papers"):
        if mark == "to_read" and pid not in history and pid not in planned:
            if not paper_store.published_document(db_path, pid, documents.get(pid)):
                mark = "unread"
        elif mark == "reread":
            # Preserve an explicit earlier reading level. A legacy reminder
            # alone is not proof that the user finished a deep read.
            prior = history.get(pid)
            mark = prior if prior in WORKBENCH_STATUSES else "to_read"
            connection.execute("""INSERT INTO paper_status_changes (paper_id, old_status, new_status)
                                  VALUES (?, 'reread', ?)""", (pid, mark))
        migrated.append((mark, pid))

    # ALTER rather than dropping the parent table: cascading FKs stay enabled.
    connection.execute("""ALTER TABLE papers ADD COLUMN next_status TEXT NOT NULL DEFAULT 'unread'
                          CHECK (next_status IN ('unread','to_read','skimmed','deep_read'))""")
    connection.executemany("UPDATE papers SET next_status=? WHERE id=?", migrated)
    connection.execute("ALTER TABLE papers DROP COLUMN status")
    connection.execute("ALTER TABLE papers RENAME COLUMN next_status TO status")
    if connection.execute("PRAGMA foreign_key_check").fetchone():
        raise sqlite3.IntegrityError("论文库关联记录异常，已取消阅读状态升级。")


def init_catalog(db_path=DB):
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    works = load_cache()
    seeds = []
    for row in read_catalog_rows(SEED_CSV):
        try:
            seeds.append(_seed_metadata(row))
        except ValueError as error:
            raise ValueError(f"{SEED_CSV.name} 第 {row['_line']} 行无效。{error}") from error
    with closing(_connect(db_path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS papers (
                id TEXT PRIMARY KEY,
                short_name TEXT NOT NULL,
                title TEXT NOT NULL,
                year INTEGER NOT NULL,
                venue TEXT NOT NULL,
                arxiv_id TEXT,
                doi TEXT,
                openreview_forum TEXT,
                openalex_id TEXT,
                status TEXT NOT NULL DEFAULT 'unread' CHECK (status IN ('unread','to_read','skimmed','deep_read')),
                is_classic INTEGER NOT NULL CHECK (is_classic IN (0,1))
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS paper_openalex (
                paper_id TEXT PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
                openalex_id TEXT NOT NULL,
                title TEXT NOT NULL,
                doi TEXT,
                publication_year INTEGER,
                publication_date TEXT,
                authors TEXT NOT NULL,
                abstract TEXT,
                cited_by_count INTEGER NOT NULL,
                referenced_works TEXT NOT NULL,
                referenced_works_count INTEGER NOT NULL,
                source_url TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                matches_catalog INTEGER NOT NULL CHECK (matches_catalog IN (0,1))
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS paper_status_changes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                paper_id TEXT NOT NULL,
                old_status TEXT NOT NULL,
                new_status TEXT NOT NULL,
                changed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        connection.execute("""CREATE INDEX IF NOT EXISTS paper_status_history
                              ON paper_status_changes(paper_id, id)""")
        _migrate_reading_marks(connection, db_path, seeds)
        # Membership is independent of the paper itself. Saved citations, crops
        # and the separate reading cache must still resolve while in the trash.
        connection.execute("""
            CREATE TABLE IF NOT EXISTS paper_trash (
                paper_id TEXT PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
                trashed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            )
        """)
        # Attribution is saved only when a reader adds a paper from a public source.
        connection.execute("""
            CREATE TABLE IF NOT EXISTS paper_discovery (
                paper_id TEXT PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
                topic TEXT, reason TEXT, source_url TEXT, abstract TEXT, authors TEXT
            )
        """)
        # Keep a separate import history so deleted records stay deleted on restart.
        connection.execute("CREATE TABLE IF NOT EXISTS catalog_imports (id TEXT PRIMARY KEY)")
        for seed in seeds:
            new = connection.execute("INSERT OR IGNORE INTO catalog_imports(id) VALUES (?)", (seed["id"],))
            if new.rowcount:
                connection.execute("""
                    INSERT INTO papers (id, short_name, title, year, venue, arxiv_id, doi, openreview_forum,
                                        openalex_id, status, is_classic)
                    VALUES (:id, :short_name, :title, :year, :venue, :arxiv_id, :doi, :openreview_forum,
                            :openalex_id, :status, :is_classic) ON CONFLICT(id) DO NOTHING
                """, seed)
            work_id = seed["openalex_id"]
            if work_id in works and connection.execute(
                    "SELECT 1 FROM papers WHERE id=? AND openalex_id=?", (seed["id"], work_id)).fetchone():
                _openalex_metadata(connection, {"paper_id": seed["id"]}, works[work_id])
        return connection.execute("SELECT COUNT(*) FROM papers").fetchone()[0]


def _paper_dict(row):
    paper = dict(row)
    if paper["year"] == 0:
        paper["year"] = None
    paper["is_classic"] = bool(paper["is_classic"])
    paper["is_builtin"] = False
    paper["is_trashed"] = paper["trashed_at"] is not None
    if paper["openalex_matches_catalog"] is not None:
        paper["openalex_matches_catalog"] = bool(paper["openalex_matches_catalog"])
    return paper


def _get_paper(connection, paper_id):
    row = connection.execute(PAPER_SELECT + " WHERE p.id=?", (paper_id,)).fetchone()
    if row is None:
        raise CatalogProblem(404, "paper_not_found", "论文不存在。")
    return _paper_dict(row)


def pubmed_url(paper_id):
    match = PUBMED_ID.fullmatch(paper_id)
    return f"https://pubmed.ncbi.nlm.nih.gov/{match[1]}/" if match else None


def get_paper(db_path, paper_id):
    with closing(_connect(db_path)) as connection, connection:
        connection.execute("BEGIN")
        paper = _get_paper(connection, paper_id)
        url = pubmed_url(paper_id)
        saved = connection.execute("""
            SELECT source_url,abstract,reason,authors FROM paper_discovery WHERE paper_id=?
        """, (paper_id,)).fetchone()
        if saved and (not url or saved["source_url"] == url):
            try:
                authors = json.loads(saved["authors"] or "[]")
            except (ValueError, TypeError):
                authors = []
            if not isinstance(authors, list) or not all(isinstance(name, str) for name in authors):
                authors = []
            if url:
                paper.update(pubmed=dict(saved, authors=authors), source_url=url)
            else:
                paper["discovery"] = dict(saved, authors=authors)
        if paper["openalex_matches_catalog"] is None:
            return dict(paper, openalex=None)

        work = connection.execute("""
            SELECT openalex_id, source_url, fetched_at, matches_catalog, authors, abstract, referenced_works
            FROM paper_openalex WHERE paper_id=?
        """, (paper_id,)).fetchone()
        openalex = {
            "url": work["openalex_id"],
            "source_url": work["source_url"],
            "matches_catalog": bool(work["matches_catalog"]),
        }
        if openalex["matches_catalog"]:
            openalex.update(
                authors=json.loads(work["authors"]),
                abstract=work["abstract"],
                referenced_works=json.loads(work["referenced_works"]),
                fetched_at=work["fetched_at"],
            )
        return dict(paper, openalex=openalex)


def _validate_status(status):
    if status not in STATUSES:
        raise CatalogProblem(422, "invalid_status", "请选择有效的阅读状态。")


def folded_title(value):
    # Support shorthand such as timevlm for Time-VLM without relaxing identifier matching.
    return re.sub(r"[\s‐‑–—-]+", "", value.casefold())


def matches_query(paper, needle):
    if not needle:
        return True
    # Uploads keep their local IDs even after an exact arXiv match.
    aid = arxiv_id_for(paper) or ""
    if paper["id"].startswith("pubmed:") and re.fullmatch(r"pmid\s*[:：]?\s*[0-9]+", needle):
        return paper["id"] == "pubmed:" + re.sub("[^0-9]", "", needle)
    compact = folded_title(needle)
    if len(compact) >= 4 and any(compact in folded_title(paper.get(k) or "") for k in ("title", "short_name")):
        return True
    return any(needle in (paper.get(key) or "").casefold() for key in
               ("id", "short_name", "title", "venue", "topic", "doi")) or (
        bool(aid) and needle in "arxiv:" + aid.casefold())


def list_papers(db_path=DB, *, status=None, is_classic=None, query=None, trashed=False):
    clauses, params = ["t.paper_id IS NOT NULL" if trashed else "t.paper_id IS NULL"], []
    if status is not None:
        _validate_status(status)
        clauses.append("p.status=?")
        params.append(status)
    if is_classic is not None:
        if not isinstance(is_classic, bool):
            raise CatalogProblem(422, "invalid_classic", "经典论文标记应为布尔值。")
        clauses.append("p.is_classic=?")
        params.append(is_classic)
    filters = " WHERE " + " AND ".join(clauses)
    order = "t.trashed_at DESC, t.rowid DESC" if trashed else "p.year DESC, p.short_name COLLATE NOCASE, p.id"
    with closing(_connect(db_path)) as connection:
        rows = connection.execute(PAPER_SELECT + filters + " ORDER BY " + order, params)
        needle = (query or "").strip().casefold()
        return [paper for row in rows if matches_query(paper := _paper_dict(row), needle)]


def restore_membership(connection, paper_id):
    connection.execute("DELETE FROM paper_trash WHERE paper_id=?", (paper_id,))


def set_trashed(db_path, paper_id, trashed):
    """Move a paper in or out of the trash without changing its reading status."""
    with closing(_connect(db_path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        paper = _get_paper(connection, paper_id)
        if trashed:
            if not paper["is_trashed"]:
                connection.execute("INSERT INTO paper_trash (paper_id) VALUES (?)", (paper_id,))
                # An in-flight download may outlast both trash and restore.
                # Advance its revision without changing the personal mark.
                _log_mark(connection, paper_id, paper["status"], paper["status"])
        else:
            restore_membership(connection, paper_id)
    return {"id": paper_id, "is_trashed": trashed}


def status_revision(connection, paper_id):
    return connection.execute("SELECT COALESCE(MAX(id), 0) FROM paper_status_changes WHERE paper_id=?",
                              (paper_id,)).fetchone()[0]


def _log_mark(connection, paper_id, old, new):
    connection.execute("""INSERT INTO paper_status_changes (paper_id, old_status, new_status)
                          VALUES (?, ?, ?)""", (paper_id, old, new))


def _change_mark(connection, paper_id, status, *, expected=None, expected_revision=None):
    paper = _get_paper(connection, paper_id)
    if paper["is_trashed"]:
        raise CatalogProblem(409, "in_trash", "论文已移入回收站，请先恢复。")
    current = paper["status"]
    if current == status or (expected is not None and expected != current):
        return current
    if expected_revision is not None and status_revision(connection, paper_id) > expected_revision:
        return current
    connection.execute("UPDATE papers SET status=? WHERE id=?", (status, paper_id))
    _log_mark(connection, paper_id, current, status)
    return status


def join_workbench(connection, paper_id, *, expected_revision=None):
    """Only promote unread entries, in the same transaction as PDF publication."""
    return _change_mark(connection, paper_id, "to_read", expected="unread", expected_revision=expected_revision)


def set_paper_status(db_path, paper_id, status, *, expected=None):
    _validate_status(status)
    if expected is not None:
        _validate_status(expected)
    with closing(_connect(db_path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        saved = _change_mark(connection, paper_id, status, expected=expected)
    return {"id": paper_id, "status": saved}


def _normalize_arxiv(value):
    match = ARXIV_ID.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise CatalogProblem(422, "invalid_paper_id", "arXiv 编号格式无效。")
    return match[1].lower()


def arxiv_id_for(paper):
    """Recognize a registered arXiv DOI without rewriting the imported record."""
    if isinstance(paper, sqlite3.Row):
        paper = dict(paper)
    aid = paper.get("arxiv_id")
    if not aid:
        doi = _doi(paper.get("doi")) or ""
        if doi.startswith("10.48550/arxiv."):
            aid = doi.removeprefix("10.48550/arxiv.")
    match = ARXIV_ID.fullmatch(aid) if isinstance(aid, str) else None
    return match[1].lower() if match else None


def _paper_identity(payload):
    paper_id = payload.get("id")
    arxiv_id = payload.get("arxiv_id")
    forum = payload.get("openreview_forum")
    if arxiv_id is not None:
        arxiv_id = _normalize_arxiv(arxiv_id)
    if isinstance(paper_id, str) and paper_id.startswith("arxiv:"):
        derived = _normalize_arxiv(paper_id.split(":", 1)[1])
        if arxiv_id is not None and arxiv_id != derived:
            raise CatalogProblem(422, "invalid_paper_id", "论文 ID 和 arXiv 编号应一致。")
        return "arxiv:" + derived, derived
    if paper_id is None and arxiv_id is not None:
        return "arxiv:" + arxiv_id, arxiv_id
    if isinstance(paper_id, str) and paper_id.startswith("openreview:"):
        derived = paper_id.split(":", 1)[1]
        if forum is None:
            forum = derived
        if arxiv_id is None and forum == derived and OPENREVIEW_ID.fullmatch(derived):
            return paper_id, None
    if paper_id is None and isinstance(forum, str) and OPENREVIEW_ID.fullmatch(forum):
        return "openreview:" + forum, None
    if isinstance(paper_id, str) and paper_id.startswith("doi:"):
        doi = _doi(paper_id)
        if doi and (payload.get("doi") is None or _doi(payload["doi"]) == doi):
            return "doi:" + doi, arxiv_id
    if paper_id is None and (doi := _doi(payload.get("doi"))):
        return "doi:" + doi, arxiv_id
    work = payload.get("openalex_id")
    if isinstance(work, str) and WORK_ID.fullmatch(work) and paper_id in (None, "openalex:" + work):
        return "openalex:" + work, arxiv_id
    raise CatalogProblem(422, "invalid_paper_id", "请提供有效的 DOI、OpenAlex、arXiv 或 OpenReview 编号。")


def _seed_metadata(row):
    """Normalize optional UTF-8 CSV metadata; a title alone is sufficient."""
    title = row.get("title")
    if not title:
        raise ValueError("title 不能为空。")
    status = row.get("status") or "unread"
    # Existing CSV files may still contain the old reminder-only value.
    if status == "reread":
        status = "to_read"
    _validate_status(status)
    classic = (row.get("is_classic") or "false").casefold()
    if classic not in ("true", "false", "0", "1"):
        raise ValueError("is_classic 需要 true 或 false。")
    year = row.get("year")
    if year and (not year.isdecimal() or not 1 <= int(year) <= 9999):
        raise ValueError("year 需要有效的年份。")
    data = _paper_metadata(dict(title=title, short_name=row.get("short_name") or title,
                                openreview_forum=row.get("openreview_id") or None,
                                openalex_id=row.get("openalex_id") or None,
                                doi=row.get("doi") or None, is_classic=classic in ("true", "1")))
    data.update(venue=row.get("venue") or "", year=int(year or 0), status=status,
                arxiv_id=row.get("arxiv_id") or None)
    if any(data[key] for key in ("arxiv_id", "openreview_forum", "doi", "openalex_id")):
        data["id"], data["arxiv_id"] = _paper_identity(data)
    else:
        key = json.dumps([title.casefold(), data["year"], data["venue"].casefold()])
        data["id"] = "seed:" + hashlib.sha256(key.encode()).hexdigest()
    return data


def _paper_metadata(payload, *, upsert=False):
    keys = REQUIRED_METADATA | set(OPTIONAL_METADATA)
    if upsert:
        keys |= {"id", "arxiv_id"}
    if not isinstance(payload, dict) or any(key not in keys for key in payload):
        raise CatalogProblem(422, "invalid_paper_fields", "请求含不支持的论文元数据字段。")
    metadata = {}
    for key, value in payload.items():
        if key in ("id", "arxiv_id"):
            continue
        valid = True
        if key == "year":
            valid = type(value) is int and 1 <= value <= 9999
        elif key == "is_classic":
            valid = type(value) is bool
        elif isinstance(value, str):
            value = value.strip() or None
            if key == "doi" and value is not None:
                value = _doi(value)
                valid = value is not None
            if key == "openalex_id" and value is not None:
                valid = bool(WORK_ID.fullmatch(value))
            if key == "openreview_forum" and value is not None:
                valid = bool(OPENREVIEW_ID.fullmatch(value))
        else:
            valid = value is None
        if not valid or (key in REQUIRED_METADATA and value is None):
            raise CatalogProblem(422, "invalid_paper_fields", f"论文元数据字段 {key} 格式无效。")
        metadata[key] = value
    return metadata


def _write_metadata(connection, paper_id, metadata, current):
    if paper_id.startswith("openreview:") and "openreview_forum" in metadata:
        if metadata["openreview_forum"] != paper_id.split(":", 1)[1]:
            raise CatalogProblem(422, "invalid_paper_id", "OpenReview 论坛编号应与论文 ID 一致。")
    if paper_id.startswith("doi:") and "doi" in metadata and metadata["doi"] != paper_id[4:]:
        raise CatalogProblem(422, "invalid_paper_id", "DOI 应与论文编号一致。")
    if metadata:
        assignments = ", ".join(f"{key}=?" for key in metadata)
        connection.execute(f"UPDATE papers SET {assignments} WHERE id=?", (*metadata.values(), paper_id))
    return _get_paper(connection, paper_id)


def upsert_paper(db_path, payload):
    metadata = _paper_metadata(payload, upsert=True)
    paper_id, arxiv_id = _paper_identity(payload)
    with closing(_connect(db_path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(PAPER_SELECT + " WHERE p.id=?", (paper_id,)).fetchone()
        if row is not None:
            restore_membership(connection, paper_id)
            return 200, _write_metadata(connection, paper_id, metadata, _paper_dict(row))

        missing = REQUIRED_METADATA - metadata.keys()
        if missing:
            raise CatalogProblem(422, "invalid_paper_fields", "新论文缺少字段 " + ", ".join(sorted(missing)) + "。")
        if paper_id.startswith("openreview:"):
            metadata["openreview_forum"] = paper_id.split(":", 1)[1]
        if paper_id.startswith("doi:"):
            metadata["doi"] = paper_id[4:]
        values = dict(metadata, id=paper_id, arxiv_id=arxiv_id, status="unread")
        values.setdefault("is_classic", False)
        fields = ", ".join(values)
        placeholders = ", ".join("?" for _ in values)
        connection.execute(f"INSERT INTO papers ({fields}) VALUES ({placeholders})", tuple(values.values()))
        return 201, _get_paper(connection, paper_id)


def update_paper(db_path, paper_id, payload):
    metadata = _paper_metadata(payload)
    with closing(_connect(db_path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        current = _get_paper(connection, paper_id)
        return _write_metadata(connection, paper_id, metadata, current)


def _quote_identifier(identifier):
    return '"' + identifier.replace('"', '""') + '"'


def _dependent_records(connection, paper_id):
    tables = connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    for table, in tables:
        # The public feed owns its paper IDs independently of personal library membership.
        if table in ("papers", "paper_openalex", "paper_discovery", "paper_trash", "frontier_records",
                     "paper_status_changes", "paper_fulltext") or table.startswith("sqlite_"):
            continue
        name = _quote_identifier(table)
        columns = {row["name"] for row in connection.execute(f"PRAGMA table_info({name})")}
        foreign_keys = connection.execute(f"PRAGMA foreign_key_list({name})")
        paper_fields = {key["from"] for key in foreign_keys if key["table"].casefold() == "papers"}
        paper_fields.update(columns & {"paper_id"})
        for field in paper_fields:
            column = _quote_identifier(field)
            if connection.execute(f"SELECT 1 FROM {name} WHERE {column}=? LIMIT 1", (paper_id,)).fetchone():
                return True
    return False


def delete_paper(db_path, paper_id):
    with closing(_connect(db_path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        _get_paper(connection, paper_id)
        if _dependent_records(connection, paper_id):
            raise CatalogProblem(409, "paper_in_use", "请先移除这篇论文关联的素材、组件或阅读记录。")
        connection.execute("DELETE FROM papers WHERE id=?", (paper_id,))
    return {"id": paper_id}


if __name__ == "__main__":
    print(f"{init_catalog()} papers in {DB}")
