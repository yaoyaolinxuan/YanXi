"""Read-only Zotero desktop API and offline CSL/Zotero JSON ingestion.

https://www.zotero.org/support/dev/web_api/v3/local_api
Only a live API result can provide a local item key or attachment.
"""
import hashlib
import json
import os
import re
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from time import monotonic
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import url2pathname

from . import bibliography
from .init_catalog import ARXIV_ID
from .materials import Problem
from .paper_pdf import MAX_PDF_BYTES, has_pdf_header

PAGE_SIZE = 10
MAX_ROWS = 100
_KEY = re.compile(r"[A-Z0-9]{8}")
_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")
_SKIP = ("note", "annotation", "attachment")
_TYPES = {"journalArticle": "article", "article-journal": "article", "conferencePaper": "inproceedings",
          "paper-conference": "inproceedings", "book": "book", "preprint": "preprint"}


def _invalid():
    return Problem(502, "zotero_invalid", "无法核对 Zotero 的返回内容，请检查桌面版和本机接口。")


def _valid_key(key):
    return isinstance(key, str) and _KEY.fullmatch(key)


class _Client:
    """One UI operation. Direct loopback HTTP, without redirects, proxies or sync."""
    def __init__(self):
        self.deadline = monotonic() + 10
        self.instance = None

    def get(self, path, params=None, *, text=False):
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise Problem(504, "zotero_timeout", "Zotero 读取超时，请稍后重试。")
        url = "/api/users/0/" + path
        if params:
            url += "?" + urlencode(params, doseq=True)
        headers = {"Zotero-API-Version": "3", "Accept": "text/plain" if text else "application/json"}
        if self.instance:
            headers["Zotero-Server-ID"] = self.instance
        conn = HTTPConnection("127.0.0.1", 23119, timeout=min(4, remaining))
        try:
            conn.request("GET", url, headers=headers)
            with conn.getresponse() as response:
                if response.status == 403:
                    raise Problem(403, "zotero_disabled", "请在 Zotero 设置的「高级」中允许本机其他应用与 Zotero 通信。")
                if response.status in (404, 412):
                    raise Problem(409, "zotero_changed", "文库、分类或附件不可用，请刷新 Zotero 后重新检索。")
                if response.status != 200 or response.getheader("Zotero-API-Version", "3") != "3":
                    raise _invalid()
                instance = response.getheader("Zotero-Server-ID")
                if instance and not re.fullmatch(r"[!-~]{1,128}", instance):
                    raise _invalid()
                if self.instance and instance != self.instance:
                    raise Problem(409, "zotero_changed", "本机 Zotero 文库已切换，请重新检索。")
                self.instance = instance
                limit = 16384 if text else 4 * 1024 * 1024
                raw = response.read(limit + 1)
                if len(raw) > limit:
                    raise Problem(413, "zotero_size", "Zotero 响应过大，请缩小检索范围。")
                if text:
                    return raw.decode("utf-8").strip()
                total = response.getheader("Total-Results")
                if total is not None and not re.fullmatch(r"[0-9]{1,10}", total):
                    raise _invalid()
                return json.loads(raw), int(total) if total else None
        except Problem:
            raise
        except TimeoutError:
            raise Problem(504, "zotero_timeout", "Zotero 读取超时，请稍后重试。") from None
        except (OSError, HTTPException):
            raise Problem(503, "zotero_offline", "无法连接本机 Zotero，请打开桌面版，或导入 CSL JSON。") from None
        except (ValueError, RecursionError):
            raise _invalid() from None
        finally:
            conn.close()

    def rows(self, path, limit, **params):
        rows, total = self.get(path, dict(limit=limit, **params))
        if not isinstance(rows, list) or len(rows) > limit or not all(isinstance(r, dict) for r in rows):
            raise _invalid()
        return rows, total if total is not None else len(rows) + params.get("start", 0)


def _text(value):
    if isinstance(value, str) and not _INVALID.search(value):
        return " ".join(value.split())
    return ""


def _authors(data):
    creators = data.get("creators") or data.get("author")
    names = []
    for author in creators if isinstance(creators, list) else []:
        if isinstance(author, dict):
            if author.get("creatorType", "author") != "author":
                continue
            given = _text(author.get("firstName") or author.get("given"))
            family = _text(author.get("lastName") or author.get("family"))
            name = _text(author.get("name") or author.get("literal")) or (given + " " + family).strip()
        else:
            name = _text(author)
        if name:
            names.append(name)
    return names


