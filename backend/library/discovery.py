"""Metadata-only recommendations and explicit, idempotent saves to the private catalog."""

import json
import re
import unicodedata
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from backend.shared.profile import get_profile
from . import init_catalog, paper_store, publication
from .materials import Problem
from .openalex_cache import API, WORK_ID, WORK_URL

RECOMMENDATIONS = Path(__file__).resolve().parents[2] / "data" / "recommended-papers.json"


def _work_id(value):
    if isinstance(value, str):
        if WORK_ID.fullmatch(value):
            return value
        if WORK_URL.fullmatch(value):
            return value.rsplit("/", 1)[1]
    return None


def _work_url(value):
    key = _work_id(value)
    return "https://openalex.org/" + key if key else None


def _keys(paper):
    """Identifiers first. An exact normalized title also catches unnamed local PDF uploads."""
    pid = paper["id"]
    yield "id", pid
    doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "",
                 (paper.get("doi") or "").strip().casefold())
    arxiv = paper.get("arxiv_id") or (pid[6:] if pid.startswith("arxiv:") else None)
    if doi.startswith("10.48550/arxiv."):
        arxiv = arxiv or doi.split("arxiv.", 1)[1]
    if arxiv and (match := init_catalog.ARXIV_ID.fullmatch(arxiv)):
        yield "arxiv", match[1].casefold()
    if paper.get("openreview_forum"):
        yield "forum", paper["openreview_forum"]
    if doi:
        yield "doi", doi
    work = _work_id(paper.get("openalex_id"))
    if work and paper.get("openalex_matches_catalog") is not False:
        yield "work", work
    title = unicodedata.normalize("NFKC", paper.get("title") or "").casefold()
    title = re.sub(r"[\W_]+", "", title)
    if title and title not in ("untitled", "上传论文"):
        yield "title", title


def _index(papers):
    return {key: p["id"] for p in papers for key in _keys(p)}


def _existing(index, record, *, match_title=True):
    # Distinct preprints can share a title. Use identifiers for live search.
    return next((index[k] for k in _keys(record) if (match_title or k[0] != "title") and k in index), None)


def personal_ids(db, records, *, match_title=True, trashed=False):
    """Map feed IDs to matching personal IDs, including papers previously imported as PDFs."""
    index = _index(init_catalog.list_papers(db, trashed=trashed))
    return {row["id"]: pid for row in records if (pid := _existing(index, row, match_title=match_title))}


def personal_id(db, record):
    return personal_ids(db, [record]).get(record["id"])


@lru_cache(maxsize=2)
def _snapshot(path, modified_ns):
    rows = json.loads(path.read_text(encoding="utf-8-sig"))
    return {p["id"]: p for p in rows}


def recommendations():
    try:
        return _snapshot(RECOMMENDATIONS, RECOMMENDATIONS.stat().st_mtime_ns)
    except FileNotFoundError:
        return {}


def find_record(db, paper_id):
    from . import frontier
    return recommendations().get(paper_id) or frontier.find_record(db, paper_id)


def _source(record):
    if record.get("arxiv_id"):
        return "https://arxiv.org/abs/" + record["arxiv_id"]
    if record.get("openreview_forum"):
        return "https://openreview.net/forum?id=" + record["openreview_forum"]
    if url := init_catalog.pubmed_url(record.get("id") or ""):
        return url
    if record.get("doi") and not record.get("openalex_id"):
        from urllib.parse import quote
        doi = re.sub(r"^https?://(?:dx\.)?doi\.org/|^doi:\s*", "", record["doi"], flags=re.I)
        return "https://doi.org/" + quote(doi, safe="/:()")
    return _work_url(record.get("openalex_id")) or record.get("source_url")


def _references(record):
    return list(dict.fromkeys(url for ref in record.get("referenced_works") or []
                              if (url := _work_url(ref))))


