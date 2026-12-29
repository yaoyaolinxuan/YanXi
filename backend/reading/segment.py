"""按页进行语义分组，生成阅读块、截图和逐页校验报告。"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock
import unicodedata

import pymupdf as fitz

from backend.library.pdf_runtime import PDF_LOCK as _PDF_LOCK
from .llm import LLMError, call_json
from .store import paper_folder
from .pdf_blocks import crop, crop_stack, graphics, raw_blocks, render_page


KINDS = ("text", "title", "figure", "table", "equation", "header_footer")
ID_LIST = {"type": "array", "items": {"type": "string"}}
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["groups"],
    "properties": {"groups": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["members", "kind", "caption"],
        "properties": {"members": ID_LIST, "kind": {"type": "string", "enum": list(KINDS)},
                       "caption": ID_LIST},
    }}},
}
TEMPLATE = Path(__file__).parent / "prompts" / "segment.md"
# MuPDF 的调用串行，耗时的模型请求可以跨页并行。
_MERGE_LOCK = Lock()


_SECTION_NUMBER = re.compile(r"^(?:\d+(?:\.\d+)*|[IVXLCDM]+|[一二三四五六七八九十]+)(?:[.)、:]\s*|\s+)")
_REFERENCES = re.compile(
    r"references(?: and bibliography)?|bibliography|works cited|literature cited|参\s*考\s*文\s*献", re.I)
_APPENDIX = re.compile(
    r"(?:appendix|appendices)(?: [a-z0-9])?|附录(?: ?[a-z0-9一二三四五六七八九十])?|"
    r"supplement(?:al|ary)?(?: (?:materials?|information|appendix))?|补充材料", re.I)
_SUPPLEMENT = re.compile(r"supplement(?:al|ary) (?:experiments?|results?)|补充(?:实验|结果)", re.I)
_LETTER_SECTION = re.compile(r"^[A-Z](?:\.\d+)*(?:[.:、)]\s*|\s+)(.+)$")
_EXTRA_EXPERIMENTS = re.compile(r"(?:additional|more|further|extra) (?:experiments?|experimental results|results)", re.I)


def _deferred_heading(block: dict, after_references: bool) -> str | None:
    # Some imported PDFs label all headings as text. Match complete original
    # headings only, never captions, translated text or mentions in prose.
    if block.get("kind", "text") not in ("title", "text"):
        return None
    text = " ".join(unicodedata.normalize("NFKC", block.get("en") or "").split())
    heading = _SECTION_NUMBER.sub("", text).rstrip(":.。 ")
    if _REFERENCES.fullmatch(heading):
        return "references"
    if _APPENDIX.fullmatch(heading) or _SUPPLEMENT.fullmatch(text.rstrip(":.。 ")):
        return "appendix"
    if len(text) > 100 or re.search(r"[.!?。！？;；,，]$|\.\s*\.|\s\d+$", text):
        return None
    prefix = _APPENDIX.match(heading)
    if prefix and re.fullmatch(r" *[.:、–—-] *.+", heading[prefix.end():]):
        return "appendix"
    if re.fullmatch(r"(?i:appendix [a-z0-9]) [A-Z][^.,;]*|附录 ?[a-zA-Z0-9一二三四五六七八九十] [^。；，]+", heading):
        return "appendix"
    if after_references and (heading.lower() in ("contents", "table of contents", "目录")
                             or _EXTRA_EXPERIMENTS.fullmatch(heading)):
        return "appendix"
    match = _LETTER_SECTION.fullmatch(text)
    if match:
        name = match.group(1)
        if _EXTRA_EXPERIMENTS.fullmatch(name) or _APPENDIX.fullmatch(name) or _SUPPLEMENT.fullmatch(name):
            return "appendix"
        if after_references and re.fullmatch(r"[A-Z][^.,;:()]{2,80}", name):
            return "appendix"
    return None


_CONCLUSION = re.compile(
    r"(?:discussion (?:and|&) )?conclusions?(?: (?:and|&|with) (?:future (?:work|research|directions?|perspectives?)|outlook|perspectives?))?"
    r"|concluding remarks(?: and future work)?|(?:结论|总结)(?:[与和及、](?:展望|未来工作|未来研究|未来展望))?", re.I)
_BACK_MATTER = re.compile(
    r"acknowledg(?:e)?ments?|funding(?: statement| sources?)?|author contributions?|"
    r"contributions? of authors|credit authorship contribution statement|"
    r"conflicts? of interest|(?:declaration of )?competing interests?|ethics? (?:statement|declaration)|"
    r"(?:data|code|data and code|code and data) availability(?: statement)?|"
    r"(?:broader )?impact statement|declarations?|disclosure statement|genai usage disclosure|"
    r"致谢|基金(?:资助|项目)|利益冲突声明|作者贡献|数据可用性声明", re.I)
_HEADING_PREFIX = re.compile(
    r"^(?:(?:第([一二三四五六七八九十百0-9]+)([章节]))\s*|"
    r"(\d+(?:\.\d+)*|[IVXLCDM]+|[一二三四五六七八九十百]+)(?:[.)、:]\s*|\s+))")
_CONTENTS = re.compile(r"contents|table of contents|目\s*录", re.I)
_CHINESE_NUMBERS = ("", "一", "二", "三", "四", "五", "六", "七", "八", "九")


def _heading_number(value):
    if value and value[0].isdigit():
        return "decimal", tuple(map(int, value.split(".")))
    # Single C. / D. etc. in IEEE papers usually denote subsections. Do not
    # mistake them for chapters 100 / 500. Limit roman peers to plausible numbers.
    if value and re.fullmatch(r"X{0,3}(?:IX|IV|V?I{0,3})", value):
        digits = [{"I": 1, "V": 5, "X": 10}[c] for c in value]
        return "roman", (sum(-n if n < following else n for n, following in
                             zip(digits, digits[1:] + [0])),)
    if value and re.fullmatch(r"[一二三四五六七八九]?十?[一二三四五六七八九]?", value):
        tens, sep, units = value.partition("十")
        if sep:
            return "cn", (10 * (_CHINESE_NUMBERS.index(tens) or 1) + _CHINESE_NUMBERS.index(units),)
        if len(value) == 1:
            return "cn", (_CHINESE_NUMBERS.index(value),)
    return "", ()


def _heading_info(block, text):
    """Read only explicit hierarchy. An unnumbered title need not be a new top-level section."""
    match = _HEADING_PREFIX.match(text)
    number = (match[1] or match[3]) if match else ""
    unit = match[2] if match else None
    name = text[match.end():] if match else text
    level = block.get("heading_level", block.get("level"))
    explicit = type(level) is int and level > 0
    system, ordinal = _heading_number(number)
    if not explicit:
        level = 2 if unit == "节" else len(ordinal) or None
    return name.strip().rstrip(":.。 "), (level, unit or system, ordinal, explicit)


def _next_heading(block, name, hierarchy, conclusion):
    level, system, ordinal, explicit = hierarchy
    depth, previous, number, known = conclusion
    if system == previous and ordinal and number and ordinal <= number:
        return False
    comparable = (system == previous and ordinal and number) or (explicit and known)
    if depth and level and comparable and block.get("kind") == "title":
        return not re.search(r"[.!?。！？;；,，]$", name)
    # Unnumbered "Future work" or "Limitations" may still be part of the
    # conclusion. Only unambiguous back matter is safe in the absence of levels.
    return bool(_BACK_MATTER.fullmatch(name))


def deferred_sections(blocks: list[dict]) -> list[dict]:
    """Inclusive ranges by original block, never by translated headings or page breaks."""
    sections = []
    conclusion = None
    contents_page = None
    texts = [" ".join(unicodedata.normalize("NFKC", block.get("en") or "").split()) for block in blocks]
    header_candidates = Counter(text.casefold() for block, text in zip(blocks, texts)
                                if block.get("bbox") and len(block["bbox"]) == 4 and block["bbox"][1] < 56)
    for block, text in zip(blocks, texts):
        previous = sections[-1]["kind"] if sections else None
        page = block.get("page", 0)
        if not previous and _CONTENTS.fullmatch(text.rstrip(":")):
            contents_page = page
        if contents_page is not None and (page != contents_page or not page) and (
                re.fullmatch(r"(?:(?:1|I)[.]? )?(?:introduction|abstract|引言|摘要|绪论)", text, re.I)
                or (block.get("kind") == "text" and len(text) > 80 and not re.search(r"\s\d+$", text))):
            contents_page = None
        box = block.get("bbox")
        header = box and len(box) == 4 and (box[3] <= 30 or
                   (box[1] < 56 and header_candidates[text.casefold()] > 1))
        # Even if the PDF grouping mistook a running header or a contents row
        # for a heading, it must not suppress the rest of the article.
        eligible = (block.get("kind", "text") in ("title", "text") and contents_page is None
                    and 0 < len(text) <= 120 and not header
                    and not re.search(r"\.[ .]*\.|…|\s\d+$", text))
        kind = None
        if eligible:
            name, hierarchy = _heading_info(block, text)
            level = hierarchy[0]
            kind = _deferred_heading(block, previous == "references")
            if previous in (None, "after_conclusion") and _CONCLUSION.fullmatch(name):
                # A subsection can have its own conclusion before the experiments.
                # Prefer a later peer or parent conclusion, up to a reliable tail.
                if (not conclusion or (level and conclusion[0] and level <= conclusion[0])
                        or (previous and (not level or not conclusion[0]))):
                    sections.clear()
                    conclusion = hierarchy
                    previous = None
                kind = None
            elif conclusion and previous in (None, "after_conclusion"):
                if level and level > (conclusion[0] or 1):
                    kind = None
                elif not kind and _next_heading(block, name, hierarchy, conclusion):
                    kind = "after_conclusion"
        if kind and (kind != previous or kind == "after_conclusion"):
            sections.append({"kind": kind, "start_id": block["id"], "end_id": block["id"]})
        elif sections:
            sections[-1]["end_id"] = block["id"]
    return sections


def build_prompt(raw: list[dict]) -> str:
    rows = [
        json.dumps({**{k: v for k, v in block.items() if k not in ("lines", "line_texts")},
                    "bbox": [round(v) for v in block["bbox"]],
                    "text": block["text"][:100]}, ensure_ascii=False)
        for block in raw
    ]
    return TEMPLATE.read_text(encoding="utf-8") + "\n".join(rows)


def validate(raw_ids, groups) -> list[str]:
    expected = set(raw_ids)
    used = Counter()
    errors = []
    if not isinstance(groups, list):
        errors.append("groups 必须是数组")
        groups = []
    for index, group in enumerate(groups, 1):
        prefix = f"第 {index} 组"
        if not isinstance(group, dict):
            errors.append(f"{prefix}必须是对象")
            continue
        kind = group.get("kind")
        if kind not in KINDS:
            errors.append(f"{prefix}类型无效：{kind}")
        members = group.get("members")
        if not isinstance(members, list) or not members or not all(isinstance(i, str) for i in members):
            errors.append(f"{prefix}的 members 必须是非空 ID 数组")
            members = []
        used.update(members)
        caption = group.get("caption")
        if not isinstance(caption, list) or not all(isinstance(i, str) for i in caption):
            errors.append(f"{prefix}的 caption 必须是 ID 数组")
            continue
        if caption and kind not in ("figure", "table"):
            errors.append(f"{prefix}非图表组的 caption 应为空")
        for rid in caption:
            if rid not in members:
                errors.append(f"{prefix}的 caption {rid} 不在 members 中")
        if len(caption) != len(set(caption)):
            errors.append(f"{prefix}的 caption 有重复 ID")
    for rid in sorted(expected - used.keys()):
        errors.append(f"缺少 {rid}")
    for rid, count in used.items():
        if count > 1:
            errors.append(f"重复 {rid}（{count} 次）")
        if rid not in expected:
            errors.append(f"未知 ID {rid}")
    return errors


def _fallback(raw, bounds):
    groups = []
    for block in raw:
        rect = fitz.Rect(block["bbox"])
        near_edge = (rect.y1 <= bounds.y0 + 0.06 * bounds.height or
                     rect.y0 >= bounds.y1 - 0.06 * bounds.height)
        kind = "header_footer" if near_edge and len(block["text"]) <= 100 else "text"
        groups.append({"members": [block["id"]], "kind": kind, "caption": []})
    return groups


def _group_page(raw, bounds, image, cache, force, no_llm):
    raw_ids = [block["id"] for block in raw]
    if not force and cache.is_file():
        saved = json.loads(cache.read_text(encoding="utf-8"))
        if not validate(raw_ids, saved["groups"]):
            # 离线预览也要留住原始模型结果；切回模型模式时可以直接恢复。
            if no_llm:
                saved.update(groups=_fallback(raw, bounds), fallback=True)
            elif saved["fallback"] and saved["attempts"]:
                last = saved["attempts"][-1]["output"]
                groups = last.get("groups") if isinstance(last, dict) else None
                if not validate(raw_ids, groups):
                    saved.update(groups=groups, fallback=False)
            # 回退分组只供预览。重试时要重新调用模型，不能永久复用失败结果。
            if no_llm or not saved["fallback"]:
                return saved

    attempts = []
    errors = []
    groups = None
    if not no_llm:
        prompt = build_prompt(raw)
        for _ in range(2):
            try:
                response = call_json(prompt, SCHEMA, images=[image])
            except (LLMError, OSError) as exc:
                errors.append(f"模型调用失败：{exc}")
                attempts.append({"output": None, "errors": [errors[-1]]})
                break
            candidate = response.get("groups") if isinstance(response, dict) else None
            issues = validate(raw_ids, candidate)
            attempts.append({"output": response, "errors": issues})
            if not issues:
                groups = candidate
                break
            errors.extend(issues)
            prompt += "\n上次分组的校验错误如下。请重新输出本页的完整分组。\n" + "\n".join(issues)

    return {"groups": _fallback(raw, bounds) if groups is None else groups,
            "fallback": groups is None, "attempts": attempts, "errors": errors}


def _union(ids, by_id):
    rect = fitz.Rect()
    for rid in ids:
        rect |= by_id[rid]["bbox"]
    return rect


def _line_runs(ids, by_id, others):
    """把成员的行按阅读顺序合成若干矩形：再并一行就会碰到别的组时另起一段。"""
    walls = [fitz.Rect(o["bbox"]) + (1, 1, -1, -1) for o in others]
    runs, current = [], None
    for rid in ids:
        for line in by_id[rid].get("lines") or [by_id[rid]["bbox"]]:
            line = fitz.Rect(line)
            merged = line if current is None else current | line
            if current is not None and any(merged.intersects(w) for w in walls):
                runs.append(current)
                current = line
            else:
                current = merged
    return runs + [current] if current is not None else runs


def _pad_runs(runs, pad=2):
    """四边留余量；相邻两段在同一栏上下挨着时在中线切开，免得截进对方半行字。
    分处左右两栏的两段不切：中线会把左栏截掉一半。"""
    padded = [r + (-pad, -pad, pad, pad) for r in runs]
    for upper, lower, a, b in zip(runs, runs[1:], padded, padded[1:]):
        same_column = upper.x0 < lower.x1 and lower.x0 < upper.x1
        if same_column and lower.y0 >= upper.y0 and a.y1 > b.y0:
            a.y1 = b.y0 = (upper.y1 + lower.y0) / 2
    return padded


def _graphic_region(bounds, members, caption, others):
    middle = (bounds.x0 + bounds.x1) / 2
    left, right = bounds.x0, bounds.x1
    if caption.width <= 0.6 * bounds.width:
        # 允许栏边稍过中线；跨栏且居中的图注按通栏处理。
        if caption.x0 + 0.8 * caption.width <= middle:
            right = max(middle, caption.x1)
        elif caption.x1 - 0.8 * caption.width >= middle:
            left = min(middle, caption.x0)
    top, bottom = bounds.y0, bounds.y1
    for block in others:
        rect = fitz.Rect(block["bbox"])
        if rect.x1 <= left or rect.x0 >= right:
            continue
        if rect.y1 <= members.y0:
            top = max(top, rect.y1)
        elif rect.y0 >= members.y1:
            bottom = min(bottom, rect.y0)
    return fitz.Rect(left, top, right, bottom)


# 正文块截图拼起来超过这个高度（pt）就按段落拆开：太长的块原文和译文无法同屏对照。
MAX_TEXT_HEIGHT = 320
TARGET_TEXT_HEIGHT = 200


def _stacked_height(lines):
    """按阅读顺序把同一栏里相邻的行并成段，返回各段高度之和，即竖着拼图后的高度。"""
    total, run = 0, None
    for rect in lines:
        if run is not None and rect.x0 < run.x1 and run.x0 < rect.x1:
            run |= rect
        else:
            total += run.height if run is not None else 0
            run = fitz.Rect(rect)
    return total + (run.height if run is not None else 0)


def _paragraphs(lines):
    """lines 是 (原始块 ID, 行矩形, 行文字)。首行缩进或上一行没写满时另起一段；跨栏接排的段落不断开。"""
    paragraphs = []
    for i, (_, rect, _) in enumerate(lines):
        column = [r for _, r, _ in lines if r.x0 < rect.x1 and rect.x0 < r.x1]
        left, right = min(r.x0 for r in column), max(r.x1 for r in column)
        prev = lines[i - 1] if i else None
        new = (prev is None or rect.x0 > left + 5
               or (prev[1].x0 < rect.x1 and rect.x0 < prev[1].x1 and prev[1].x1 < right - 12))
        if new:
            paragraphs.append([])
        paragraphs[-1].append(lines[i])
    return paragraphs


def _split_long_text(group, by_id):
    """把过长的正文组按段落（段太长时按行）切成几组，返回 [(组, 新的原始块), ...]；不用拆时返回 None。"""
    lines = [(rid, fitz.Rect(rect), text) for rid in group["members"]
             for rect, text in zip(by_id[rid].get("lines") or [], by_id[rid].get("line_texts") or [])]
    if not lines or _stacked_height([r for _, r, _ in lines]) <= MAX_TEXT_HEIGHT:
        return None
    pieces = []
    for paragraph in _paragraphs(lines):
        size = max(1, round(_stacked_height([r for _, r, _ in paragraph]) / TARGET_TEXT_HEIGHT))
        step = -(-len(paragraph) // size)
        pieces += [paragraph[i:i + step] for i in range(0, len(paragraph), step)]
    chunks = [[]]
    for piece in pieces:
        if chunks[-1] and _stacked_height([r for _, r, _ in chunks[-1] + piece]) > TARGET_TEXT_HEIGHT:
            chunks.append([])
        chunks[-1] += piece
    result = []
    for k, chunk in enumerate(chunks, 1):
        members = []
        for rid in dict.fromkeys(rid for rid, _, _ in chunk):
            mine = [(r, t) for line_rid, r, t in chunk if line_rid == rid]
            text = re.sub(r"(?<=[^\W\d_])[-\u00ad]\n(?=[^\W\d_])", "", "\n".join(t for _, t in mine))
            bbox = fitz.Rect()
            for r, _ in mine:
                bbox |= r
            members.append({**by_id[rid], "id": f"{rid}.{k}", "bbox": list(bbox),
                            "text": text.replace("\n", " "),
                            "lines": [list(r) for r, _ in mine], "line_texts": [t for _, t in mine]})
        result.append(({**group, "members": [m["id"] for m in members], "caption": []}, members))
    return result


def _make_blocks(page, paper_id, page_num, folder, raw, groups):
    expanded = []
    for group in groups:
        split = _split_long_text(group, {b["id"]: b for b in raw}) if group["kind"] == "text" else None
        if split is None:
            expanded.append(group)
            continue
        old = set(group["members"])
        raw = [b for b in raw if b["id"] not in old] + [m for _, members in split for m in members]
        expanded += [g for g, _ in split]
    groups = expanded
    by_id = {block["id"]: block for block in raw}
    shapes = []
    if any(g["kind"] in ("figure", "table") for g in groups):
        page_graphics = graphics(page)
        shapes = page_graphics["images"] + page_graphics["drawings"]
    blocks, warnings = [], []
    for group in groups:
        kind = group["kind"]
        if kind == "header_footer":
            continue
        ids = group["members"]
        member_ids = set(ids)
        others = [b for b in raw if b["id"] not in member_ids]
        rect = _union(ids, by_id)
        text_ids = ids
        if kind in ("figure", "table"):
            caption_ids = group["caption"] or ids
            # 图只留图注；表格要把单元格文字也放进 en，摘要和问答才能引用表里的数字
            text_ids = caption_ids if kind == "figure" else caption_ids + [i for i in ids if i not in caption_ids]
            region = _graphic_region(page.rect, rect, _union(caption_ids, by_id), others)
            for shape in shapes:
                if shape.intersects(region):
                    rect |= shape

        rect = (rect + (-4, -4, 4, 4)) & page.rect
        bbox = [round(v, 1) for v in rect]
        block_id = f"p{page_num}-b{len(blocks) + 1}"
        filename = f"{block_id}.png"
        intruders = []
        for other in others:
            original = fitz.Rect(other["bbox"])
            overlap = abs(fitz.Rect(bbox) & original)
            if overlap > 0.30 * abs(original):
                intruders.append((other["id"], overlap / abs(original)))
        if intruders and kind not in ("figure", "table"):
            # 正文绕图排版：外接矩形会截进旁边的图，改成逐个原始块截图再竖着拼
            crop_stack(page, _pad_runs(_line_runs(ids, by_id, others)), folder / "img" / filename)
        else:
            crop(page, bbox, folder / "img" / filename)
            warnings += [f"{block_id} 可能截进了别的块 {rid}（覆盖 {share:.0%}）" for rid, share in intruders]
        blocks.append({
            "id": block_id, "paper_id": paper_id, "page": page_num, "bbox": bbox, "kind": kind,
            "img": (Path("data/papers") / paper_folder(paper_id) / "img" / filename).as_posix(),
            "en": " ".join(by_id[rid]["text"] for rid in text_ids), "zh": "", "notes": [],
        })
    return blocks, warnings


def _write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False, mode="w", encoding="utf-8") as tmp:
        json.dump(value, tmp, ensure_ascii=False, indent=2)
        tmp.write("\n")
        tmp.close()
        Path(tmp.name).replace(path)


def segment_page(pdf_path, paper_id, page_num, *, force=False, no_llm=False) -> list[dict]:
    """处理从 1 开始的一页，返回该页的 Block，并保存截图和分组报告。"""
    folder = Path(pdf_path).parent
    image = folder / "pages" / f"p{page_num}.png"
    cache = folder / "seg" / f"p{page_num}.json"
    with _PDF_LOCK, fitz.open(pdf_path) as doc:
        if not 1 <= page_num <= len(doc):
            raise ValueError(f"页码 {page_num} 超出范围 1–{len(doc)}")
        page = doc[page_num - 1]
        raw = raw_blocks(page)
        bounds = page.rect
        render_page(page, image)
    report = _group_page(raw, bounds, image, cache, force, no_llm)
    with _PDF_LOCK, fitz.open(pdf_path) as doc:
        blocks, warnings = _make_blocks(doc[page_num - 1], paper_id, page_num, folder, raw, report["groups"])
    report.update(raw_count=len(raw), group_count=len(report["groups"]), warnings=warnings)
    _write_json(cache, report)
    return blocks


def segment_pdf(pdf_path, paper_id, pages, workers=4, *, force=False, no_llm=False) -> list[dict]:
    """并发分组，将本次处理的整页替换进 blocks.json，返回合并后的全部块。"""
    pdf_path = Path(pdf_path)
    selected = sorted(set(pages))
    with _PDF_LOCK, fitz.open(pdf_path) as doc:
        if any(not 1 <= n <= len(doc) for n in selected):
            raise ValueError(f"页码必须在 1–{len(doc)} 之间")

    def process(number):
        return segment_page(pdf_path, paper_id, number, force=force, no_llm=no_llm)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        new_pages = list(pool.map(process, selected))
    path = pdf_path.parent / "blocks.json"
    with _MERGE_LOCK:
        existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        merged = [block for block in existing if block["page"] not in selected]
        merged.extend(block for page in new_pages for block in page)
        merged.sort(key=lambda b: (b["page"], int(b["id"].rsplit("-b", 1)[1])))
        _write_json(path, merged)
    return merged


def _pages(value):
    numbers = set()
    for part in value.split(","):
        ends = part.split("-")
        if len(ends) > 2 or not all(v.strip().isdecimal() for v in ends):
            raise argparse.ArgumentTypeError("请使用页码或范围，例如 1-3,5")
        first, last = int(ends[0]), int(ends[-1])
        if not 1 <= first <= last:
            raise argparse.ArgumentTypeError("页码应从 1 开始，范围须按升序填写")
        numbers.update(range(first, last + 1))
    return sorted(numbers)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf_path", type=Path)
    parser.add_argument("--paper-id", required=True)
    parser.add_argument("--pages", required=True, type=_pages, help="页码或范围，例如 1-3,5")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--force", action="store_true", help="忽略已有分组缓存")
    parser.add_argument("--no-llm", action="store_true", help="离线使用单块退回方案")
    args = parser.parse_args()
    segment_pdf(args.pdf_path, args.paper_id, args.pages, args.workers, force=args.force, no_llm=args.no_llm)
    for n in args.pages:
        report = json.loads((args.pdf_path.parent / "seg" / f"p{n}.json").read_text(encoding="utf-8"))
        print(f"第 {n} 页：原始块 {report['raw_count']}，分组 {report['group_count']}，"
              f"退回{'是' if report['fallback'] else '否'}，校验错误 {len(report['errors'])}，"
              f"切字警告 {len(report['warnings'])}")
        for message in report["errors"] + report["warnings"]:
            print(f"  {message}")


if __name__ == "__main__":
    main()
