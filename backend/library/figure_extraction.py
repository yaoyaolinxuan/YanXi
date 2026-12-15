"""Extract captioned figures and turn PDF regions into reusable graphics."""

import hashlib
import io
import json
import math
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

import fitz
from PIL import Image, PngImagePlugin

from ._figure_svg import render_raster_svg, render_svg


VERSION = 4
_LABEL = (r"(?P<kind>figure|fig\.?|table|tbl\.?|[图圖表])\s*"
          r"(?P<number>(?:[A-Z]?[0-9]+(?:[.\-][0-9]+)*|[IVXLCDM]+)"
          r"(?:\s*\([a-z]\)|[a-z])?)(?![\w(])")
_CAPTION = re.compile(r"^" + _LABEL + r"\s*(?:[:：.．|｜–—-]\s*|$)", re.IGNORECASE)
_BOLD_LABEL = re.compile(r"^" + _LABEL + r"(?=\s|$)", re.IGNORECASE)
_TEXT_FLAGS = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES


@dataclass
class TextBlock:
    box: fitz.Rect
    lines: list
    prefix_bold: bool

    @property
    def text(self):
        return " ".join(text for _, text in self.lines)


@dataclass
class Caption:
    label: str
    text: str
    box: fitz.Rect
    page: int
    table: bool


def _area(box):
    return box.width * box.height


def _overlap(first, second):
    return max(0, min(first.x1, second.x1) - max(first.x0, second.x0))


def _merge(boxes):
    result = fitz.Rect(boxes[0])
    for box in boxes[1:]:
        result |= box
    return result


def _pad(box, space):
    return fitz.Rect(box.x0 - space, box.y0 - space, box.x1 + space, box.y1 + space)


def _page_box(page):
    return page.rect * page.derotation_matrix


def _text_blocks(page):
    blocks = []
    for raw in page.get_text("dict", flags=_TEXT_FLAGS)["blocks"]:
        lines = []
        prefix_bold = False
        for line in raw["lines"]:
            spans = line["spans"]
            text = "".join(span["text"] for span in spans).strip()
            if not text:
                continue
            if not lines:
                first = next(span for span in spans if span["text"].strip())
                prefix_bold = bool(first["flags"] & fitz.TEXT_FONT_BOLD)
            lines.append((fitz.Rect(line["bbox"]), re.sub(r"\s+", " ", text)))
        if lines:
            blocks.append(TextBlock(_merge([box for box, _ in lines]), lines, prefix_bold))
    return blocks


def _caption_match(text, bold):
    if match := _CAPTION.match(text):
        return match
    if bold:
        return _BOLD_LABEL.match(text)
    return None


def _captions(blocks, page):
    captions = []
    for block in blocks:
        for index, (first, text) in enumerate(block.lines):
            match = _caption_match(text, index == 0 and block.prefix_bold)
            if not match:
                continue
            # Line-wrapped references occasionally start a body line with “Fig.”.
            # A caption appearing later in a block must be separated from that prose.
            if index:
                previous = block.lines[index - 1][0]
                if (_overlap(first, previous) > first.width * 0.5
                        and first.y0 - previous.y1 < first.height * 0.4):
                    continue
            lines = [(first, text)]
            for box, continuation in block.lines[index + 1:]:
                previous = lines[-1][0]
                if (_caption_match(continuation, False) or box.y0 < previous.y0 + previous.height * 0.45
                        or box.y0 > previous.y1 + previous.height * 0.8):
                    break
                lines.append((box, continuation))
            table = match["kind"].lower().startswith(("tab", "tbl", "表"))
            number = re.sub(r"\s+", "", match["number"])
            label = f"{'Table' if table else 'Figure'} {number}"
            captions.append(Caption(label, " ".join(item for _, item in lines),
                                    _merge([box for box, _ in lines]), page, table))
    return sorted(captions, key=lambda item: (item.box.y0, item.box.x0))


