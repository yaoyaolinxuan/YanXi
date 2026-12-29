"""On-demand, read-only bibliographic queries. Credentials never enter catalog records."""
import hashlib
import json
import os
import re
from html import unescape
from http.client import HTTPException
from threading import Lock
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import bibliography
from .materials import Problem


PAGE_SIZE = 10
MAX_RESULTS = 10_000
_BODY_LIMIT = 4 * 1024 * 1024
_KEYS = {"ieee": "YANXI_IEEE_API_KEY", "wos": "YANXI_WOS_API_KEY"}
_NAMES = {"crossref": "Crossref", "ieee": "IEEE Xplore", "wos": "Web of Science"}
_locks = {source: Lock() for source in _NAMES}
_last_request = {}
_retry_after = {}
_DOI_PREFIX = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.I)
_UNSAFE = re.compile(r"[\x00-\x1f\x7f\ud800-\udfff]")


def _key(provider):
    key = os.environ.get(_KEYS[provider], "").strip()
    return key if re.fullmatch(r"[!-~]{1,512}", key) else None


def available():
    """Report configuration, not validity or subscription entitlement."""
    return {"crossref": True, **{name: bool(_key(name)) for name in _KEYS}}


def _doi(raw):
    if isinstance(raw, str):
        value = raw.strip()
        if _DOI_PREFIX.match(value) and value.lower().startswith("http"):
            try:
                value = unquote(urlsplit(value).path[1:], errors="strict")
            except ValueError:
                return None
        value = _DOI_PREFIX.sub("", value).lower()
        if len(value) <= 512 and not _UNSAFE.search(value) and re.fullmatch(r"10\.[0-9]{4,9}/[^\s<>]+", value):
            return value
    return None


def _request(provider, q, doi, page, sort, key):
    headers = {"User-Agent": "YanXiReader/1.0", "Accept": "application/json"}
    start = (page - 1) * PAGE_SIZE
    if provider == "crossref":
        url = "https://api.crossref.org/works"
        if doi:
            return Request(url + "/" + quote(doi, safe=""), headers=headers)
        params = {"query.bibliographic": q, "rows": PAGE_SIZE, "offset": start}
        if sort == "newest":
            params.update(sort="published", order="desc")
    elif provider == "ieee":
        url = "https://ieeexploreapi.ieee.org/api/v1/search/articles"
        params = {"doi": doi} if doi else {"querytext": q, "start_record": start + 1, "max_records": PAGE_SIZE}
        params.update(format="json", apikey=key)
    else:
        url = "https://api.clarivate.com/apis/wos-starter/v1/documents"
        headers["X-ApiKey"] = key
        params = dict(db="WOS", q=f'DO=("{doi}")' if doi else f"TS=({q})", page=page,
                      limit=PAGE_SIZE, sortField="PY+D" if sort == "newest" else "RS+D")
    return Request(url + "?" + urlencode(params), headers=headers)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = build_opener(_NoRedirect())


def _invalid(provider):
    return Problem(502, provider + "_invalid", f"{_NAMES[provider]} 返回的题录无法核对，请稍后再试。")


