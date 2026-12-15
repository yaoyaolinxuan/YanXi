"""提取 PDF 的文字和图形，所有外框都使用页面显示方向的 pt 坐标。"""

from pathlib import Path
import re

import pymupdf as fitz


def raw_blocks(page) -> list[dict]:
    flags = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
    blocks = []
    for block in page.get_text("dict", flags=flags, sort=False)["blocks"]:
        if block["type"] != 0:
            continue
        lines = []
        line_rects = []
        sizes = []
        bold_chars = total_chars = 0
        for line in block["lines"]:
            spans = line["spans"]
            line_text = "".join(span["text"] for span in spans).strip()
            if not line_text:
                continue
            lines.append(line_text)
            line_rects.append(list(fitz.Rect(line["bbox"]) * page.rotation_matrix))
            for span in spans:
                length = len(span["text"].strip())
                if length:
                    sizes.append(span["size"])
                    total_chars += length
                    if span["flags"] & fitz.TEXT_FONT_BOLD:
                        bold_chars += length
        if lines:
            text = re.sub(r"(?<=[^\W\d_])[-\u00ad]\n(?=[^\W\d_])", "", "\n".join(lines))
            blocks.append({
                "id": f"r{len(blocks) + 1}",
                "bbox": list(fitz.Rect(block["bbox"]) * page.rotation_matrix),
                "text": text.replace("\n", " "),
                "size": max(sizes),
                "bold": bold_chars * 2 > total_chars,
                "lines": line_rects,
                "line_texts": lines,
            })
    return blocks


def _cluster(rects, distance=3):
    """按外框间距合并矢量路径，包括零高度的横线。"""
    remaining = list(rects)
    clusters = []
    while remaining:
        group = fitz.Rect(remaining.pop())
        while True:
            count = len(remaining)
            for index in reversed(range(count)):
                rect = remaining[index]
                if (rect.x0 <= group.x1 + distance and group.x0 <= rect.x1 + distance
                        and rect.y0 <= group.y1 + distance and group.y0 <= rect.y1 + distance):
                    group.include_point(rect.tl)
                    group.include_point(rect.br)
                    remaining.pop(index)
            if len(remaining) == count:
                break
        clusters.append(group)
    return clusters


def _visible_paths(page):
    """保留绘图状态中的裁剪框，避免图形的隐藏部分伸进正文。"""
    try:
        paths = page.get_drawings(extended=True)
    except TypeError:
        return page.get_drawings()
    clips, visible = [], []
    for path in paths:
        level = path["level"]
        while clips and clips[-1][0] >= level:
            clips.pop()
        if path["type"] == "clip":
            clips.append((level, path["scissor"]))
        elif path["type"] != "group":
            rect = fitz.Rect(path["rect"])
            for _, clip in clips:
                # 交集退化成线段时仍保留，可能是表格横线。
                rect = fitz.Rect(max(rect.x0, clip.x0), max(rect.y0, clip.y0),
                                 min(rect.x1, clip.x1), min(rect.y1, clip.y1))
            if rect.is_valid:
                visible.append({"rect": rect})
    return visible


def graphics(page) -> dict:
    images = []
    matrix = page.rotation_matrix
    image_info = page.get_image_info()
    visible = {}
    if image_info:
        # 同一文字页中的图像编号与 get_image_info 对应，外框计入了 PDF 裁剪。
        flags = fitz.TEXTFLAGS_BLOCKS | fitz.TEXT_PRESERVE_IMAGES
        visible = {b[5]: b[:4] for b in page.get_text("blocks", flags=flags) if b[6] == 1}
    for image in image_info:
        rect = fitz.Rect(image["bbox"])
        if image["number"] in visible:
            rect &= visible[image["number"]]
        if rect.is_empty:
            continue
        rect = (rect * matrix) & page.rect
        if abs(rect) >= 9:
            images.append(rect)

    paths = _visible_paths(page)
    if hasattr(page, "cluster_drawings"):
        try:
            clusters = page.cluster_drawings(clip=page.rect * page.derotation_matrix,
                                             drawings=paths, final_filter=False)
        except TypeError:
            # 旧版会过滤细线，补回被过滤的细线以保留表格边界。
            clusters = page.cluster_drawings()
            clusters.extend(p["rect"] for p in paths
                            if min(p["rect"].width, p["rect"].height) <= 3)
    else:
        clusters = _cluster(p["rect"] for p in paths)

    drawings = []
    for rect in clusters:
        rect = fitz.Rect(rect)
        # 单条路径的几何外框可能没有面积，给长线留出可相交的笔画宽度。
        if abs(rect) < 9 and max(rect.width, rect.height) < 8:
            continue
        if rect.width == 0:
            rect.x0 -= 0.25
            rect.x1 += 0.25
        if rect.height == 0:
            rect.y0 -= 0.25
            rect.y1 += 0.25
        rect = (rect * matrix) & page.rect
        if not rect.is_empty:
            drawings.append(rect)
    return {"images": images, "drawings": drawings}


def crop(page, rect, path, dpi=200):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    page.get_pixmap(dpi=dpi, clip=fitz.Rect(rect) & page.rect, alpha=False).save(path)


def crop_stack(page, rects, path, dpi=200, gap=4):
    """把几个矩形按顺序从上到下拼成一张图。正文绕图排版时用，免得外接矩形截进旁边的图。"""
    rects = [r for r in (fitz.Rect(r) & page.rect for r in rects) if not r.is_empty]
    out = fitz.open()
    canvas = out.new_page(width=max(r.width for r in rects),
                          height=sum(r.height for r in rects) + gap * (len(rects) - 1))
    y = 0
    for r in rects:
        canvas.show_pdf_page(fitz.Rect(0, y, r.width, y + r.height), page.parent, page.number, clip=r)
        y += r.height + gap
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas.get_pixmap(dpi=dpi, alpha=False).save(path)


def render_page(page, path, dpi=110):
    crop(page, page.rect, path, dpi)
