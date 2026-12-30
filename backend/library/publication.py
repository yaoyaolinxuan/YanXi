"""Read-only publication facets for the personal catalog and public recommendations."""

import json
import re
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from backend.shared.profile import get_profile
from . import init_catalog as catalog, paper_store


TYPES = {"article", "inproceedings", "preprint", "book", "misc"}
REFERENCE_NAMES = {"crossref":"Crossref", "ieee":"IEEE Xplore", "wos":"Web of Science", "zotero":"Zotero"}
REFERENCE_TYPES = {"article":"期刊论文", "inproceedings":"会议论文", "book":"图书", "preprint":"预印本"}
SOURCES = set(REFERENCE_NAMES) | {"arxiv", "pubmed", "openalex", "openreview", "local", "other"}

# Use exact venue names. Avoid inferring publication status
# from a repository ID, an author profile, a DOI, or words in the paper title.
JOURNALS = {name.casefold() for name in (
    "IJF", "International Journal of Forecasting", "TMLR", "JMLR", "Neurocomputing", "PVLDB",
    "Nature", "Nature Communications", "Nature Computational Science", "Nature Machine Intelligence",
    "Science", "Science Advances", "Scientific Data", "Physical Review Letters", "Applied Energy",
    "ACM Transactions on Graphics", "ACM Computing Surveys", "IEEE Access", "IEEE TPAMI", "TPAMI",
    "IEEE Transactions on Pattern Analysis and Machine Intelligence", "IEEE Transactions on Power Systems",
    "International Journal of Computer Vision", "Engineering Applications of Artificial Intelligence",
    "Journal of Modern Power Systems and Clean Energy", "BMC Research Notes", "Journal of Open Research Software",
    "Machine Intelligence Research", "Frontiers of Computer Science", "American Economic Review",
    "Sociological Methodology", "Journal of Machine Learning Research", "Transactions on Machine Learning Research",
)}


@lru_cache(maxsize=1)
def _conferences():
    names = {"iclr", "icml", "neurips", "aaai", "sigir", "kdd", "naacl-hlt", "icdmw", "interspeech",
             "robotics: science and systems", "findings · ijcnlp-aacl", "ieee power engineering society general meeting"}
    try:
        path = Path(__file__).with_name("conference_names.json")
        for acronym, full_name in json.loads(path.read_text(encoding="utf-8"))["conferences"]:
            names.update((acronym.casefold(), full_name.casefold()))
    except (OSError, KeyError, ValueError, TypeError):
        pass  # A minimal build may omit the optional venue list.
    return names


def _profile_venues():
    # The local calendar also covers journals and project milestones. Only
    # explicitly typed entries are evidence, and profile edits take effect live.
    kinds = {"journal": "article", "期刊": "article", "conference": "inproceedings", "会议": "inproceedings"}
    try:
        events = get_profile()["deadlines"]
    except ValueError:
        return {}
    return {e["name"].strip().casefold(): kinds[category] for e in events
            if (category := str(e.get("category", "")).strip().casefold()) in kinds}


def _feed_source(paper, record):
    if not paper or not isinstance(record, dict):
        return None
    if record.get("source_name") == "Crossref":
        doi = catalog._doi(paper.get("doi"))
        if doi and doi == catalog._doi(record.get("doi")):
            return "crossref"
    if (record.get("source_name") == "OpenAlex" and paper.get("openalex_matches_catalog") is not False
            and paper.get("openalex_id") and record.get("openalex_id") == paper["openalex_id"]):
        return "openalex"


def classify(venue, paper=None, record=None, *, configured=None):
    if paper and paper.get("venue") == venue and paper.get("discovery"):
        provider = REFERENCE_NAMES.get(paper["id"].partition(":")[0])
        if provider:
            for kind, label in REFERENCE_TYPES.items():
                if paper["discovery"].get("reason") == provider + " · " + label:
                    return kind
    if paper and paper.get("pubmed") and paper.get("venue") == venue:
        kind = catalog.PUBMED_TYPES.get(paper["pubmed"].get("reason"))
        if kind:
            return kind
    # Keep inferred types tied to the same edition and the same venue.
    if venue and _feed_source(paper, record) and record.get("venue") == venue:
        if record.get("publication_type") in ("article", "inproceedings", "book", "preprint"):
            return record["publication_type"]
        if record.get("source_name") == "OpenAlex" and record.get("date_label") == "期刊收录":
            return "article"
    name = re.sub(r"\s+[0-9]{4}$", "", (venue or "").strip().casefold())
    configured = _profile_venues() if configured is None else configured
    if name in configured:
        return configured[name]
    if name in JOURNALS:
        return "article"
    if name in _conferences():
        return "inproceedings"
    if name in {"arxiv", "biorxiv", "medrxiv", "preprint", "预印本"}:
        return "preprint"
    return "misc"


def _object(raw):
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


@lru_cache(maxsize=512)
def _pdf_authors(db, document_id):
    """Use the local PDF metadata only as a search hint, never as verified bibliography."""
    manifest = paper_store._manifest_for(db, document_id)
    names = manifest.get("authors") if isinstance(manifest, dict) else None
    return tuple(s.strip() for s in names if isinstance(s, str) and s.strip()) if isinstance(names, list) else ()