def _read(provider, request, doi):
    # Serialize each provider independently. Public Crossref queries and the
    # Web of Science trial both allow a single request per second.
    name = _NAMES[provider]
    if not _locks[provider].acquire(timeout=2):
        raise Problem(429, provider + "_busy", f"{name} 正在检索其他请求，请稍后再试。")
    try:
        now = monotonic()
        if now < _retry_after.get(provider, 0):
            raise Problem(429, provider + "_limited", f"{name} 正在限流，请稍后再试。")
        delay = _last_request.get(provider, -1) + 1 - now
        if delay > 0:
            sleep(delay)
        _last_request[provider] = monotonic()
        try:
            with _opener.open(request, timeout=18 if provider == "crossref" else 10) as response:
                body = response.read(_BODY_LIMIT + 1)
        except HTTPError as exc:
            exc.close()
            if exc.code == 404 and provider == "crossref" and doi:
                return None
            if exc.code == 429:
                retry = (exc.headers or {}).get("Retry-After", "")
                wait = max(1, int(retry)) if re.fullmatch(r"[0-9]{1,7}", retry) else 60
                _retry_after[provider] = monotonic() + wait
                raise Problem(429, provider + "_limited", f"{name} 已限流或达到配额，请稍后再试。") from None
            if exc.code in (401, 403):
                raise Problem(403, provider + "_denied", f"{name} 拒绝访问，请核对访问权限和配额。") from None
            if exc.code in (400, 422):
                raise Problem(422, provider + "_query", f"{name} 不支持该检索式，请检查关键词或 DOI。") from None
            if exc.code in (408, 504):
                raise Problem(504, provider + "_timeout", f"{name} 检索超时，请稍后再试。") from None
            raise Problem(502, provider + "_unavailable", f"{name} 暂时不可用，请稍后再试。") from None
        except (OSError, HTTPException) as exc:
            if isinstance(getattr(exc, "reason", exc), TimeoutError):
                raise Problem(504, provider + "_timeout", f"{name} 检索超时，请稍后再试。") from None
            raise Problem(503, provider + "_offline", f"无法连接 {name}，请检查网络。") from None
        except ValueError:
            raise _invalid(provider) from None
    finally:
        _locks[provider].release()
    if len(body) > _BODY_LIMIT:
        raise _invalid(provider)
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise _invalid(provider) from None
    if not isinstance(data, dict):
        raise _invalid(provider)
    return data


def _text(value):
    if not isinstance(value, str):
        return ""
    # Crossref titles and abstracts can include inline XML/JATS.
    text = unescape(re.sub(r"</?[a-zA-Z][^<>]*>", " ", value))
    return " ".join(_UNSAFE.sub(" ", text).split())


def _first(items):
    return items[0] if isinstance(items, list) and items else None


def _year(raw):
    return int(raw) if re.fullmatch("[1-9][0-9]{3}", str(raw)) else 0


def _crossref(row):
    doi = _doi(row.get("DOI"))
    if not doi:
        return None
    authors = []
    for entry in row.get("author") or []:
        if isinstance(entry, dict):
            authors.append(_text(entry.get("name")) or " ".join(filter(None, (
                _text(entry.get("given")), _text(entry.get("family"))))))
    year = 0
    for field in ("published", "issued", "published-print", "published-online"):
        date = row.get(field)
        if isinstance(date, dict):
            year = _year(_first(_first(date.get("date-parts"))))
            if year:
                break
    kind = {"journal-article": "article", "proceedings-article": "inproceedings",
            "book": "book", "monograph": "book"}.get(row.get("type"), "misc")
    if row.get("type") == "posted-content" and row.get("subtype") == "preprint":
        kind = "preprint"
    return dict(id="crossref:" + hashlib.sha256(doi.encode()).hexdigest(), doi=doi,
                title=_text(_first(row.get("title"))), authors=authors, year=year,
                venue=_text(_first(row.get("container-title"))), abstract=_text(row.get("abstract")) or None,
                publication_type=kind, source_url="https://doi.org/" + quote(doi, safe="/"))


def _ieee(row):
    number = str(row.get("article_number"))
    if not re.fullmatch(r"[1-9][0-9]{0,19}", number):
        return None
    authors = [a for a in (row.get("authors") or {}).get("authors") or [] if isinstance(a, dict)]
    kind = {"Journals": "article", "Conferences": "inproceedings",
            "Books": "book", "Books / ebooks": "book"}.get(row.get("content_type"), "misc")
    return dict(id="ieee:" + number, doi=_doi(row.get("doi")), title=_text(row.get("title")),
                authors=[_text(a.get("full_name")) for a in authors], year=_year(row.get("publication_year")),
                venue=_text(row.get("publication_title")), abstract=_text(row.get("abstract")) or None,
                publication_type=kind, source_url="https://ieeexplore.ieee.org/document/" + number)


