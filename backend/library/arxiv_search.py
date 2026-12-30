"""Explicit arXiv queries and opt-in saves. Searching never writes to the catalog."""

import json
import re
import time
from collections import OrderedDict
from contextlib import closing
from copy import deepcopy
from datetime import date
from http.client import HTTPException
from pathlib import Path
from threading import Lock
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from . import discovery, frontier, init_catalog, paper_store
from .materials import Problem


PAGE_SIZE = 10
MAX_PAGE = 30000 // PAGE_SIZE
_ATOM = "{http://www.w3.org/2005/Atom}"
_TOTAL = "{http://a9.com/-/spec/opensearch/1.1/}totalResults"
_API = "https://export.arxiv.org/api/query?"
_ABSTRACT = "https://arxiv.org/abs/"
_DATACITE = "https://api.datacite.org/dois"
_DOI_PREFIX = "10.48550/arxiv."
_LINK = re.compile(r"(?:https?://)?(?:(?:www|export)\.)?arxiv\.org/(?:abs|pdf|html)/"
                   r"([^?#\s]+?)(?:\.pdf)?/?(?:[?#].*)?", re.I)
_ERRORS = (OSError, HTTPException, ElementTree.ParseError, ValueError, LookupError)
_METADATA_ERRORS = _ERRORS + (AttributeError, TypeError)
_CACHE_SECONDS = 15 * 60
_pages = OrderedDict()
_cache_lock = Lock()
_network_lock = Lock()
_last_request = None
_retry_after = 0


def _identifier(value):
    match = _LINK.fullmatch(value)
    raw = match[1] if match else re.sub(r"^arxiv:\s*", "", value, flags=re.I)
    identifier = init_catalog.ARXIV_ID.fullmatch(raw)
    return identifier[1].lower() if identifier else None


