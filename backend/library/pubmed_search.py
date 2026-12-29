"""User-initiated PubMed metadata searches. No full-text retrieval or background sync."""
import json
import os
import re
from collections import OrderedDict
from contextlib import closing
from copy import deepcopy
from http.client import HTTPException
from pathlib import Path
from threading import Lock
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from . import discovery, init_catalog as catalog, paper_store
from .materials import Problem


PAGE_SIZE = 10
MAX_RESULTS = 10_000
_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
_PMID = re.compile("[1-9][0-9]{0,8}")
_SIZE_LIMIT = 4 * 1024 * 1024
_pages = OrderedDict()
_cache_lock = Lock()
_network_lock = Lock()
_last_request = None
_retry_after = 0


def _query(value):
    if (not isinstance(value, str) or len(value) > 300 or not re.search(r"\w", value)
            or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]", value)):
        raise Problem(422, "invalid_query", "请输入不超过 300 个字符的关键词或 PMID。")
    value = " ".join(value.split())
    match = re.fullmatch(r"(?:(?:PMID\s*[:：]?\s*)|https?://pubmed\.ncbi\.nlm\.nih\.gov/)?"
                         r"([1-9][0-9]{0,8})(?:\[pmid\]|/)?", value, re.I)
    if match:
        return match[1] + "[pmid]", match[1]
    if "://" in value or value.isdecimal() or re.match(r"^PMID\b", value, re.I):
        raise Problem(422, "invalid_pmid", "请检查 PMID 或 PubMed 题录链接。")
    return value, None


def _limited(seconds=30):
    global _retry_after
    _retry_after = max(_retry_after, monotonic() + seconds)
    return Problem(429, "pubmed_limited", "PubMed 正在限流，请稍后再试。")


def _invalid():
    return Problem(502, "pubmed_invalid", "PubMed 返回的题录无法核对，请稍后重试。")


def _request(name, **params):
    # Called under the process-wide network lock. Space both calls in a page, including retries.
    global _last_request
    if monotonic() < _retry_after:
        raise _limited(0)
    if _last_request is not None:
        delay = _last_request + .36 - monotonic()
        if delay > 0:
            sleep(delay)
    params.update(db="pubmed", tool="yanxireader")
    # Optional operator-provided contact. Never infer one from the machine or browser.
    contact = os.environ.get("YANXI_PUBMED_EMAIL", "")
    if re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", contact):
        params["email"] = contact
    request = Request(_BASE + name + ".fcgi", data=urlencode(params).encode("ascii"),
                      headers={"User-Agent": "YanXiReader/1.0"})
    _last_request = monotonic()
    try:
        with urlopen(request, timeout=8) as response:
            body = response.read(_SIZE_LIMIT + 1)
    except HTTPError as exc:
        if exc.code == 429:
            retry = (exc.headers or {}).get("Retry-After","")
            raise _limited(max(1,int(retry)) if re.fullmatch(r"[0-9]{1,7}", retry) else 30) from None
        if exc.code in {408, 504}:
            raise Problem(504, "pubmed_timeout", "PubMed 检索超时，请稍后重试。") from None
        raise Problem(502, "pubmed_unavailable", "PubMed 服务暂时不可用，请稍后重试。") from None
    except (OSError, HTTPException) as exc:
        if isinstance(getattr(exc, "reason", exc), TimeoutError):
            raise Problem(504, "pubmed_timeout", "PubMed 检索超时，请稍后重试。") from None
        raise Problem(503, "pubmed_offline", "当前离线或无法连接 PubMed，请检查网络。") from None
    if len(body) > _SIZE_LIMIT:
        raise _invalid()
    if b"rate limit exceeded" in body[:300].lower() and body.lstrip().startswith(b"{"):
        raise _limited()
    return body


def _text(node):
    return " ".join("".join(node.itertext()).split()) if node is not None else ""