def _year(data):
    date = data.get("issued") or data.get("date") or data.get("year")
    if isinstance(date, dict):
        parts = date.get("date-parts")
        if isinstance(parts, list) and parts and isinstance(parts[0], list) and parts[0]:
            date = parts[0][0]
        else:
            date = date.get("literal") or date.get("raw")
    if type(date) is int:
        return date if 1000 <= date <= 9999 else 0
    match = re.search(r"(?<!\d)([1-9][0-9]{3})(?!\d)", _text(date))
    return int(match[1]) if match else 0


def _identifiers(data):
    url = _text(data.get("url") or data.get("URL"))
    doi = _text(data.get("DOI") or data.get("doi")) or url
    doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", doi, flags=re.I).lower()
    if len(doi) > 512 or not re.fullmatch(r"10\.[0-9]{4,9}/[^\s<>]+", doi):
        doi = None
    candidates = []
    if doi and doi.startswith("10.48550/arxiv."):
        candidates.append(doi.split("arxiv.", 1)[1])
    if match := re.fullmatch(r"https?://(?:www\.)?arxiv\.org/(?:abs|pdf)/([^?#]+)", url, re.I):
        candidates.append(match[1].removesuffix(".pdf"))
    # A published paper may have a publisher DOI as well as a CSL arXiv locator.
    if _text(data.get("archive")).casefold() == "arxiv":
        candidates.append(_text(data.get("archive_location") or data.get("archiveLocation")))
    if _text(data.get("repository")).casefold() == "arxiv":
        candidates.append(_text(data.get("archiveID")))
    keys = {match[1].lower() for value in candidates
            if (match := ARXIV_ID.fullmatch(re.sub(r"^arxiv:\s*", "", value, flags=re.I)))}
    if len(keys) > 1:
        raise Problem(422, "invalid_records", "同一题录含有冲突的 arXiv 编号。")
    return doi, next(iter(keys), None)


def _record(row, *, live=False):
    if not isinstance(row, dict):
        return None
    data = row.get("data", row)
    if not isinstance(data, dict) or data.get("deleted") or data.get("parentItem"):
        return None
    kind = _text(data.get("itemType") or data.get("type"))
    title = _text(data.get("title"))
    if not title or kind in _SKIP:
        return None
    authors, year = _authors(data), _year(data)
    venue = next((s for field in ("publicationTitle", "proceedingsTitle", "container-title",
                                  "conferenceName", "repository", "publisher") if (s := _text(data.get(field)))), "")
    try:
        doi, arxiv = _identifiers(data)
        # Check the same limits as a saved citation without truncating authors or titles.
        bibliography._check_fields(dict(title=title, authors=authors, venue=venue,
                                        doi=doi or "", arxiv_id=arxiv or "", year=year or None))
    except Problem:
        return None
    if live:
        key = row.get("key")
        if not _valid_key(key) or data.get("key", key) != key:
            return None
    else:
        identity = doi or (arxiv and "arxiv:" + arxiv) or json.dumps([title, authors, year, venue]).casefold()
        key = hashlib.sha256(identity.encode()).hexdigest()
    return dict(id="zotero:" + key, title=title, year=year, authors=authors, venue=venue,
                abstract=_text(data.get("abstractNote") or data.get("abstract")) or None,
                publication_type=_TYPES.get(kind, "misc"), doi=doi, arxiv_id=arxiv,
                source_url="https://doi.org/" + quote(doi, safe="/:()") if doi else "",
                zotero_key=key if live else None, attachments=[])