def _query(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 300:
        raise Problem(422, "invalid_query", "请输入不超过 300 个字符的关键词、作者或 arXiv 编号。")
    value = " ".join(value.split())
    identifier = _identifier(value)
    if identifier:
        return {"id_list": identifier}
    if "://" in value or re.match(r"^(?:arxiv:|(?:www\.|export\.)?arxiv\.org/)", value, re.I):
        raise Problem(422, "invalid_arxiv_id", "请检查 arXiv 编号或论文链接，例如 1706.03762。")

    field = "all"
    prefix = re.match(r"^(ti|title|标题|au|author|作者)\s*[:：]\s*", value, re.I)
    if prefix:
        field = "au" if prefix[1].lower() in ("au", "author", "作者") else "ti"
        value = value[prefix.end():]
    if not re.search(r"\w", value):
        raise Problem(422, "invalid_query", "请输入有效的检索词。")
    # Individual keywords need not be adjacent. Preserve quoted phrases and full names.
    terms = [value] if field == "au" else re.findall(r'"[^"]+"|[^\s"]+', value)
    words = []
    for term in terms:
        word = term.replace('"', "").replace("\\", " ").strip()
        if re.search(r"\w", word):
            words.append(word)
    return dict(field=field, words=tuple(words))


def _arxiv_params(query, start, sort):
    if "id_list" in query:
        return query
    literals = [word if re.fullmatch(r"[\w.-]+", word) else f'"{word}"' for word in query["words"]]
    expression = " AND ".join(f'{query["field"]}:{literal}' for literal in literals)
    return dict(search_query=expression, start=start, max_results=PAGE_SIZE,
                sortBy="submittedDate" if sort == "newest" else "relevance", sortOrder="descending")


def _read(url, accept, timeout=8):
    request = Request(url, headers={"Accept": accept, "User-Agent": "YanXi/1.0 (literature search)"})
    with urlopen(request, timeout=timeout) as response:
        raw = response.read(2_000_001)
    if len(raw) > 2_000_000:
        raise ValueError("metadata response too large")
    return raw


def _record(identifier, title, authors, abstract, published):
    return dict(id="arxiv:" + identifier, arxiv_id=identifier, venue="arXiv",
                source_url=_ABSTRACT + identifier, title=" ".join(title.split()),
                authors=[" ".join(a.split()) for a in authors if a and a.strip()],
                abstract=" ".join((abstract or "").split()), date=published, year=int(published[:4]))


def _parse(raw, expected, start):
    if b"<!DOCTYPE" in raw.upper():
        raise ValueError("unexpected XML declaration")
    feed = ElementTree.fromstring(raw)
    if feed.tag != _ATOM + "feed":
        raise ValueError("not an Atom feed")
    rows = {}
    entries = feed.findall(_ATOM + "entry")
    for entry in entries:
        link = (entry.findtext(_ATOM + "id") or "").strip()
        if "/api/errors" in link:
            raise ValueError("arXiv query error")
        identifier = _identifier(link) if _LINK.fullmatch(link) else None
        title = entry.findtext(_ATOM + "title") or ""
        if not identifier or (expected and expected != identifier) or not title.strip():
            continue
        try:
            published = date.fromisoformat((entry.findtext(_ATOM + "published") or "")[:10])
        except ValueError:
            continue
        authors = entry.findall(_ATOM + "author/" + _ATOM + "name")
        rows[identifier] = _record(identifier, title, [a.text for a in authors],
                                   entry.findtext(_ATOM + "summary"), published.isoformat())
        if len(rows) == PAGE_SIZE:
            break
    if entries and not rows:
        raise ValueError("unusable arXiv entries")
    total = int(feed.findtext(_TOTAL, str(start + len(rows))))
    return dict(items=list(rows.values()), total=total, has_more=bool(rows) and not expected
                and start + PAGE_SIZE < min(total, 30000))


def _fallback(db, identifier):
    """Never make a placeholder paper out of an unverified number."""
    pid = "arxiv:" + identifier
    known = discovery.find_record(db, pid)
    if not known:
        known = next((p for p in _local_records(db) if init_catalog.arxiv_id_for(p) == identifier), None)
    if known and known.get("year") and init_catalog.arxiv_id_for(known) == identifier:
        item = _record(identifier, known["title"], known.get("authors") or [], known.get("abstract"),
                       str(known["year"]))
        item.update(local_fallback=True, abstract_source_url=known.get("abstract_source_url") or known.get("source_url"))
        return item, "arXiv 暂时不可用，已按编号从本地目录读取题录。"

    source = _DATACITE + "/" + _DOI_PREFIX + identifier
    item = _datacite_record(json.loads(_read(source, "application/json"))["data"])
    if item["arxiv_id"] != identifier:
        raise ValueError("unconfirmed DOI")
    return item, "arXiv 暂时不可用，已通过 DataCite 核对该编号的题录。"


def _datacite_record(record):
    # Only accept canonical arXiv DOIs. Never use a remote result's URL for downloads.
    doi = record["id"].lower()
    identifier = doi.removeprefix(_DOI_PREFIX)
    if (not doi.startswith(_DOI_PREFIX) or not init_catalog.ARXIV_ID.fullmatch(identifier)
            or _identifier(identifier) != identifier):
        raise ValueError("not an arXiv DOI")
    attrs = record["attributes"]
    title = attrs["titles"][0]["title"]
    year = str(attrs["publicationYear"])
    if not title.strip() or not re.fullmatch(r"[1-9]\d{3}", year):
        raise ValueError("missing title or year")
    abstract = next((d.get("description") for d in attrs.get("descriptions") or []
                     if d.get("descriptionType") == "Abstract"), "")
    item = _record(identifier, title, [a.get("name") for a in attrs.get("creators") or []], abstract, year)
    item["abstract_source_url"] = _DATACITE + "/" + doi
    return item


def _datacite_page(field, words, start, sort):
    if start >= 10000:
        raise ValueError("DataCite page out of range")
    # User input is already stripped of double quotes and backslashes in _query.
    if field == "au":
        # The DOI index commonly stores "family, given" instead of "given family".
        names = re.findall(r"[^\s,]+", words[0])
        expression = "creators.name:(" + " AND ".join(f'"{name}"' for name in names) + ")"
    elif field == "ti":
        expression = " AND ".join(f'titles.title:"{word}"' for word in words)
    else:
        expression = " AND ".join(
            f'(titles.title:"{word}"^4 OR descriptions.description:"{word}" OR creators.name:"{word}")'
            for word in words)
    params = {"prefix": "10.48550", "query": expression,
              "sort": "-created" if sort == "newest" else "relevance",
              "page[size]": PAGE_SIZE, "page[number]": start // PAGE_SIZE + 1,
              "fields[dois]": "titles,creators,descriptions,publicationYear"}
    raw = _read(_DATACITE + "?" + urlencode(params), "application/json", timeout=7)
    result = json.loads(raw)
    total, records = result["meta"]["total"], result["data"]
    if type(total) is not int or total < 0 or not isinstance(records, list):
        raise ValueError("invalid DataCite result")
    rows = {}
    for record in records[:PAGE_SIZE]:
        try:
            item = _datacite_record(record)
        except _METADATA_ERRORS:
            continue
        rows[item["id"]] = item
    if not rows and (records or total > start):
        raise ValueError("no verified arXiv DOIs")
    notice = "arXiv 接口暂不可用，已改用 DataCite 收录的 arXiv 题录"
    notice += "，按题录登记时间排序。" if sort == "newest" else "。"
    return dict(items=list(rows.values()), total=total, has_more=start + PAGE_SIZE < min(total, 10000),
                source="datacite", notice=notice)


def _request_page(db, query, start, sort, source=None):
    global _last_request, _retry_after
    identifier = query.get("id_list")
    # A page number is meaningful only within one provider's ranking.
    if source in (None, "arxiv") and time.monotonic() >= _retry_after:
        url = _API + urlencode(_arxiv_params(query, start, sort))
        if _last_request is not None:
            time.sleep(max(0, 3 - (time.monotonic() - _last_request)))
        _last_request = time.monotonic()
        try:
            return _parse(_read(url, "application/atom+xml", timeout=4), identifier, start)
        except _ERRORS as exc:
            if isinstance(exc, HTTPError) and exc.code == 429:
                delay = (exc.headers or {}).get("Retry-After", "")
                _retry_after = time.monotonic() + (max(3, int(delay)) if re.fullmatch(r"\d{1,8}", delay) else 60)
    if source == "arxiv":
        raise Problem(502, "arxiv_unavailable", "arXiv 暂时无法翻页，请稍后重试或重新检索。")
    if source != "local":
        try:
            if identifier:
                item, notice = _fallback(db, identifier)
                return dict(items=[item], total=1, has_more=False, notice=notice)
            return _datacite_page(query["field"], query["words"], start, sort)
        except _METADATA_ERRORS:
            pass
    if not identifier and source != "datacite":
        local = _local_page(db, query["field"], query["words"], start, sort)
        if local:
            return dict(local, source="local")
    if time.monotonic() < _retry_after:
        raise Problem(429, "arxiv_busy", "arXiv 正在限流，备用检索也未取得结果。请稍后重试。")
    raise Problem(502, "arxiv_unavailable", "暂时无法连接 arXiv 和 DataCite，请稍后重试或导入本地 PDF。")


def _cached(key, *, refresh_local=False):
    with _cache_lock:
        cached = _pages.get(key)
        if cached and time.monotonic() - cached[0] < _CACHE_SECONDS:
            if refresh_local and cached[1].get("source") == "local" and time.monotonic() - cached[0] > 30:
                return None
            return deepcopy(cached[1])
        _pages.pop(key, None)


def _page(db, query, page, sort, *, cached_only=False):
    # Serialize outbound queries and recheck the cache for concurrent duplicate submissions.
    key = (db, tuple(query.items()), page, sort)
    result = _cached(key, refresh_local=not cached_only and page == 1)
    if cached_only and result is None:
        raise Problem(409, "expired_result", "上次检索结果已过期，请重新检索。")
    if result is None:
        if not _network_lock.acquire(timeout=5):
            raise Problem(429, "arxiv_busy", "其他 arXiv 检索正在进行，请稍后重试。")
        try:
            result = _cached(key, refresh_local=page == 1)
            if result is None:
                first = _cached((db, key[1], 1, sort)) if page > 1 else None
                source = first.get("source", "arxiv") if first else None
                result = _request_page(db, query, (page - 1) * PAGE_SIZE, sort, source)
                with _cache_lock:
                    if page == 1:
                        for old in list(_pages):
                            if old[:2] == key[:2] and old[3] == sort:
                                _pages.pop(old)
                    _pages[key] = time.monotonic(), deepcopy(result)
                    if len(_pages) > 32:
                        _pages.popitem(last=False)
        finally:
            _network_lock.release()
    # Recompute local state on every view, even for cached results.
    personal = discovery.personal_ids(db, result["items"], match_title=False)
    trash = discovery.personal_ids(db, result["items"], match_title=False, trashed=True)
    with closing(init_catalog._connect(db)) as conn:
        states = dict(conn.execute("SELECT id,status FROM papers"))
        for item in result["items"]:
            pid = personal.get(item["id"])
            plan = _enrichment(conn, item) if pid and pid.startswith("local:") else None
            item.update(personal_id=pid, status=states.get(pid), in_trash=not pid and item["id"] in trash, has_fulltext=bool(pid and paper_store.has_fulltext(db, pid)),
                        can_enrich=bool(plan and plan[0] == pid))
    return dict(result, page=page)


def _resolve(db, data):
    if (not isinstance(data, dict) or not isinstance(data.get("id"), str)
            or set(data) - {"id", "enrich", "restore"} or data.get("enrich", True) is not True
            or type(data.get("restore", False)) is not bool or ("restore" in data and "enrich" in data)):
        raise Problem(422, "invalid_result", "请选择检索结果中的论文。")
    with _cache_lock:
        now = time.monotonic()
        for key, (created, result) in reversed(_pages.items()):
            if key[0] == db and now - created < _CACHE_SECONDS:
                for row in result["items"]:
                    if row["id"] == data["id"]:
                        return deepcopy(row)
    raise Problem(409, "expired_result", "未找到该论文或检索结果已过期，请重新搜索。")


def _local_records(db):
    """Search only this workspace's saved catalog, recommendations and latest frontier edition."""
    trashed = set()
    with closing(init_catalog._connect(db)) as conn:
        for row in conn.execute("""
            SELECT t.trashed_at, p.arxiv_id, p.doi, p.title, p.short_name, p.year,
                   COALESCE(NULLIF(d.authors, '[]'), o.authors) AS authors,
                   COALESCE(NULLIF(d.abstract, ''), o.abstract) AS abstract,
                   CASE WHEN d.abstract <> '' THEN d.source_url ELSE o.source_url END AS source_url
            FROM papers p LEFT JOIN paper_trash t ON t.paper_id=p.id
            LEFT JOIN paper_discovery d ON d.paper_id=p.id
            LEFT JOIN paper_openalex o ON o.paper_id=p.id AND o.matches_catalog=1
                AND o.openalex_id IN (p.openalex_id, 'https://openalex.org/' || p.openalex_id)
            WHERE p.arxiv_id IS NOT NULL OR p.doi LIKE '10.48550/arxiv.%' ORDER BY p.id
        """):
            if row["trashed_at"] is not None:
                trashed.add(init_catalog.arxiv_id_for(row))
                continue
            try:
                authors = json.loads(row["authors"] or "[]")
            except ValueError:
                authors = []
            yield dict(row, authors=authors if isinstance(authors, list) else [])
    for records in (discovery.recommendations().values(), frontier.get_feed(db, refresh=False)["items"]):
        for record in records:
            if init_catalog.arxiv_id_for(record) not in trashed:
                yield record


def _local_page(db, field, words, start, sort):
    terms = [word.casefold() for word in words]
    phrase = " ".join(terms)
    if not phrase:
        return None
    found = {}
    for record in _local_records(db):
        aid = init_catalog.arxiv_id_for(record)
        title = (record.get("title") or "").strip()
        year = str(record.get("year"))
        if not aid or aid in found or not title or not re.fullmatch(r"[1-9]\d{3}", year):
            continue
        short = record.get("short_name") or ""
        authors = [name for name in record.get("authors") or [] if isinstance(name, str)]
        abstract = record.get("abstract") or ""
        headings = [short.casefold(), title.casefold()]
        names = [name.casefold() for name in authors]
        primary = names if field == "au" else headings
        fields = headings + names + [abstract.casefold()] if field == "all" else primary
        if not all(any(word in text for text in fields) for word in terms):
            continue
        item = _record(aid, title, authors, abstract, year)
        item.update(local_fallback=True, short_name=short,
                    abstract_source_url=record.get("abstract_source_url") or record.get("source_url"))
        rank = (phrase not in primary, not any(text.startswith(phrase) for text in primary),
                not all(any(word in text for text in primary) for word in terms))
        found[aid] = (rank if sort == "relevance" else (), -item["year"], aid, item)
    if start >= len(found):
        return None
    rows = sorted(found.values())[start:start + PAGE_SIZE]
    return dict(items=[row[-1] for row in rows], total=len(found), has_more=start + PAGE_SIZE < len(found),
                notice="在线检索暂不可用，仅显示本地论文库和推荐缓存中带 arXiv 编号的匹配结果。")


def _enrichment(conn, item):
    """Plan missing fields only for an unambiguous, active upload with a matching stamp."""
    if item.get("local_fallback"):
        return None
    aid = item["arxiv_id"]
    rows = conn.execute("""
        SELECT p.id, p.arxiv_id, p.year, p.venue, p.title, p.short_name, t.trashed_at,
               d.authors, d.abstract, d.source_url, o.authors AS oa_authors, o.abstract AS oa_abstract
        FROM papers p LEFT JOIN paper_trash t ON t.paper_id=p.id
        LEFT JOIN paper_discovery d ON d.paper_id=p.id
        LEFT JOIN paper_openalex o ON o.paper_id=p.id AND o.matches_catalog=1
        WHERE p.id=? OR lower(p.arxiv_id)=? OR lower(p.arxiv_id) GLOB ?
           OR lower(p.doi)=? OR lower(p.doi) GLOB ?
    """, (item["id"], aid, aid + "v[0-9]*", _DOI_PREFIX + aid, _DOI_PREFIX + aid + "v[0-9]*")).fetchall()
    if len(rows) != 1:
        return None
    row = rows[0]
    pid = row["id"]
    if row["trashed_at"] is not None or not pid.startswith("local:") or _identifier(row["arxiv_id"] or "") != aid:
        return None
    edits = {}
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bibliography'").fetchone():
        saved = conn.execute("SELECT corrections FROM bibliography WHERE source_id=?", (pid,)).fetchone()
        if saved:
            try:
                edits = json.loads(saved[0])
            except (TypeError, ValueError):
                return None
            if not isinstance(edits, dict):
                return None
    corrected = edits.get("arxiv_id", aid)
    if not isinstance(corrected, str) or _identifier(corrected) != aid:
        return None

    fields = {}
    placeholder = row["venue"].strip() in ("", "本地上传")
    if placeholder and "venue" not in edits:
        fields["venue"] = "arXiv"
    if not row["year"] and "year" not in edits:
        fields["year"] = item["year"]
    if ("title" not in edits and row["title"] != item["title"]
            and (not row["title"].strip() or (placeholder and row["title"] == row["short_name"]))):
        fields["title"] = item["title"]
    # The two fields share a provenance URL. Never assign a new provenance to
    # an existing author list or abstract that came from an unknown source.
    source = item.get("abstract_source_url") or item["source_url"]
    missing_authors = (row["authors"] or "").strip() in ("", "[]")
    empty = not row["source_url"] and missing_authors and not row["abstract"]
    if empty or row["source_url"] == source:
        if (item["authors"] and "authors" not in edits
                and missing_authors and (row["oa_authors"] or "").strip() in ("", "[]")):
            fields["authors"] = json.dumps(item["authors"], ensure_ascii=False)
        if item["abstract"] and not row["abstract"] and not row["oa_abstract"]:
            fields["abstract"] = item["abstract"]
        if ("abstract" in fields or "authors" in fields) and not row["source_url"]:
            fields["source_url"] = source
    return (pid, fields) if fields else None


def _enrich(db, item):
    with closing(init_catalog._connect(db)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        plan = _enrichment(conn, item)
        if not plan:
            raise Problem(409, "cannot_enrich", "没有可安全补全的题录字段，请刷新检索结果。")
        pid, fields = plan
        # The field names below are constants, never supplied by the client or the feed.
        for table, key, allowed in (("papers", "id", ("title", "venue", "year")),
                                    ("paper_discovery", "paper_id", ("authors", "abstract", "source_url"))):
            changes = {name: fields[name] for name in allowed if name in fields}
            if not changes:
                continue
            if table == "paper_discovery":
                conn.execute("INSERT OR IGNORE INTO paper_discovery(paper_id) VALUES (?)", (pid,))
            assignments = ", ".join(f"{name}=?" for name in changes)
            conn.execute(f"UPDATE {table} SET {assignments} WHERE {key}=?", (*changes.values(), pid))
        return dict(init_catalog._get_paper(conn, pid), is_public=False,
                    enriched_fields=[name for name in fields if name != "source_url"])


def route(db, method, rest, params, data):
    db = Path(db).resolve()
    if not rest and method == "GET":
        query = _query(params.get("q"))
        page, sort = str(params.get("page", "1")), params.get("sort", "relevance")
        if not re.fullmatch(r"[1-9][0-9]{0,3}", page) or int(page) > MAX_PAGE:
            raise Problem(422, "invalid_page", "页码超出范围，请缩小检索范围。")
        if sort not in ("relevance", "newest"):
            raise Problem(422, "invalid_sort", "请选择相关度或最新发布。")
        if "id_list" in query:
            if page != "1":
                raise Problem(422, "invalid_page", "按编号查询只有一页。")
            sort = "relevance"
        return 200, _page(db, query, int(page), sort, cached_only=params.get("cached_only") == "1")
    if not rest and method == "POST":
        item = _resolve(db, data)
        if data.get("enrich"):
            return 200, _enrich(db, item)
        with closing(init_catalog._connect(db)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            pid = discovery.matching_id(conn, item, match_title=False)
            paper = discovery.save_search_result(conn, item, pid, restore=data.get("restore", False))
        paper["has_fulltext"] = paper_store.has_fulltext(db, paper["id"])
        return 200, paper
    raise Problem(404, "not_found", "接口不存在。")