def _wos(row):
    uid = row.get("uid")
    if not isinstance(uid, str) or not re.fullmatch(r"WOS:[a-zA-Z0-9]{1,40}", uid):
        return None
    source = row.get("source") or {}
    authors = [a for a in (row.get("names") or {}).get("authors") or [] if isinstance(a, dict)]
    types = row.get("types") or []
    kind = ("inproceedings" if "Proceedings Paper" in types else "article" if "Article" in types
            else "book" if "Book" in types else "misc")
    return dict(id="wos:" + uid[4:], doi=_doi((row.get("identifiers") or {}).get("doi")),
                title=_text(row.get("title")), year=_year(source.get("publishYear")),
                authors=[_text(a.get("displayName") or a.get("wosStandard")) for a in authors],
                venue=_text(source.get("sourceTitle")), abstract=None, publication_type=kind,
                source_url="https://www.webofscience.com/wos/woscc/full-record/" + uid)


def _unpack(provider, data, page, doi):
    try:
        if provider == "crossref":
            if data is None:  # Exact DOI returned HTTP 404.
                return [], 0
            if data["status"] != "ok":
                raise ValueError()
            message = data["message"]
            if doi:
                return [message], 1
            rows, total = message["items"], message["total-results"]
        elif provider == "ieee":
            rows, total = data.get("articles", []), data["total_records"]
        else:
            meta = data["metadata"]
            if int(meta["page"]) != page:
                raise ValueError()
            rows, total = data.get("hits", []), meta["total"]
        if not isinstance(rows, list) or not re.fullmatch("[0-9]{1,12}", str(total)):
            raise ValueError()
        if len(rows) > min(PAGE_SIZE, int(total)) or (not rows and int(total) > (page - 1) * PAGE_SIZE):
            raise ValueError()
        return rows, int(total)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        raise _invalid(provider) from None


def search(provider, q, page, sort):
    if not isinstance(provider, str) or provider not in _NAMES:
        raise Problem(422, "invalid_source", "请选择有效的题录来源。")
    if not isinstance(q, str) or len(q) > 300 or _UNSAFE.search(q) or not re.search(r"\w", q):
        raise Problem(422, "invalid_query", "请输入不超过 300 个字符的关键词或 DOI。")
    q = " ".join(q.split())
    doi = _doi(q)
    if not doi and (_DOI_PREFIX.match(q) or "://" in q or re.match(r"10\.\d+/", q)):
        raise Problem(422, "invalid_doi", "请检查 DOI 或 doi.org 链接。")
    if type(page) is not int or not 1 <= page <= MAX_RESULTS // PAGE_SIZE or (doi and page != 1):
        raise Problem(422, "invalid_page", "页码超出范围，请缩小检索范围。")
    if sort not in ("newest", "relevance"):
        raise Problem(422, "invalid_sort", "请选择相关性或最新发表。")
    key = _key(provider) if provider in _KEYS else None
    if provider in _KEYS and not key:
        raise Problem(503, provider + "_unconfigured", f"请在研析服务端配置 {_KEYS[provider]} 后重启。")
    data = _read(provider, _request(provider, q, doi, page, sort, key), doi)
    rows, total = _unpack(provider, data, page, doi)
    parse = {"crossref": _crossref, "ieee": _ieee, "wos": _wos}[provider]
    items, seen, notices = [], set(), []
    for raw in rows:
        try:
            row = parse(raw)
        except (AttributeError, TypeError, ValueError):
            continue
        if not row or not row["title"] or row["id"] in seen or (doi and row["doi"] != doi):
            continue
        row["authors"] = list(filter(None, row["authors"]))
        try:
            bibliography._check_fields({field: row[field] for field in ("title", "authors", "venue")})
        except Problem:
            continue
        if key and key in json.dumps(row, ensure_ascii=False):
            raise _invalid(provider)
        seen.add(row["id"])
        items.append(row)
    if rows and not items:
        raise _invalid(provider)
    if len(items) != len(rows):
        notices.append("已略过编号或题名缺失、字段过长、重复或无法核对的题录。")
    if provider == "ieee" and sort == "newest" and not doi:
        items.sort(key=lambda row: -row["year"])
        notices.append("IEEE Xplore 不支持按发表时间全库排序，仅按本页年份降序显示。")
    if total > MAX_RESULTS:
        notices.append("可浏览前 10,000 条，建议缩小检索范围。")
    return dict(items=items, total=total, has_more=not doi and page * PAGE_SIZE < min(MAX_RESULTS, total),
                notice=" ".join(notices))