def _is_prose(block, page):
    if block.box.width < page.width * 0.20 or re.match(r"^\([a-z]\)\s", block.text, re.I):
        return False
    if (len(block.lines) == 1 and (block.box.y1 < page.y0 + page.height * 0.06
                                   or block.box.y0 > page.y1 - page.height * 0.06)):
        return False
    if len(block.lines) >= 10 and len({round(box.y0 / 4) for box, _ in block.lines}) * 2 < len(block.lines):
        return True  # Dense rows of separately positioned table cells.
    long_lines = sum(len(text) >= 34 for _, text in block.lines)
    return long_lines >= 2 or (len(block.lines) == 1 and len(block.text) >= 52)


def _visuals(page, bounds):
    graphics = []
    active = []
    for drawing in page.get_drawings(extended=True):
        level = drawing["level"]
        while active and active[-1][0] >= level:
            active.pop()
        if drawing["type"] == "clip":
            clip = fitz.Rect(drawing["scissor"]) & (active[-1][1] if active else bounds)
            active.append((level, clip))
            continue
        if "rect" not in drawing or drawing["type"] == "group":
            continue
        if max(drawing.get("fill_opacity") or 0, drawing.get("stroke_opacity") or 0) == 0:
            continue
        box = _pad(fitz.Rect(drawing["rect"]), max(0.4, (drawing.get("width") or 0) / 2))
        box &= active[-1][1] if active else bounds
        if box.is_empty or _area(box) > _area(bounds) * 0.80:
            continue
        if box.height < 2 and box.width > bounds.width * 0.63:
            continue  # Page dividers and long horizontal table rules.
        if box.width > 1.4 and box.height > 1.4:
            graphics.append((box, min(8, 1 + math.sqrt(_area(box)) / 15)))
    for image in page.get_image_info():
        box = fitz.Rect(image["bbox"]) & bounds
        if 16 <= _area(box) <= _area(bounds) * 0.90:
            graphics.append((box, min(20, 2 + math.sqrt(_area(box)) / 8)))
    return graphics


def _lane(caption, captions, prose, page):
    middle = (page.x0 + page.x1) / 2
    tolerance = page.width * 0.015
    if caption.box.x0 < middle - tolerance and caption.box.x1 > middle + tolerance:
        return page.x0, page.x1
    span = [b.box for b in prose] + [other.box for other in captions if abs(other.box.y0 - caption.box.y0) < 24]
    left = any(box.x1 <= middle + tolerance for box in span)
    right = any(box.x0 >= middle - tolerance for box in span)
    if left and right:
        return (page.x0, middle) if (caption.box.x0 + caption.box.x1) / 2 < middle else (middle, page.x1)
    return page.x0, page.x1


def _visual_bands(visuals, corridor):
    parts = []
    for box, weight in visuals:
        intersection = box & corridor
        if intersection.is_empty or _area(intersection) < _area(box) * 0.48:
            continue
        parts.append((intersection, weight))
    if not parts:
        return
    parts.sort(key=lambda part: part[0].y0)
    cluster, support = [], 0
    end = parts[0][0].y0
    for box, weight in parts:
        if box.y0 > end + 19:
            yield _merge(cluster), support
            cluster, support = [], 0
            end = box.y0
        cluster.append(box)
        support += weight
        end = max(end, box.y1)
    yield _merge(cluster), support