def _article(node):
    book = node.tag == "PubmedBookArticle"
    citation = node.find("BookDocument" if book else "MedlineCitation")
    if citation is None:
        return None
    pmid = _text(citation.find("PMID"))
    if not _PMID.fullmatch(pmid):
        return None
    values = node.findall("./PubmedData/ArticleIdList/ArticleId") if not book else citation.findall("ArticleIdList/ArticleId")
    ids = {child.get("IdType"): _text(child) for child in values}
    if ids.get("pubmed",pmid) != pmid:
        return None
    item = citation if book else citation.find("Article")
    if item is None:
        return None
    venue = (_text(item.find("Book/BookTitle")) if book else
             _text(item.find("Journal/Title")) or _text(item.find("Journal/ISOAbbreviation")))
    title = _text(item.find("ArticleTitle")) or _text(item.find("VernacularTitle")) or (venue if book else "")
    date = item.find("Book/PubDate" if book else "Journal/JournalIssue/PubDate")
    year = (_text(date.find("Year")) or _text(date.find("MedlineDate"))) if date is not None else ""
    parsed = re.search(r"\b([1-9][0-9]{3})\b", year or _text(item.find("ArticleDate/Year")))
    authors = []
    for author in item.findall("AuthorList/Author"):
        if author.get("ValidYN") == "N":
            continue
        name = _text(author.find("CollectiveName")) or " ".join(filter(None, [
            _text(author.find("ForeName")) or _text(author.find("Initials")),
            _text(author.find("LastName")), _text(author.find("Suffix"))]))
        if name:
            authors.append(name)
    sections = []
    for part in item.findall("Abstract/AbstractText"):
        label, text = part.get("Label"), _text(part)
        if text:
            sections.append(f"{label}: {text}" if label else text)
    if note := _text(item.find("Abstract/CopyrightInformation")):
        if sections:
            sections.append(note)
    kinds = {_text(n) for n in item.findall("PublicationTypeList/PublicationType")}
    reason = ("PubMed · 图书" if book else "PubMed · 预印本" if "Preprint" in kinds else
              "PubMed · 期刊论文" if "Journal Article" in kinds and venue else "PubMed")
    doi = ids.get("doi") or next((_text(n) for n in item.findall("ELocationID[@EIdType='doi']")
                                  if n.get("ValidYN", "Y") == "Y"), "")
    doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", doi, flags=re.I)
    if len(doi) > 512 or not re.fullmatch(r"10\.[0-9]{4,9}/[^\s<>]+", doi):
        doi = None
    pmc = ids.get("pmc", "")
    pmc_url = f"https://pmc.ncbi.nlm.nih.gov/articles/{pmc}/" if re.fullmatch(r"PMC[1-9][0-9]*", pmc) else None
    pid = "pubmed:" + pmid
    return dict(id=pid, pmid=pmid, title=title, authors=authors, venue=venue,
                abstract="\n".join(sections), year=int(parsed[1]) if parsed else None, doi=doi,
                source_url=catalog.pubmed_url(pid), reason=reason, pmc_url=pmc_url)


def _online(term, pmid, start, sort):
    raw = _request("esearch", term=term, retstart=start, retmax=PAGE_SIZE,
                   sort="pub_date" if sort == "newest" else "relevance", retmode="json")
    try:
        result = json.loads(raw)["esearchresult"]
        if result.get("ERROR") or result.get("error"):
            raise _invalid()
        total, ids = int(result["count"]), result["idlist"]
        if (not isinstance(ids,list) or len(ids) > PAGE_SIZE or total < 0 or
                int(result.get("retstart",start)) != start or
                not all(isinstance(i,str) and _PMID.fullmatch(i) for i in ids) or
                len(set(ids)) != len(ids) or total < len(ids) or (not ids and total > start)
                or (pmid and ids and ids != [pmid])):
            raise _invalid()
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        raise _invalid() from None
    records = {}
    notices = []
    if ids:
        raw = _request("efetch", id=",".join(ids), retmode="xml")
        if b"<!ENTITY" in raw:
            raise _invalid()
        try:
            root = ElementTree.fromstring(raw)
        except (ElementTree.ParseError, ValueError, LookupError):
            raise _invalid() from None
        if root.tag != "PubmedArticleSet" or root.find("ERROR") is not None:
            raise _invalid()
        for node in root:
            if node.tag in ("PubmedArticle", "PubmedBookArticle"):
                row = _article(node)
                if row and row["pmid"] in ids:
                    records[row["pmid"]] = row
    items = [records.get(i) or dict(pmid=i,id="pubmed:"+i,title="",authors=[],abstract="",
                                   source_url=catalog.pubmed_url("pubmed:"+i)) for i in ids]
    if any(not all(row.get(k) for k in ("title","year","authors","abstract","venue")) for row in items):
        notices.append("部分题录信息缺失，可在 PubMed 查看。")
    if total > MAX_RESULTS:
        notices.append("可浏览前 10,000 条，建议缩小检索范围。")
    return dict(items=items, total=total, has_more=start+PAGE_SIZE < min(MAX_RESULTS,total),
                source="pubmed", notice=" ".join(notices))


def _local(db, term, pmid, start, sort, failure):
    """Plain keyword fallback within active, explicitly saved PubMed records only."""
    matches = []
    words = term.replace('"',"").casefold().split()
    with closing(catalog._connect(db)) as conn:
        for row in conn.execute("""
            SELECT p.id,p.title,p.year,p.venue,p.doi,d.authors,d.abstract,d.source_url,d.reason
            FROM papers p JOIN paper_discovery d ON d.paper_id=p.id
            LEFT JOIN paper_trash t ON t.paper_id=p.id
            WHERE p.id LIKE 'pubmed:%' AND t.paper_id IS NULL
        """):
            pid = row["id"]
            if not row["source_url"] or row["source_url"] != catalog.pubmed_url(pid):
                continue
            terms = " ".join(str(value or "") for value in row).casefold()
            if pmid and pid != "pubmed:" + pmid:
                continue
            if not pmid and not all(w in terms for w in words):
                continue
            try:
                names = json.loads(row["authors"] or "[]")
            except ValueError:
                names = []
            matches.append(dict(row,pmid=pid[7:],year=row["year"] or None,
                                authors=names if isinstance(names,list) else []))
    if not matches:
        raise failure
    matches.sort(key=lambda x: (0 if sort=="newest" else not all(w in x["title"].casefold() for w in words),
                                -(x["year"] or 0), x["id"]))
    return dict(items=matches[start:start+PAGE_SIZE], total=len(matches), source="local",
                notice=str(failure)+" 仅显示本地已保存的 PubMed 题录。", has_more=start+PAGE_SIZE<len(matches))


