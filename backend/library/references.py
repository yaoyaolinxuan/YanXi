"""Explicit searches and imports. Only server-side result snapshots can be saved."""
from collections import OrderedDict
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from secrets import token_urlsafe
from threading import Lock
from time import monotonic

from . import (arxiv_search, discovery, init_catalog as catalog, metadata_sources, paper_store,
               publication, pubmed_search, reference_export, zotero_local)
from .materials import Problem

_results = OrderedDict()
_guard = Lock()
_TTL = 900


def _invalid():
    raise Problem(422, "invalid_reference", "请检查检索条件或重新选择题录。")


def _cache(db, result):
    items = result["items"]
    with closing(catalog._connect(db)) as conn:
        conn.execute("BEGIN")
        discovery.identify_results(conn, items)
    available = paper_store.available_documents(db)
    with _guard:
        now = monotonic()
        for item in items:
            item.update(token=token_urlsafe(24),
                        has_fulltext=not item["in_trash"] and item["personal_id"] in available)
            _results[item["token"]] = now, db, deepcopy(item)
        while _results and (len(_results) > 1000 or now - next(iter(_results.values()))[0] >= _TTL):
            _results.popitem(last=False)
    return result


def _resolve(db, data):
    token = data.get("token")
    if not isinstance(token, str):
        _invalid()
    with _guard:
        found = _results.get(token)
        if not found or found[1] != db or monotonic() - found[0] >= _TTL:
            raise Problem(409, "expired_result", "这条结果已过期，请重新检索或重新选择文件。")
        return deepcopy(found[2])


def _metadata(record):
    return dict(id=record["id"], title=record["title"], short_name=record["title"],
                year=record.get("year") or 0, venue=record.get("venue") or "", doi=record.get("doi"),
                is_classic=False, status="unread", arxiv_id=record.get("arxiv_id"),
                openreview_forum=None, openalex_id=None)


def _match(conn, row):
    discovery.identify_results(conn, [row])
    if row["ambiguous"]:
        raise Problem(409, "ambiguous_result", "多个题录含相同编号，请先核对论文库。")
    return row["personal_id"]


def _save(db, data):
    if set(data) - {"token", "restore"} or type(data.get("restore", False)) is not bool:
        _invalid()
    row = _resolve(db, data)
    name = publication.REFERENCE_NAMES[row["id"].partition(":")[0]]
    kind = publication.REFERENCE_TYPES.get(row.get("publication_type"))
    row["reason"] = name + (" · " + kind if kind else "")
    with closing(catalog._connect(db)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        pid = _match(conn, row)
        saved = discovery.save_search_result(conn, row, pid, restore=data.get("restore", False),
                                             make_paper=_metadata)
    saved["has_fulltext"] = paper_store.has_fulltext(db, saved["id"])
    return saved


def _pdf(db, data):
    row = _resolve(db, data)
    original_id = row.get("personal_id")
    key = data.get("attachment")
    destination = data.get("destination", "library")
    if (set(data) - {"token", "attachment", "destination"} or destination not in ("library", "reading")
            or not row.get("zotero_key")
            or not any(key == a["key"] for a in row.get("attachments", []))):
        _invalid()
    with closing(catalog._connect(db)) as conn:
        conn.execute("BEGIN")
        pid = _match(conn, row)
    if not pid:
        raise Problem(409, "not_saved", "请先将题录保存到论文库。")
    if row["in_trash"]:
        raise Problem(409, "in_trash", "论文已在回收站，请先确认恢复。")
    if paper_store.has_fulltext(db, pid):
        raise Problem(409, "has_fulltext", "论文已有本机全文，已保留原件。")
    if original_id and original_id != pid:
        raise Problem(409, "zotero_changed", "匹配的论文已更改，请重新检索。")
    intent = paper_store.import_intent(db, destination)
    body, filename = zotero_local.fetch_pdf(row["zotero_key"], key, expected=row)
    task = paper_store.enqueue_import(db, body, filename=filename, paper_id=pid, zotero=True,
                                      destination=destination, revision=intent["revision"])
    return dict(task, task_id=task["id"])


def _search(db, data):
    provider = data.get("provider")
    q, page, sort = data.get("q"), data.get("page", 1), data.get("sort", "relevance")
    if (set(data) - {"provider", "q", "page", "sort"} or not isinstance(q, str)
            or not 0 < len(q.strip()) <= 300 or type(page) is not int or not 1 <= page <= 1000
            or sort not in ("relevance", "newest") or not isinstance(provider, str)):
        _invalid()
    params = dict(q=q.strip(), page=page, sort=sort)
    if provider == "arxiv":
        return arxiv_search.route(db, "GET", [], params, {})[1]
    if provider == "pubmed":
        return pubmed_search.route(db, "POST", ["search"], {}, params)[1]
    if provider not in ("crossref", "wos", "ieee"):
        _invalid()
    result = metadata_sources.search(provider, q.strip(), page, sort)
    for row in result["items"]:
        for key, value in discovery._keys(row):
            if key == "arxiv":
                row["arxiv_id"] = value
    return _cache(db, result)


def route(db, method, rest, data, *, port=8780):
    db = Path(db).resolve()
    if method != "POST" or len(rest) != 1 or not isinstance(data, dict):
        raise Problem(404, "not_found", "接口不存在。")
    op = rest[0]
    if op == "sources":
        return 200, dict(available=dict(arxiv=True, pubmed=True, **metadata_sources.available()))
    if op == "search":
        return 200, _search(db, data)
    if op == "zotero-collections":
        return 200, dict(items=zotero_local.collections())
    if op == "zotero-search":
        return 200, _cache(db, zotero_local.search(data.get("q", ""), data.get("page", 1),
                                                  data.get("collection", "")))
    if op == "zotero-file":
        return 200, _cache(db, zotero_local.parse_records(data.get("rows")))
    if op == "save":
        return 200, _save(db, data)
    if op == "zotero-pdf":
        return 202, _pdf(db, data)
    if op == "csl":
        return 200, dict(items=reference_export.csl(db, data.get("ids")))
    if op == "obsidian-vaults":
        return 200, reference_export.vaults()
    if op in ("obsidian-preview", "obsidian-create"):
        if set(data) - {"id", "vault", "revision"}:
            _invalid()
        return 200, reference_export.card(db, data.get("id"), data.get("vault", ""),
                                          create=op == "obsidian-create", revision=data.get("revision"),
                                          port=port)
    raise Problem(404, "not_found", "接口不存在。")