def _candidate(caption, side, bounds, captions, blocks, visuals):
    prose = [block for block in blocks if _is_prose(block, bounds)]
    x0, x1 = _lane(caption, captions, prose, bounds)
    lane = fitz.Rect(x0, bounds.y0, x1, bounds.y1)
    barriers = [item.box for item in captions if item is not caption] + [block.box for block in prose]
    barriers = [box for box in barriers if _overlap(box, lane) >= box.width * 0.48]
    if side == "above":
        edge = caption.box.y0
        fixed = max([bounds.y0] + [box.y1 for box in barriers if box.y1 <= edge])
        corridor = fitz.Rect(x0, fixed, x1, edge)
    else:
        edge = caption.box.y1
        fixed = min([bounds.y1] + [box.y0 for box in barriers if box.y0 >= edge])
        corridor = fitz.Rect(x0, edge, x1, fixed)
    if corridor.height < 12:
        return None
    proposals = []
    for box, strength in _visual_bands(visuals, corridor):
        if box.width < 10 or box.height < 9 or strength < 2.5:
            continue
        distance = edge - box.y1 if side == "above" else box.y0 - edge
        if distance > min(95, bounds.height * 0.18):
            continue
        alignment = _overlap(box, caption.box) / max(1, min(box.width, caption.box.width))
        score = 1.3 * math.log1p(strength) + 2 * alignment - distance / 10
        if side == "above":
            score += 0.25
        proposals.append((score, box))
    if not proposals:
        return None
    score, figure = max(proposals, key=lambda item: item[0])
    labels = []
    for block in blocks:
        if block in prose:
            continue
        for box, _ in block.lines:
            if (box.y0 >= corridor.y0 - 0.5 and box.y1 <= corridor.y1 + 0.5
                    and _overlap(box, _pad(figure, 22)) >= box.width * 0.6
                    and box.y1 >= figure.y0 - 19 and box.y0 <= figure.y1 + 19):
                labels.append(box)
    expanded = _merge([figure, *labels])
    return score, _pad(expanded, 3) & corridor


def _locate(document, progress):
    pages = []
    for page in document:
        blocks = _text_blocks(page)
        pages.append((blocks, _captions(blocks, page.number + 1)))
        if progress:
            progress(round(40 * (page.number + 1) / len(document)), f"正在识别第 {page.number + 1} 页图注")
    results = []
    visuals_by_page = {}
    for idx, (blocks, captions) in enumerate(pages):
        page = document[idx]
        bounds = _page_box(page)
        if not any(not entry.table for entry in captions):
            continue
        if idx not in visuals_by_page:
            visuals_by_page[idx] = _visuals(page, bounds)
        visuals = visuals_by_page[idx]
        for caption in captions:
            if caption.table:
                continue
            choices = [_candidate(caption, side, bounds, captions, blocks, visuals)
                       for side in ("above", "below")]
            accepted = [choice for choice in choices if choice]
            if accepted:
                _, box = max(accepted, key=lambda item: item[0])
                results.append((idx + 1, box * page.rotation_matrix, caption))
                continue
            # A top-of-page caption can describe a figure at the end of the previous page.
            # At the opposite margin, test the corresponding beginning of the next page.
            for side, other in (("above", idx - 1), ("below", idx + 1)):
                if not 0 <= other < len(pages):
                    continue
                distance = caption.box.y0 - bounds.y0 if side == "above" else bounds.y1 - caption.box.y1
                if distance > bounds.height * 0.16:
                    continue
                target = document[other]
                target_bounds = _page_box(target)
                x0 = caption.box.x0 * target_bounds.width / bounds.width
                x1 = caption.box.x1 * target_bounds.width / bounds.width
                caption_y = target_bounds.y1 if side == "above" else target_bounds.y0
                edge_caption = Caption(caption.label, caption.text, fitz.Rect(x0, caption_y, x1, caption_y),
                                       caption.page, False)
                other_blocks, other_captions = pages[other]
                if other not in visuals_by_page:
                    visuals_by_page[other] = _visuals(target, target_bounds)
                choice = _candidate(edge_caption, side, target_bounds, other_captions,
                                    other_blocks, visuals_by_page[other])
                if choice:
                    results.append((other + 1, choice[1] * target.rotation_matrix, caption))
                    break
    return results


def _coordinate(value):
    return min(1, max(0, round(float(value), 6)))


def _normalized(box, page):
    return [_coordinate(value) for value in
            (box.x0 / page.width, box.y0 / page.height, box.x1 / page.width, box.y1 / page.height)]


def _write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        pending = Path(stream.name)
        try:
            stream.write(data)
        except BaseException:
            stream.close()
            pending.unlink(missing_ok=True)
            raise
    try:
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