def _metadata(record):
    fields = {key: record.get(key) for key in ("title", "year", "doi", "openreview_forum")}
    fields.update(short_name=record.get("short_name") or record.get("title"),
                  venue=record.get("venue") or ("arXiv" if record.get("arxiv_id") else "OpenAlex"),
                  is_classic=bool(record.get("is_classic")), openalex_id=_work_id(record.get("openalex_id")))
    data = init_catalog._paper_metadata(fields)
    if record["id"].startswith("openalex:") and data["openalex_id"]:
        if record["id"] != "openalex:" + data["openalex_id"]:
            raise init_catalog.CatalogProblem(422, "invalid_paper_id", "OpenAlex 论文编号不一致。")
        pid = record["id"]
        arxiv = init_catalog._normalize_arxiv(record["arxiv_id"]) if record.get("arxiv_id") else None
    else:
        pid, arxiv = init_catalog._paper_identity(record)
    if pid.startswith("openreview:"):
        data["openreview_forum"] = pid.split(":", 1)[1]
    return dict(data, id=pid, arxiv_id=arxiv, status="unread")


def _save_work(conn, paper, record):
    work_id, citations = paper["openalex_id"], record.get("cited_by_count")
    if not work_id or type(citations) is not int or citations < 0:
        return  # Unknown citation counts must not turn into invented zeros.
    refs = _references(record)
    work = dict(id=_work_url(work_id), title=paper["title"], doi=paper["doi"],
                publication_year=paper["year"], publication_date=record.get("publication_date"),
                authorships=[{"author": {"display_name": a}} for a in record.get("authors") or []],
                abstract=None if record.get("abstract_source_url") else record.get("abstract"), cited_by_count=citations,
                referenced_works=refs, referenced_works_count=len(refs))
    timestamp = record.get("fetched_at") or datetime.now(timezone.utc).isoformat(timespec="seconds")
    init_catalog._openalex_metadata(conn, {"paper_id": paper["id"], "openalex_id": work_id},
                                    {"work": work, "source_url": API + work_id, "fetched_at": timestamp})


def _insert_paper(conn, paper, record):
    """Insert an already validated, new paper inside the caller's identity transaction."""
    conn.execute("""
        INSERT INTO papers (id, short_name, title, year, venue, arxiv_id, doi, openreview_forum,
                            openalex_id, status, is_classic)
        VALUES (:id,:short_name,:title,:year,:venue,:arxiv_id,:doi,:openreview_forum,
                :openalex_id,:status,:is_classic)
    """, paper)
    _save_work(conn, paper, record)
    # Some snapshots supplement a missing OpenAlex abstract from DataCite.
    # Keep this provenance separate from both the work and its reading URL.
    source = record.get("abstract_source_url") or _source(paper) or _source(record)
    conn.execute("""
        INSERT INTO paper_discovery (paper_id,topic,reason,source_url,abstract,authors)
        VALUES (?,?,?,?,?,?)
    """, (paper["id"], record.get("topic"), record.get("reason"), source,
          record.get("abstract"), json.dumps(record.get("authors") or [], ensure_ascii=False)))


def save_search_result(conn, record, pid, *, restore, make_paper=_metadata):
    """Resolve the outcome under the same write lock as the provider's identity check."""
    if pid is None:
        if restore:
            raise Problem(409, "expired_result", "回收站记录有变，请重新检索。")
        paper = make_paper(record)
        _insert_paper(conn, paper, record)
        pid = paper["id"]
        outcome = "created"
    else:
        paper = init_catalog._get_paper(conn, pid)
        if not paper["is_trashed"]:
            return dict(paper, is_public=False, save_status="existing")
        if not restore:
            raise Problem(409, "in_trash", "这篇论文已在回收站中。如需恢复，请点击「从回收站恢复」。")
        init_catalog.restore_membership(conn, pid)
        outcome = "restored"
    return dict(init_catalog._get_paper(conn, pid), is_public=False, save_status=outcome)


def identify_results(conn, items):
    """Match canonical IDs and verified identifiers. Never fall back to the paper title."""
    edits = {}
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bibliography'").fetchone():
        edits = {r[0]:publication._object(r[1]) for r in conn.execute("SELECT source_id,corrections FROM bibliography")}
    index, trash, states = defaultdict(set), set(), {}
    for row in conn.execute("""
        SELECT p.id,p.arxiv_id,p.status,COALESCE(NULLIF(p.doi,''),o.doi) AS doi,t.trashed_at
        FROM papers p LEFT JOIN paper_trash t ON t.paper_id=p.id
        LEFT JOIN paper_openalex o ON p.id=o.paper_id AND o.matches_catalog=1
          AND o.openalex_id IN (p.openalex_id,'https://openalex.org/'||p.openalex_id)
    """):
        pid = row["id"]
        paper = dict(row)
        states[pid] = row["status"]
        for name in ("doi","arxiv_id"):
            if name in edits.get(pid,{}):
                paper[name] = edits[pid][name] if isinstance(edits[pid][name],str) else None
        for key in _keys(paper):
            index[key].add(pid)
        if row["trashed_at"]:
            trash.add(pid)
    for item in items:
        matches = set()
        for key in _keys(item):
            if key[0] != "title":
                matches.update(index.get(key,()))
        pid = next(iter(matches)) if len(matches) == 1 else None
        item.update(ambiguous=len(matches)>1, personal_id=pid, in_trash=pid in trash, status=states.get(pid))