def parse_records(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ROWS:
        raise Problem(422, "invalid_records", "请选择包含 1 至 100 条题录的 CSL JSON 或 Zotero JSON 数组。")
    records = {}
    for row in rows:
        if item := _record(row):
            records.setdefault(item["id"], item)
    if not records:
        raise Problem(422, "invalid_records", "没有可用题录，请核对 JSON 格式、题名、字段长度和文献编号。")
    skipped = len(rows) - len(records)
    return dict(items=list(records.values()), total=len(records), has_more=False,
                notice=f"已跳过 {skipped} 条重复、无效、字段过长或非文献记录。" if skipped else "")


def collections():
    rows, total = _Client().rows("collections", 2000, sort="title", direction="asc")
    if total > len(rows):
        raise Problem(413, "zotero_size", "分类超过 2,000 个，请直接检索我的文库。")
    known = {}
    for row in rows:
        data, key = row.get("data"), row.get("key")
        if isinstance(data, dict) and _valid_key(key) and (name := _text(data.get("name"))):
            known[key] = name, data.get("parentCollection")

    def label(key):
        parts, seen = [], set()
        while _valid_key(key) and key in known and key not in seen:
            seen.add(key)
            name, key = known[key]
            parts.append(name)
        return " / ".join(reversed(parts))

    return sorted([dict(key=k, name=label(k)) for k in known], key=lambda c: c["name"].casefold())


def _pdf_name(row, parent):
    key, data = row.get("key"), row.get("data")
    if (not _valid_key(key) or not isinstance(data, dict) or data.get("key", key) != key
            or data.get("deleted") or data.get("parentItem") != parent or data.get("itemType") != "attachment"
            or data.get("linkMode") not in ("imported_file", "imported_url")
            or data.get("contentType") != "application/pdf"):
        return None
    name = data.get("filename")
    if (isinstance(name, str) and name.casefold().endswith(".pdf") and not name.startswith(".")
            and not re.search(r"[/\\:\x00-\x1f\x7f\ud800-\udfff]", name)):
        return name


def search(q, page, collection=""):
    if not isinstance(q, str) or len(q) > 300 or _INVALID.search(q):
        raise Problem(422, "invalid_query", "Zotero 检索词最长 300 个字符。")
    if type(page) is not int or not 1 <= page <= 100_000:
        raise Problem(422, "invalid_page", "Zotero 页码超出范围。")
    if collection != "" and not _valid_key(collection):
        raise Problem(422, "invalid_collection", "请重新选择 Zotero 分类。")
    path = f"collections/{collection}/items/top" if collection else "items/top"
    client = _Client()
    start = (page - 1) * PAGE_SIZE
    params = {"q": q.strip()} if q.strip() else {}
    rows, total = client.rows(path, PAGE_SIZE, start=start, sort="dateAdded", direction="desc",
                              itemType=["-" + kind for kind in _SKIP], **params)
    items, notices = [], []
    for row in rows:
        item = _record(row, live=True)
        if not item:
            notices.append("已跳过无题名或无效记录。")
            continue
        items.append(item)
        meta = row.get("meta")
        if isinstance(meta, dict) and meta.get("numChildren") == 0:
            continue
        key = item["zotero_key"]
        try:
            children, count = client.rows(f"items/{key}/children", 100, itemType="attachment")
        except Problem as error:
            if error.code == "zotero_changed":
                raise
            notices.append("部分附件列表不可用，可先保存题录。")
            continue
        if count > len(children):
            notices.append("每篇仅检查前 100 个附件。")
        item["attachments"] = [dict(key=r["key"], title=name) for r in children if (name := _pdf_name(r, key))]
    return dict(items=items, total=total, has_more=start + PAGE_SIZE < total,
                notice=" ".join(dict.fromkeys(notices)))


def fetch_pdf(item_key, attachment_key, *, expected=None):
    """Revalidate parent and stored attachment before reading only its local PDF."""
    if not _valid_key(item_key) or not _valid_key(attachment_key):
        raise Problem(422, "invalid_attachment", "请重新选择 Zotero 附件。")
    client = _Client()
    parent, _ = client.get(f"items/{item_key}")
    current = _record(parent, live=True)
    if (not current or parent.get("key") != item_key
            or (expected and any(current.get(k) != expected.get(k) for k in ("title","doi","arxiv_id")))):
        raise Problem(409, "zotero_changed", "Zotero 题录已变更，请重新检索。")
    row, _ = client.get(f"items/{attachment_key}")
    if (not isinstance(row, dict) or row.get("key") != attachment_key
            or not (name := _pdf_name(row, item_key))
            or (expected and not any(a["key"] == attachment_key and a["title"] == name
                                     for a in expected["attachments"]))):
        raise Problem(409, "zotero_changed", "Zotero 附件已变更，请重新检索。")

    # /file redirects to a file URL. Use the non-redirecting variant solely to
    # verify Zotero's active storage; never open a path supplied by the client.
    url = client.get(f"items/{attachment_key}/file/view/url", text=True)
    unavailable = Problem(409, "zotero_file", "请先在 Zotero 下载此附件。自定义存储目录也可手动导入 PDF。")
    try:
        loc = urlsplit(url)
        if loc.scheme != "file" or loc.netloc not in ("", "localhost") or loc.query or loc.fragment:
            raise unavailable
        storage = Path(os.environ.get("YANXI_ZOTERO_STORAGE") or Path.home() / "Zotero" / "storage").expanduser()
        expected = storage.resolve(strict=True) / attachment_key / name
        reported = Path(url2pathname(loc.path))
        if (reported not in (storage / attachment_key / name, expected)
                or expected.resolve(strict=True) != expected or not expected.is_file()):
            raise unavailable
        with expected.open("rb") as file:
            data = file.read(MAX_PDF_BYTES + 1)
    except Problem:
        raise
    except (OSError, ValueError, RuntimeError):
        raise unavailable from None
    if len(data) > MAX_PDF_BYTES:
        raise Problem(413, "file_size", "Zotero 附件超过 50 MiB 上限。")
    if not has_pdf_header(data):
        raise Problem(422, "invalid_pdf", "Zotero 附件不是有效的 PDF，请核对原文件。")
    return data, name