def _write_json(path, value):
    _write(path, json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8"))


def _read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _has_assets(directory, figure):
    if not isinstance(figure, dict) or not re.fullmatch(r"(?:figure|region)-[0-9a-f]{24}", str(figure.get("id"))):
        return False
    if not all(figure.get(key) == figure["id"] + extension and (directory / figure[key]).is_file()
               for key, extension in (("image_file", ".png"), ("svg_file", ".svg"))):
        return False
    if figure.get("content_kind") == "empty":
        try:
            with Image.open(directory / figure["image_file"]) as preview:
                return not _has_visible_ink(preview.convert("RGB"))
        except OSError:
            return False
    return True


def _has_visible_ink(preview):
    return any(low < 255 for low, _ in preview.getextrema())


def _figure_id(digest, figure):
    identity = [VERSION, digest] + [figure[key] for key in
                                   ("mode", "page", "bbox", "label", "caption", "caption_page")]
    unique = hashlib.sha256(json.dumps(identity).encode("ascii")).hexdigest()[:24]
    return f"{'region' if figure['mode'] == 'manual' else 'figure'}-{unique}"


def _entry(page, box, digest, caption=None):
    number = page.number + 1
    result = dict(page=number, label=caption.label if caption else f"Page {number} selection",
                  caption=caption.text if caption else "", caption_page=caption.page if caption else number,
                  bbox=_normalized(box, page.rect), mode="automatic" if caption else "manual")
    result["id"] = _figure_id(digest, result)
    return result


def _absolute_box(page, bbox):
    left, top, right, bottom = bbox
    width, height = page.rect.width, page.rect.height
    return fitz.Rect(left * width, top * height, right * width, bottom * height)


def _render(page, candidate, directory, progress=None):
    key = candidate["id"]
    sidecar = directory / (key + ".json")
    cached = _read_json(sidecar)
    if _has_assets(directory, cached) and cached["id"] == key:
        if progress:
            progress(100, "所选图片已准备好")
        return cached
    result = dict(candidate, image_file=key + ".png", svg_file=key + ".svg")
    box = _absolute_box(page, candidate["bbox"])

    # Render the preview directly from the PDF to preserve source fonts and compositing.
    if progress:
        progress(35, "正在生成所选图片的原图预览")
    zoom = min(2.5, 1800 / max(box.width, box.height))
    pixmap = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=box, colorspace=fitz.csRGB, annots=False)
    preview = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Source page", str(result["page"]))
    metadata.add_text("Caption page", str(result["caption_page"]))
    metadata.add_itxt("Caption", result["caption"])
    with io.BytesIO() as buffer:
        preview.save(buffer, "PNG", pnginfo=metadata)
        png = buffer.getvalue()
    _write(directory / result["image_file"], png)

    if progress:
        progress(70, "正在生成所选图片的可编辑图层")
    svg, counts = render_svg(page, box, result)
    native_content = counts["shape"] + counts["text"]
    if not native_content and not counts["image"] and _has_visible_ink(preview):
        svg = render_raster_svg(box, result, png)
        counts["image"] = 1
    result["editable"] = bool(native_content)
    result["content_kind"] = ("hybrid" if native_content else "raster") if counts["image"] else (
        "vector" if native_content else "empty")
    result["object_counts"] = counts
    _write(directory / result["svg_file"], svg)
    _write_json(sidecar, result)
    if progress:
        progress(100, "所选图片已准备好")
    return result


def _discover(document, digest, progress):
    return dict(version=VERSION, source_digest=digest, page_count=len(document), coordinate_space="page-relative",
                figures=[_entry(document[page - 1], box, digest, caption)
                         for page, box, caption in _locate(document, progress)])


def discover_figures(pdf_path, progress=None):
    """Locate figures and captions without generating any image or editable asset."""
    source = Path(pdf_path).read_bytes()
    digest = hashlib.sha256(source).hexdigest()

    def notify(percent, message):
        progress(round(percent * 2.25), message)

    with fitz.open(stream=source, filetype="pdf") as document:
        manifest = _discover(document, digest, notify if progress else None)
    if progress:
        progress(100, "论文插图候选已准备好")
    return manifest