def matching_id(conn, record, *, match_title):
    index = _index(init_catalog._paper_dict(r) for r in conn.execute(init_catalog.PAPER_SELECT))
    return _existing(index, record, match_title=match_title)


def add_paper(db, record, *, match_title=True):
    """Only call with a server-resolved snapshot/feed record. No network or PDF I/O."""
    if not isinstance(record, dict) or not isinstance(record.get("id"), str):
        raise init_catalog.CatalogProblem(404, "paper_not_found", "没有找到对应的推荐论文。")
    with closing(init_catalog._connect(db)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        pid = matching_id(conn, record, match_title=match_title)
        if pid:
            init_catalog.restore_membership(conn, pid)
        else:
            paper = _metadata(record)
            pid = paper["id"]
            _insert_paper(conn, paper, record)
        return dict(init_catalog._get_paper(conn, pid), is_public=False)


def _topic(paper, keywords):
    if paper.get("topic"):
        return paper["topic"], "来自推荐目录的方向标签"
    title = paper["title"] + " " + paper["short_name"]
    for source, text in [("标题或简称", title), (paper["abstract_source"], paper["abstract"])]:
        for keyword in keywords:
            if keyword.casefold() in text.casefold():
                return keyword, f"{source}含“{keyword}”"
    return "未分类", "可在研究设置中填写关键词，按标题和摘要自动归类。"


@lru_cache(maxsize=128)
def _pdf_abstract(db, paper_id, document_id):
    """Use the local, content-addressed text index. Do not fetch or parse a PDF on a graph request."""
    if not paper_store.SHA256.fullmatch(document_id):
        return ""
    try:
        manifest = paper_store.fulltext(db, paper_id)
        text = manifest["pages"][0]["text"]
    except (init_catalog.CatalogProblem, OSError, ValueError, KeyError, IndexError, TypeError):
        return ""
    heading = re.search(r"(?:^|\n)\s*(?:a *b *s *t *r *a *c *t\b|摘 *要)[\s:：.．—-]*", text, re.I)
    if not heading:
        return ""
    body = re.split(r"\n\s*(?:\d+[.\s]*)?(?:introduction\b|key\s*words\b|关键词|引言|绪论)",
                    text[heading.end():], maxsplit=1, flags=re.I)[0]
    return " ".join(body.split())[:3500]


def _public_paper(record):
    paper = _metadata(record)
    abstract_link = record.get("abstract_source_url") or _work_url(paper["openalex_id"])
    abstract_source = "OpenAlex 摘要" if paper["openalex_id"] else "推荐目录摘要"
    if record.get("abstract_source_url"):
        abstract_source = "DataCite 摘要"
    paper.update(is_public=True, is_builtin=False, is_trashed=False, status=None, has_fulltext=False,
                 openalex_matches_catalog=True if paper["openalex_id"] else None,
                 work_url=_work_url(paper["openalex_id"]), work_title=paper["title"],
                 cited_by_count=record.get("cited_by_count"), referenced_works=_references(record),
                 source_url=_source(record), topic=record.get("topic"), reason=record.get("reason"),
                 abstract=record.get("abstract") or "", abstract_source=abstract_source, abstract_url=abstract_link)
    return paper


def _overlay(papers, include_public, records):
    """Deduplicate before filtering; enrich uploaded PDFs only on a stable identifier match."""
    if not include_public and all(p["is_builtin"] or p["reason"] for p in papers.values()):
        return
    seen = _index(papers.values())
    for record in records:
        pid = _existing(seen, record)
        if pid is None:
            if include_public:
                p = _public_paper(record)
                papers[p["id"]] = p
                seen.update(_index([p]))
            continue
        local = papers[pid]
        if local["is_public"] or local["is_builtin"] or local["reason"]:
            continue
        # A title alone may be a different work or edition. Never attribute citations on
        # this basis, nor override a conflicting or explicitly mismatched OpenAlex link.
        shared = set(_keys(record)).intersection(_keys(local))
        if not any(kind != "title" for kind, _ in shared):
            continue
        if local["openalex_matches_catalog"] is False or (
            local["openalex_id"] and local["openalex_id"] != record.get("openalex_id")
        ):
            continue
        public = _public_paper(record)
        for key in ("topic", "reason", "source_url"):
            local[key] = local.get(key) or public[key]
        if not local["work_url"]:
            for key in ("work_url", "work_title", "referenced_works", "cited_by_count", "openalex_id"):
                local[key] = public[key]
        if not local["abstract"]:
            for key in ("abstract", "abstract_source", "abstract_url"):
                local[key] = public[key]


def catalog_rows(db, conn, tables, include_public=False, *, include_fulltext=False):
    """Read one consistent snapshot. Only metadata with a confirmed work ID can create citations."""
    papers = {r["id"]: init_catalog._paper_dict(r) for r in conn.execute(
        init_catalog.PAPER_SELECT + " ORDER BY p.id")}
    saved = {r["paper_id"]: dict(r) for r in conn.execute("SELECT * FROM paper_discovery")} \
        if "paper_discovery" in tables else {}
    works = {r["paper_id"]: r for r in conn.execute("""
        SELECT paper_id, title, openalex_id, abstract, referenced_works
        FROM paper_openalex WHERE matches_catalog=1""")}
    documents = dict(conn.execute("SELECT paper_id,document_id FROM paper_fulltext")) \
        if "paper_fulltext" in tables else {}
    for pid, p in papers.items():
        data = saved.get(pid, {})
        if include_fulltext:
            p["has_fulltext"] = bool(paper_store.published_document(db, pid, documents.get(pid)))
        source = data.get("source_url") or ""
        label = "DataCite 摘要" if source.startswith("https://api.datacite.org/") else "推荐来源摘要"
        if source and source == init_catalog.pubmed_url(pid):
            label = "PubMed 摘要"
        p.update(is_public=False, topic=data.get("topic"), reason=data.get("reason"),
                 source_url=_source(p) or source, work_url=None,
                 abstract=data.get("abstract") or "", abstract_source=label, abstract_url=source or None)
        if p["openalex_matches_catalog"]:
            work = works[pid]
            p.update(work_url=work["openalex_id"], work_title=work["title"],
                     referenced_works=work["referenced_works"])
            if work["abstract"]:
                p.update(abstract=work["abstract"].strip(), abstract_source="OpenAlex 摘要", abstract_url=work["openalex_id"])
        if not p["abstract"] and pid in documents:
            p.update(abstract=_pdf_abstract(db, pid, documents[pid]), abstract_source="PDF 第 1 页摘要", abstract_url=None)
    records = list(recommendations().values())
    if include_public and "frontier_edition" in tables:
        row = conn.execute("SELECT content FROM frontier_edition WHERE id=1").fetchone()
        if row:
            records.extend(json.loads(row[0])["items"])
    _overlay(papers, include_public, records)
    papers = {pid: p for pid, p in papers.items() if not p["is_trashed"]}
    keywords = get_profile()["keywords"]
    for p in papers.values():
        p["topic"], p["topic_reason"] = _topic(p, keywords)
    return papers


def list_all(db, *, status=None, is_classic=None, query=None, include_public=True):
    if status is not None:
        init_catalog._validate_status(status)
    if is_classic is not None and not isinstance(is_classic, bool):
        raise init_catalog.CatalogProblem(422, "invalid_classic", "经典论文标记应为布尔值。")
    with closing(init_catalog._connect(db)) as conn:
        conn.execute("BEGIN")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        papers = catalog_rows(db, conn, tables, include_public=include_public)
    needle = (query or "").strip().casefold()
    rows = []
    for p in papers.values():
        if status is not None and p["status"] != status:
            continue
        if is_classic is not None and p["is_classic"] != is_classic:
            continue
        if not init_catalog.matches_query(p, needle):
            continue
        for k in ("abstract", "abstract_source", "abstract_url", "work_title", "work_url", "referenced_works"):
            p.pop(k, None)
        rows.append(p)
    return sorted(rows, key=lambda p: (p["is_public"], -(p["year"] or 0), p["short_name"].casefold(), p["id"]))
