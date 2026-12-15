"""Download official originals and render reading assets from the PDF itself."""

import http.client
import re
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .init_catalog import ARXIV_ID, CatalogProblem


MAX_PDF_BYTES = 50 * 1024 * 1024
MAX_PAGES = 500
MAX_RENDER_SIDE = 2400
DOWNLOAD_TIMEOUT = 15
DOWNLOAD_DEADLINE = 45
PDF_HOSTS = {"arxiv.org", "www.arxiv.org", "export.arxiv.org", "openreview.net", "www.openreview.net"}
PDF_HEADER = re.compile(rb"%PDF-[0-9]\.[0-9]")
ARXIV_STAMP = re.compile(
    r"^[ \t]*arxiv:[ \t]*([0-9]{4}\.[0-9]{4,5}|[a-z][a-z0-9.-]*/[0-9]{7})(?:v[1-9][0-9]*)?"
    r"\s*\[[a-z][a-z0-9.-]*\]", re.IGNORECASE | re.MULTILINE,
)
SECTION_NUMBER = re.compile(r"^([1-9][0-9]*(?:\.[0-9]+)*)\.?\s+(.+)$")
PRINTED_HEADING = re.compile(
    r"(?:[1-9][0-9]*(?:\.[0-9]+)*\.?\s+)?(abstract|introduction|background|related work|"
    r"(?:proposed )?(?:method|methods|methodology)|experiments?|results|discussion|"
    r"conclusions?|limitations|appendix|references|acknowledgments?|"
    r"摘要|引言|相关工作|方法|实验|结果|讨论|结论|参考文献|附录|致谢)[.:：]?", re.IGNORECASE,
)


class OfficialRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        destination = urlsplit(newurl)
        if (destination.scheme != "https" or destination.netloc.lower() not in PDF_HOSTS):
            raise CatalogProblem(502, "pdf_redirect", "官方来源将请求转到其他站点。请下载 PDF 后手动上传。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


PDF_OPENER = build_opener(OfficialRedirect())


def has_pdf_header(data):
    return PDF_HEADER.search(data[:1024]) is not None


def clean_filename(filename):
    if not isinstance(filename, str):
        return "paper.pdf"
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    return "".join(character for character in name if character.isprintable()).strip()[:255] or "paper.pdf"


def download_pdf(url):
    deadline = monotonic() + DOWNLOAD_DEADLINE
    request = Request(url, headers={"Accept": "application/pdf", "User-Agent": "ResearchWorkbench/1.0"})
    content = bytearray()
    try:
        with PDF_OPENER.open(request, timeout=DOWNLOAD_TIMEOUT) as response:
            size = response.headers.get("Content-Length", "")
            expected_size = int(size) if size.isdecimal() else None
            if expected_size is not None and expected_size > MAX_PDF_BYTES:
                raise CatalogProblem(413, "pdf_size", "官方 PDF 超过 50 MiB 上限。")
            while True:
                if monotonic() >= deadline:
                    raise TimeoutError
                chunk = response.read1(64 * 1024)
                if not chunk:
                    break
                content.extend(chunk)
                if len(content) > MAX_PDF_BYTES:
                    raise CatalogProblem(413, "pdf_size", "官方 PDF 超过 50 MiB 上限。")
                if len(content) >= 1024 and not has_pdf_header(content):
                    break
            filename = response.headers.get_filename()
            final_url = response.geturl()
    except HTTPError as error:
        if error.fp is not None:
            error.close()
        raise CatalogProblem(502, "pdf_http_error", f"官方来源返回 HTTP {error.code}。") from error
    except TimeoutError as error:
        raise CatalogProblem(504, "pdf_timeout", "下载官方 PDF 超时。") from error
    except URLError as error:
        if isinstance(error.reason, TimeoutError):
            raise CatalogProblem(504, "pdf_timeout", "下载官方 PDF 超时。") from error
        raise CatalogProblem(502, "pdf_network_error", "无法连接官方 PDF 来源。") from error
    except (OSError, http.client.HTTPException) as error:
        raise CatalogProblem(502, "pdf_network_error", "下载官方 PDF 时连接中断。") from error
    if not has_pdf_header(content):
        raise CatalogProblem(502, "pdf_not_returned", "官方来源未返回有效的 PDF 文件。")
    if expected_size is not None and len(content) != expected_size:
        raise CatalogProblem(502, "pdf_incomplete", "下载中断，未收到完整的官方 PDF。")
    return bytes(content), final_url, clean_filename(filename) if filename else None


def _section(identifier, title, level, page, y, height):
    number = SECTION_NUMBER.fullmatch(title)
    return {
        "id": identifier, "title": number[2] if number else title,
        "number": number[1] if number else "", "level": level, "page": page,
        "offset": round(min(1, max(0, y / height)), 5) if height > 0 else 0,
    }


def _bookmarks(document):
    sections = []
    for ordinal, (level, title, number, destination) in enumerate(document.get_toc(simple=False), 1):
        if not title.strip() or not 1 <= number <= len(document):
            continue
        height = document[number - 1].rect.height
        point = destination.get("to")
        sections.append(_section(f"section-{ordinal}", title.strip(), level, number,
                                 point.y if hasattr(point, "y") else 0, height))
    return sections


def _printed_sections(page, number, existing, fitz):
    for block in page.get_text("blocks", flags=fitz.TEXTFLAGS_BLOCKS & ~fitz.TEXT_PRESERVE_IMAGES):
        lines = block[4].strip().splitlines()
        if lines and (match := PRINTED_HEADING.fullmatch(lines[0].strip())):
            heading = match[1].casefold()
            if heading not in existing:
                point = fitz.Point(block[0], block[1]) * page.rotation_matrix
                existing[heading] = _section(f"section-{len(existing) + 1}", lines[0].strip(), 1,
                                             number, point.y, page.rect.height)


def validate_arxiv_identity(expected, detected):
    match = ARXIV_ID.fullmatch(expected) if expected else None
    if match and detected and detected != match[1].lower():
        raise CatalogProblem(409, "pdf_identity_mismatch",
                             f"PDF 标有 arXiv:{detected}，与目录编号不符，请独立导入。")


def render_pdf(path, pages_path, report, *, expected_arxiv_id=None):
    """Render one PDF under the shared PyMuPDF lock and return its document metadata."""
    try:
        import fitz
        from PIL import Image
    except ImportError as error:
        raise CatalogProblem(503, "pdf_dependency", "请安装 PyMuPDF 和 Pillow 后重新处理 PDF。") from error
    from .pdf_runtime import PDF_LOCK

    with PDF_LOCK:
        try:
            with fitz.open(str(path), filetype="pdf") as document:
                if document.needs_pass:
                    raise CatalogProblem(422, "encrypted_pdf", "PDF 需要打开密码，请上传已解密的 PDF。")
                count = len(document)
                if not 1 <= count <= MAX_PAGES:
                    raise CatalogProblem(422, "pdf_page_count", f"PDF 必须包含 1 到 {MAX_PAGES} 页。")
                metadata = document.metadata or {}
                bookmarks = _bookmarks(document)
                printed = {}
                pages = []
                arxiv_id = None
                for number, page in enumerate(document, 1):
                    text = page.get_text().strip()
                    if number == 1:
                        stamp = ARXIV_STAMP.search(text)
                        if stamp and ARXIV_ID.fullmatch(stamp[1]):
                            arxiv_id = stamp[1].lower()
                            validate_arxiv_identity(expected_arxiv_id, arxiv_id)
                    if not bookmarks:
                        _printed_sections(page, number, printed, fitz)
                    side = max(page.rect.width, page.rect.height)
                    if min(page.rect.width, page.rect.height) <= 0:
                        raise CatalogProblem(422, "pdf_page_size", f"PDF 第 {number} 页尺寸无效。")
                    scale = min(160 / 72, MAX_RENDER_SIDE / side)
                    pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
                    size = (pixmap.width, pixmap.height)
                    with Image.frombytes("RGB", size, pixmap.samples) as image:
                        image.save(pages_path / f"{number}.webp", format="WEBP", lossless=True, method=3)
                    # Block coordinates are in PDF points, including when MAX_RENDER_SIDE limits the image.
                    pages.append({"page": number, "width": size[0], "height": size[1], "text": text,
                                  "pdf_width": page.rect.width, "pdf_height": page.rect.height})
                    if number == count or number % max(1, count // 12) == 0:
                        report(35 + 55 * number / count, f"已处理 {number} / {count} 页。")
        except (fitz.FileDataError, fitz.EmptyFileError, RuntimeError) as error:
            raise CatalogProblem(422, "invalid_pdf", "PDF 损坏或无法解析，请重新获取原件。") from error
    return {
        "title": " ".join((metadata.get("title") or "").split())[:500],
        "authors": [name.strip() for name in re.split(r"[;\r\n]+", metadata.get("author") or "") if name.strip()],
        "arxiv_id": arxiv_id, "page_count": count, "pages": pages,
        "sections": bookmarks or sorted(printed.values(), key=lambda item: (item["page"], item["offset"])),
    }