def extract_figures(pdf_path, figures_dir, progress=None):
    """Generate all missing figures for callers that explicitly request an entire collection."""
    source = Path(pdf_path).read_bytes()
    digest = hashlib.sha256(source).hexdigest()
    directory = Path(figures_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "manifest.json"
    manifest = _read_json(path)
    if (isinstance(manifest, dict) and manifest.get("version") == VERSION and manifest.get("source_digest") == digest
            and isinstance(manifest.get("figures"), list)
            and all(_has_assets(directory, item) for item in manifest["figures"])):
        if progress:
            progress(100, "论文图集已准备好")
        return manifest
    with fitz.open(stream=source, filetype="pdf") as document:
        manifest = _discover(document, digest, progress)
        for index, candidate in enumerate(manifest["figures"]):
            if progress:
                progress(40 + round(59 * index / len(manifest["figures"])), f"正在生成 {candidate['label']}")
            manifest["figures"][index] = _render(document[candidate["page"] - 1], candidate, directory)
    _write_json(path, manifest)
    if progress:
        progress(100, "论文图集已准备好")
    return manifest


def _validated_bbox(bbox, minimum_size):
    if (not isinstance(bbox, (list, tuple)) or len(bbox) != 4
            or any(type(value) not in (int, float) or not 0 <= value <= 1 for value in bbox)):
        raise ValueError("请选择有效的框选范围。")
    left, top, right, bottom = [_coordinate(value) for value in bbox]
    if round(right - left, 6) < minimum_size or round(bottom - top, 6) < minimum_size:
        raise ValueError("请扩大框选范围后再提取。")
    return [left, top, right, bottom]


def extract_selected_figure(pdf_path, figures_dir, candidate, progress=None):
    """Generate one figure from the discovery result for the current PDF version."""
    if not isinstance(candidate, dict):
        raise ValueError("请选择论文中的一张候选图。")
    fields = ("id", "page", "label", "caption", "caption_page", "bbox", "mode")
    selected = {key: candidate.get(key) for key in fields}
    if (selected["mode"] != "automatic" or any(type(selected[key]) is not int or selected[key] < 1
                                                for key in ("page", "caption_page"))
            or any(not isinstance(selected[key], str) for key in ("id", "label", "caption"))):
        raise ValueError("请选择论文中的一张候选图。")
    selected["bbox"] = _validated_bbox(selected["bbox"], 0.000001)
    source = Path(pdf_path).read_bytes()
    digest = hashlib.sha256(source).hexdigest()
    if selected["id"] != _figure_id(digest, selected):
        raise ValueError("候选图与当前论文版本不匹配，请重新选择。")
    if progress:
        progress(10, "正在读取所选插图的原文页")
    with fitz.open(stream=source, filetype="pdf") as document:
        if max(selected["page"], selected["caption_page"]) > len(document):
            raise ValueError("所选页码超出论文范围。")
        directory = Path(figures_dir)
        directory.mkdir(parents=True, exist_ok=True)
        return _render(document[selected["page"] - 1], selected, directory, progress)


def extract_figure_region(pdf_path, figures_dir, page, bbox):
    """Extract a rectangle in normalized, displayed-page coordinates (1-based page)."""
    if type(page) is not int or page < 1:
        raise ValueError("请选择有效的论文页码。")
    bbox = _validated_bbox(bbox, 0.002)
    source = Path(pdf_path).read_bytes()
    digest = hashlib.sha256(source).hexdigest()
    with fitz.open(stream=source, filetype="pdf") as document:
        if page > len(document):
            raise ValueError("所选页码超出论文范围。")
        pdf_page = document[page - 1]
        entry = _entry(pdf_page, _absolute_box(pdf_page, bbox), digest)
        directory = Path(figures_dir)
        directory.mkdir(parents=True, exist_ok=True)
        return _render(pdf_page, entry, directory)