def _cached(key):
    with _cache_lock:
        cached = _pages.get(key)
        if cached and monotonic()-cached[0] < 900:
            return deepcopy(cached[1])
        _pages.pop(key,None)


def _search(db, data):
    term, pmid = _query(data.get("q"))
    page, sort = str(data.get("page",1)), data.get("sort","relevance")
    if (not re.fullmatch("[1-9][0-9]{0,3}",page) or int(page)*PAGE_SIZE > MAX_RESULTS
            or (pmid and page != "1")):
        raise Problem(422, "invalid_page", "页码超出范围，请缩小检索范围。")
    if sort not in ("relevance","newest"):
        raise Problem(422, "invalid_sort", "请选择相关性或最新发表。")
    page = int(page)
    start = (page-1)*PAGE_SIZE
    key = (db,term,sort,page)
    result = _cached(key)
    first = _cached((db,term,sort,1)) if page > 1 else result
    cached_only = data.get("cached_only") == "1"
    if first and first["source"] == "local" and (page > 1 or cached_only):
        result = _local(db,term,pmid,start,sort,Problem(409,"expired_result",first["failure"]))
    elif result is None or result["source"] == "local":
        if cached_only:
            raise Problem(409,"expired_result","上次检索结果已过期，请重新检索。")
        if not _network_lock.acquire(timeout=5):
            raise Problem(429,"pubmed_busy","其他 PubMed 检索正在进行，请稍后重试。")
        try:
            result = _cached(key)
            if result is None or result["source"] == "local":
                try:
                    result = _online(term,pmid,start,sort)
                except Problem as exc:
                    if page > 1 or exc.code == "pubmed_invalid":
                        raise
                    result = _local(db,term,pmid,start,sort,exc)
                    result["failure"] = str(exc)
                with _cache_lock:
                    if page == 1:
                        for old in list(_pages):
                            if old[:3] == key[:3]:
                                _pages.pop(old)
                    _pages[key] = monotonic(), deepcopy(result)
                    if len(_pages) > 32:
                        _pages.popitem(last=False)
        finally:
            _network_lock.release()
    with closing(catalog._connect(db)) as conn:
        conn.execute("BEGIN")
        discovery.identify_results(conn,result["items"])
    for item in result["items"]:
        pid = item["personal_id"]
        item["has_fulltext"] = bool(pid and not item["in_trash"] and paper_store.has_fulltext(db, pid))
    return dict(result,page=page)


def _resolve(db, data):
    pid = data.get("id")
    if (set(data)-{"id","restore"} or type(data.get("restore",False)) is not bool or
            not isinstance(pid,str) or not catalog.PUBMED_ID.fullmatch(pid)):
        raise Problem(422, "invalid_result", "请选择 PubMed 检索结果中的题录。")
    with _cache_lock:
        for key, (created,result) in reversed(_pages.items()):
            if key[0] != db or result["source"] != "pubmed" or monotonic()-created >= 900:
                continue
            for row in result["items"]:
                if row["id"] == pid:
                    if not row["title"]:
                        raise Problem(422,"incomplete_result","题名缺失，暂不能保存，请在 PubMed 核对。")
                    return deepcopy(row)
    raise Problem(409, "expired_result", "检索结果已过期，请重新检索。")


def _metadata(record):
    return dict(id=record["id"], title=record["title"], short_name=record["title"], year=record["year"] or 0,
                venue=record["venue"], doi=record["doi"], is_classic=False, status="to_read",
                arxiv_id=None, openreview_forum=None, openalex_id=None)


def _save(db, data):
    record = _resolve(db,data)
    with closing(catalog._connect(db)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        discovery.identify_results(conn,[record])
        if record["ambiguous"]:
            raise Problem(409,"ambiguous_result","多个题录含相同编号，请先核对论文库。")
        paper = discovery.save_search_result(conn, record, record["personal_id"],
                                             restore=data.get("restore", False), make_paper=_metadata)
    paper["has_fulltext"] = paper_store.has_fulltext(db, paper["id"])
    return paper


def route(db, method, rest, params, data):
    # POST bodies keep search terms out of the workbench's URL access logs.
    db = Path(db).resolve()
    if method == "POST" and isinstance(data,dict):
        if rest == ["search"]:
            return 200,_search(db,data)
        if not rest:
            return 200,_save(db,data)
    raise Problem(404,"not_found","接口不存在。")