def _authors(raw):
    try:
        names = json.loads(raw) if raw else []
    except (ValueError, TypeError):
        return []
    return names if isinstance(names, list) and all(isinstance(s, str) for s in names) else []


def _sources(paper, corrections, document, discovery_url, record):
    kind = document.get("kind")
    sources = ["local" if kind == "upload" else kind, paper["id"].partition(":")[0]]
    if corrections.get("arxiv_id", catalog.arxiv_id_for(paper)):
        sources.append("arxiv")
    if paper.get("openreview_forum"):
        sources.append("openreview")
    if paper.get("openalex_id"):
        sources.append("openalex")
    if _feed_source(paper, record) == "crossref":
        sources.append("crossref")
    for url in (discovery_url, paper.get("source_url")):
        if not url:
            continue
        try:
            host = urlsplit(url).hostname or ""
        except ValueError:
            continue
        for domain in ("arxiv.org", "openreview.net", "openalex.org"):
            if host == domain or host.endswith("." + domain):
                sources.append(domain.split(".")[0])
    return list(dict.fromkeys(s for s in sources if isinstance(s, str) and s in SOURCES
                              and not (s == "openalex" and paper.get("openalex_matches_catalog") is False))) or ["other"]


def enrich(db, papers):
    """Augment the response in place. Never create citekeys or alter stored metadata."""
    if not papers:
        return papers
    ids = list(dict.fromkeys(p["id"] for p in papers))
    with closing(catalog._connect(db)) as conn:
        conn.execute("BEGIN")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}

        def values(table, field, key="paper_id"):
            rows = {}
            if table in tables:
                for i in range(0, len(ids), 500):
                    batch = ids[i:i+500]
                    marks = ",".join("?" for _ in batch)
                    for row in conn.execute(f"SELECT {key},{field} FROM {table} WHERE {key} IN ({marks})", batch):
                        rows[row[0]] = row[1] if len(row) == 2 else row[1:]
            return rows

        edits = values("bibliography", "corrections", "source_id")
        documents = values("paper_fulltext", "source,document_id")
        links = values("paper_discovery", "source_url,reason,authors")
        works = values("paper_openalex", "authors")
        feed = values("frontier_records", "content")

    configured = _profile_venues()
    for paper in papers:
        pid = paper["id"]
        corrections = _object(edits.get(pid))
        venue = corrections.get("venue", paper.get("venue")) or ""
        if venue == "本地上传":
            venue = ""
        record = _object(feed.get(pid))
        url, reason, stored = links.get(pid, (None, None, None))
        pmid_url = catalog.pubmed_url(pid)
        names = _authors(stored) if not pmid_url or url == pmid_url else []
        if not names and paper.get("openalex_matches_catalog") is True:
            names = _authors(works.get(pid))
        source, doc_id = documents.get(pid, (None, None))
        if not names and "authors" not in corrections and doc_id and paper_store.SHA256.fullmatch(doc_id):
            try:
                names = list(_pdf_authors(db, doc_id))
            except (ValueError, OSError):
                pass  # Missing files should not hide the catalog entry.
        corrected = corrections.get("authors", names)
        paper["authors"] = (corrected if isinstance(corrected, list) and
                            all(isinstance(s, str) for s in corrected) else names)
        metadata = paper
        if url and url == pmid_url:
            metadata = dict(paper, pubmed={"reason":reason})
        elif pid.partition(":")[0] in REFERENCE_NAMES:
            metadata = dict(paper, discovery={"reason":reason})
        kind = classify(venue, metadata, record, configured=configured)
        if corrections.get("type") in TYPES:
            kind = corrections["type"]  # Even an explicit 'misc' overrides an inferred type.
        sources = _sources(paper, corrections, _object(source), url, record)
        paper.update(publication_type=kind, publication_venue=venue,
                     publication_year=corrections.get("year", paper.get("year")) or None,
                     source=sources[0], sources=sources)
    return papers


def filter_papers(papers, params):
    """Combine inclusive year bounds and exact facets with a venue substring."""
    def invalid(message):
        raise catalog.CatalogProblem(422, "invalid_filter", message)

    def text(key):
        value = params.get(key, "")
        if not isinstance(value, str):
            invalid("筛选条件格式无效。")
        return value.strip().casefold()

    def year(key):
        value = params.get(key, "")
        raw = str(value) if type(value) is int else text(key)
        if raw and not re.fullmatch(r"[1-9][0-9]{3}", raw):
            invalid("年份应为四位数字或留空。")
        return int(raw) if raw else None

    kind, source, venue = text("publication_type"), text("source"), text("venue")
    start, end = year("year_from"), year("year_to")
    if kind and kind not in TYPES:
        invalid("请选择有效的出版类型。")
    if source and source not in SOURCES:
        invalid("请选择有效的论文来源。")
    if start and end and start > end:
        invalid("起始年份不能晚于结束年份。")
    return [p for p in papers if (not kind or kind == p["publication_type"])
            and (not source or source in p["sources"])
            and (not venue or venue in p["publication_venue"].casefold())
            and (not start or (p["publication_year"] or 0) >= start)
            and (not end or (p["publication_year"] or 10000) <= end)]
