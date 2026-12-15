"""Extract reusable writing structures from an original paper and its page manifest."""

import hashlib
import re
import unicodedata
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from urllib.parse import quote

from .init_catalog import CatalogProblem
from .pdf_runtime import PDF_LOCK


INTRO = re.compile(r"(?:general\s+)?(?:introduction|introductory remarks)|引言|绪论|前言|导言|序论|引论")
FRONT = re.compile(r"abstract(?: and (?:key\s*words|index terms))?|summary|table of contents|contents|"
                   r"key\s*words|index terms|摘\s*要|目\s*录|关键词|关\s*键\s*词")
END = re.compile(r"(?:references(?: and bibliography)?|bibliography|works cited|literature cited)(?:\s*[:：].*)?|"
                 r"appendi(?:x|ces)(?:(?:\s+[a-z0-9]+)?\s*[:：–—-].*|\s+[a-z0-9])?|"
                 r"supplement(?:ary|al)?(?: (?:materials?|information|appendi(?:x|ces)))?(?:\s*[:：].*)?|"
                 r"参考文献(?:\s*[:：].*)?|附录(?:\s*[a-z一二三四五六七八九十\d])?(?:\s*[:：].*)?|补充材料(?:\s*[:：].*)?")
OTHER = re.compile(r"acknowledg(?:e)?ments?\b.*|(?:author )?contributions?|(?:author )?declarations?\b.*|"
                   r"(?:ethics|reproducibility|impact|funding|disclosure|availability) statements?\b.*|"
                   r"(?:funding|conflicts? of interest|competing interests|(?:data|code) availability)\b.*|"
                   r"致谢.*|基金项目.*|利益冲突.*|作者贡献.*|数据可用性.*|伦理声明.*")
KNOWN = re.compile(r"related (?:work|works|literature)|(?:literature )?review|background(?: and motivation)?|"
                   r"preliminaries|materials(?: and methods)?|(?:proposed )?methods?|methodology|"
                   r"research design|study area|sampling|data collection|analysis|findings|evaluation|experiment(?:s|al (?:setup|design|results))|"
                   r"(?:main )?results(?: and discussion)?|discussion|limitations?|"
                   r"conclusions?(?: and future work)?|future work|相关工作|研究背景|文献综述|材料与方法|"
                   r"研究设计|研究对象|资料来源|研究发现|理论框架|方法(?:学)?|研究方法|实验(?:设计|结果)?|结果(?:与讨论)?|讨论|局限性|结论(?:与展望)?|总结|展望")
NUMBER = re.compile(r"^(\d+(?:\s*\.\s*\d+)*|[A-Z](?:\.\d+)+|[IVXLCDM]{2,8}|[A-Z])"
                    r"(?:\s*[.、)]\s*|\s+)(?=\S)(.*)$")
CHAPTER = re.compile(r"^(第\s*[零一二三四五六七八九十百\d]+\s*[章节篇部]|"
                     r"(?:chapter|part|section)\s+\d+(?:\.\d+)*)(?:[\s.、:：]+)?(.+)$", re.I)
CHINESE_NUMBER = re.compile(r"^([一二三四五六七八九十百]+)\s*[、.．]\s*(.+)$")
TERMINAL = re.compile(r"[.!?。！？][”’\"')）\]]*$")
CJK = re.compile(r"[\u3400-\u9fff]")
PAGE_FURNITURE = re.compile(r"\d+|arxiv:\S+.*|(?:[*†‡]+\s*)?(?:equal contribution|corresponding author).*|"
                            r"(?:figure|fig\.?|table|图|表)\s*\d+\s*[.:：].*", re.I)
BULLET = re.compile(r"^(?:[•●○▪◦‣]|[-–]\s|\([a-z0-9]+\)\s|[（(][一二三四五六七八九十]+[)）])", re.I)
SENTENCE = re.compile(r"(?<=[。！？!?])\s*|(?<=\.)\s+(?=[A-Z])")

# Strong cues are ordered by the specificity of the rhetorical function they identify.
MOVES = (
    ("roadmap", "交代文章结构", "说明接下来的章节分别回答什么问题，让读者知道到哪里寻找关键内容。",
     r"the (?:remainder|rest) of (?:this|the) (?:article|paper)|paper is organi[sz]ed|本文(?:其余|余下|结构安排|组织如下)|下文(?:安排|分为)"),
    ("contributions", "归纳研究贡献", "把贡献写成可核对的陈述，逐项指出新增了什么以及如何验证。",
     r"(?:the|our|main|key) (?:main )?contributions? (?:of|are|include|can be)|we make the following contributions|(?:本文|本研究|主要)贡献|贡献如下"),
    ("question", "提出研究问题", "把前文的争议或不足转成一个可以用材料、数据或推理回答的问题。",
     r"(?:pose|ask|address|raise|investigate) (?:the following|this|a research) (?:\w+ )?question|research questions? (?:is|are|:)|we (?:ask|investigate) whether|研究问题(?:是|为|如下)|本文(?:旨在回答|试图回答)"),
    ("implications", "说明结论与启示", "从已有结果推出一项有依据的启示，并说明它在哪些条件下成立。",
     r"we (?:therefore )?conclude|these findings (?:suggest|imply)|this finding (?:suggests|implies)|(?:由此|据此|综上)(?:可见|说明|可知)|这(?:些)?一?发现(?:表明|提示)"),
    ("approach", "提出研究方案", "给出你的核心思路和验证设计，并解释它如何回应前文提出的问题。",
     r"we (?:here )?(?:propose|introduce|present|develop|design)\b|"
     r"in this (?:study|work|paper),? we (?:pair|combine|apply|test|evaluate|estimate|examine|compare)\b|"
     r"this (?:paper|study) (?:proposes|introduces|presents|develops|examines)|(?:本文|本研究|我们)(?:提出|设计|构建|开发|引入|采用|旨在)"),
    ("hypothesis", "提出研究假设", "写出要检验的关系或机制，说明观察到什么结果会支持你的假设。",
     r"we hypothesi[sz]e\b|our hypothesis\b|(?:本文|本研究|我们)假设"),
    ("findings", "概述主要发现", "给出最能回答研究问题的结果，并交代比较对象、数据或适用条件。",
     r"(?:our|the|experimental|empirical) results? (?:show|indicate|suggest|demonstrat|reveal)|we (?:find that|observed that)|实验结果|研究结果|我们发现"),
    ("gap", "指出现有不足", "说明现有方法在什么条件下失效，以及这一缺口对你的问题有什么影响。",
     r"\bhowever\b|\bnevertheless\b|\b(?:remain|remains) (?:unclear|unexplored|challenging)\b|"
     r"\b(?:lack of|little is known|fail(?:s)? to|limitations? of|(?<!not )limited to|suffer(?:s)? from)\b|"
     r"然而|但是|仍然|尚未|不足|局限|有待|难以|仍缺乏"),
    ("prior_work", "回顾既有工作", "挑选与问题最相关的工作，说明各自解决了什么以及它们之间的联系。",
     r"\b(?:prior|previous|existing|recent) (?:work|studies|research|methods|approaches)\b|"
     r"\bsurveyed\b|\bhas been (?:studied|proposed)\b|既有研究|已有研究|前人|以往|现有方法"),
    ("background", "交代研究背景", "界定任务或研究对象，给出具体情境，并说明它为什么值得研究。",
     r"\b(?:is|are) (?:widely|ubiquitous)\b|\b(?:applications|long-standing|increasingly important)\b|"
     r"广泛|长期以来|近年来|重要性|应用于|随着"),
)
MOVES = tuple((role, heading, prompt, re.compile(cue, re.I)) for role, heading, prompt, cue in MOVES)


@dataclass(frozen=True)
class Line:
    text: str
    page: int
    block: int
    left: float = 0
    right: float = 0
    top: float = 0
    bottom: float = 0
    size: float = 0
    bold: bool = False
    column: int = 0
    margin: float = 0
    body_size: float = 0


@dataclass(frozen=True)
class Heading:
    title: str
    number: str
    level: int
    page: int
    start: int
    end: int
    manifest_id: str = ""


def _clean(text):
    return " ".join(unicodedata.normalize("NFKC", text).replace("\u00ad", "").split())


def _key(text):
    return "".join(char for char in _clean(text).casefold() if char.isalnum())


def _number_and_title(text):
    text = _clean(text)
    for pattern in (CHAPTER, CHINESE_NUMBER, NUMBER):
        match = pattern.fullmatch(text)
        if match:
            number, title = match.groups()
            if re.fullmatch(r"[A-Z]", number) and not re.match(r"^[A-Z]\s*[.、)]", text):
                break
            return re.sub(r"\s*\.\s*", ".", number.strip()), title.lstrip(" .、:：")
    return "", text.lstrip(" .、:：")


def _heading_type(title):
    value = title.casefold().strip(" .:：")
    for category, pattern in (("intro", INTRO), ("front", FRONT), ("end", END), ("other", OTHER), ("known", KNOWN)):
        if pattern.fullmatch(value):
            return category
    return ""


def _heading_text(text):
    return (1 <= len(text) <= 150 and len(text.split()) <= 19 and any(char.isalpha() for char in text)
            and not re.search(r"(?:[.．·…]\s*){3,}|[!。！;,；，]$", text)
            and not PAGE_FURNITURE.fullmatch(text))


def _plain_lines(text, page):
    return [Line(_clean(line), page, index) for index, block in enumerate(re.split(r"\n\s*\n", text.strip()))
            for line in block.splitlines() if line.strip()]


def _pdf_block(block, page, index):
    rows = []
    for raw in block.get("lines", ()):
        if raw["dir"][0] < .9:
            continue
        spans = raw["spans"]
        text = _clean("".join(span["text"] for span in spans))
        if not text:
            continue
        size = max(spans, key=lambda span: len(span["text"]))["size"]
        bold = all(span["flags"] & 16 for span in spans if span["text"].strip())
        left, top, right, bottom = raw["bbox"]
        if rows and abs(rows[-1].top - top) <= size * .3 and left > rows[-1].right - 2:
            prev = rows[-1]
            rows[-1] = replace(prev, text=f"{prev.text} {text}", right=right, bottom=max(prev.bottom, bottom),
                               bold=prev.bold and bold)
        else:
            rows.append(Line(text, page, index, left, right, top, bottom, size, bold))
    return rows


def _geometry_lines(page, number, fitz):
    blocks = [_pdf_block(block, number, index) for index, block in enumerate(
        page.get_text("dict", flags=fitz.TEXTFLAGS_TEXT)["blocks"])]
    blocks = [block for block in blocks if block]
    if not blocks:
        return []
    middle = page.rect.width / 2
    tolerance = page.rect.width * .025
    classes = []
    sizes = Counter()
    other_sizes = Counter()
    for block in blocks:
        left, right = min(line.left for line in block), max(line.right for line in block)
        column = -1 if right <= middle + tolerance and left < middle - tolerance else 1 if left >= middle - tolerance else 0
        classes.append(column)
        for line in block:
            if (len(line.text) >= 35 and len(re.findall(r"\b[^\W\d_]{2,}\b", line.text)) >= 4
                    or len(CJK.findall(line.text)) >= 12):
                sizes[round(line.size, 1)] += len(line.text)
            elif any(char.isalpha() for char in line.text):
                other_sizes[round(line.size, 1)] += len(line.text)
    weights = sizes or other_sizes or {blocks[0][0].size: 1}
    body_size = max(weights, key=weights.get)
    side_counts = Counter(column for column, block in zip(classes, blocks)
                          if any(len(line.text) >= 24 and abs(line.size - body_size) < 1.0 for line in block))
    two_columns = bool(side_counts[-1] and side_counts[1])
    if not two_columns:
        classes = [0] * len(blocks)
    # A centered title, abstract or table can span both columns. Read both sides of each band first.
    spans = sorted(block[0].top for column, block in zip(classes, blocks) if column == 0) if two_columns else []
    margins = {column: min(line.left for c, block in zip(classes, blocks) if c == column
                           for line in block if len(line.text) >= 18)
               for column in set(classes) if any(len(line.text) >= 18 for c, block in zip(classes, blocks)
                                                 if c == column for line in block)}
    ordered = sorted(zip(classes, blocks), key=lambda pair: (
        2 * bisect_left(spans, pair[1][0].top) + 1 if pair[0] == 0 else 2 * bisect_right(spans, pair[1][0].top),
        pair[0], pair[1][0].top, pair[1][0].left,
    ))
    return [replace(line, column=column, margin=margins.get(column, line.left), body_size=body_size)
            for column, block in ordered for line in block]


def _pdf_lines(path):
    if path is None:
        return {}
    try:
        import fitz
    except ImportError:
        return {}
    try:
        with PDF_LOCK, fitz.open(str(path), filetype="pdf") as pdf:
            if pdf.needs_pass:
                return {}
            pages = {number: _geometry_lines(page, number, fitz) for number, page in enumerate(pdf, 1)}
            edge_keys = Counter(key for lines in pages.values() for key in {
                _key(line.text) for line in lines[:1] + lines[-1:]
                if len(line.text) <= 85 and not _heading_type(_number_and_title(line.text)[1])
            })
            return {page: [line for index, line in enumerate(lines)
                           if index not in (0, len(lines) - 1) or edge_keys[_key(line.text)] < 3]
                    for page, lines in pages.items()}
    except (OSError, RuntimeError, ValueError):
        return {}


def _bookmark_titles(document):
    by_page = defaultdict(list)
    for item in document.get("sections", ()):
        reported_number = item.get("number", "")
        number, title = _number_and_title(item["title"])
        if reported_number and not number:
            number = reported_number
        if title:
            by_page[item["page"]].append((item, number, title))
    return by_page


def _heading_candidates(lines, title, bookmarks):
    by_page = defaultdict(list)
    for index, line in enumerate(lines):
        by_page[line.page].append(index)
    headings = []
    paper_title = _key(title)
    numbered_toc = [(item, name) for items in bookmarks.values() for item, number, name in items if number]
    has_numbered_toc = len(numbered_toc) >= 3 and any(item.get("level", 1) > 1 or not _heading_type(name)
                                                      for item, name in numbered_toc)
    boundary = 0
    for page in sorted(set(by_page) | set(bookmarks)):
        indices = by_page[page]
        if indices:
            boundary = indices[-1] + 1
        located = set()
        page_headings = []
        has_contents = any(_key(lines[index].text) in {"contents", "tableofcontents", "目录"} for index in indices[:8])
        list_like = sum(bool(re.search(r"(?:[.．·…]\s*){3,}\d+\s*$", lines[index].text)) for index in indices)
        last = -1
        for index in indices:
            if index < last:
                continue
            line = lines[index]
            at_start = index == indices[0] or lines[index - 1].block != line.block
            styled = bool(line.size and (line.bold or line.size > line.body_size + .75))
            number, name = _number_and_title(line.text)
            options = [(index + 1, number, name)]
            for end in range(index + 1, min(index + 4, indices[-1] + 1)):
                next_line = lines[end]
                if next_line.block != line.block or (styled and next_line.bold != line.bold):
                    break
                combined = _join_lines(lines[index:end + 1])
                combined_number, combined_title = _number_and_title(combined)
                if not _heading_text(combined_title):
                    break
                options.append((end + 1, combined_number, combined_title))
            match = next(((end, num or expected_number, name, item) for end, num, name in options
                          for item, expected_number, expected in bookmarks.get(page, ())
                          if id(item) not in located and _key(name) == _key(expected)
                          and (not num or not expected_number or _key(num) == _key(expected_number))), None)
            if match:
                end, number, name, item = match
                level = max(1, item.get("level", 1))
                page_headings.append(Heading(name, number, level, page, index, end, item.get("id", "")))
                located.add(id(item))
                last = end
                continue
            category = _heading_type(name)
            if has_contents and list_like >= 2 and category != "front":
                continue
            if has_numbered_toc and not line.size and (category == "known" or (number and not category)):
                continue
            if not _heading_text(name) or _key(name) == paper_title:
                continue
            if number or category or styled:
                printed_number = number and at_start and not has_numbered_toc and len(name) <= 95 and not TERMINAL.search(name)
                if line.size and not (styled or category or printed_number):
                    continue
                if not category and not (name[0].isupper() or unicodedata.category(name[0]) == "Lo"):
                    continue
                if not number and not category:
                    if has_numbered_toc or not at_start or len(name) > 95:
                        continue
                    if line.size < line.body_size + .55 and not line.bold:
                        continue
                    if name.endswith(("?", "？")) and line.size < line.body_size + .55:
                        continue
                end = index + 1
                if styled and len(options) > 1 and all(item.bold == line.bold for item in lines[index:options[-1][0]]):
                    end, number, name = options[-1]
                level = number.count(".") + 1 if number else 1
                page_headings.append(Heading(name, number, level, page, index, end))
                last = end
        for bookmark_index, (item, number, name) in enumerate(bookmarks.get(page, ())):
            if id(item) not in located and _heading_text(name):
                # A bookmark may name a chapter differently than the printed heading.
                # Keep its exact PDF page and its place in the table of contents.
                following = {later.get("id") for later, _, _ in bookmarks[page][bookmark_index + 1:]}
                start = next((heading.start for heading in page_headings if heading.manifest_id in following), boundary)
                page_headings.append(Heading(name, number, max(1, item.get("level", 1)), page, start, start,
                                             item.get("id", "")))
        headings.extend(sorted(page_headings, key=lambda heading: (heading.start, heading.end)))
    return headings


def _main_headings(headings):
    main = []
    seen = set()
    intro = next((heading for heading in headings if _heading_type(heading.title) == "intro"), None)
    for heading in headings:
        category = _heading_type(heading.title)
        lettered_appendix = (main and main[0].number[:1].isdigit() and heading.level == 1
                             and re.fullmatch(r"[A-Z]", heading.number))
        if category == "end" or lettered_appendix:
            break
        if category in ("other", "front"):
            if category == "front" and not any(item.number for item in main) and (intro is None or heading.start < intro.start):
                main.clear()
                seen.clear()
            continue
        if (intro and heading.start < intro.start and not (heading.manifest_id or category)
                and (not heading.number or re.fullmatch(r"[A-Z]", heading.number))):
            continue
        key = (heading.page, _key(heading.number), _key(heading.title))
        if key not in seen:
            main.append(heading)
            seen.add(key)
    return main


def _join_lines(lines):
    text = ""
    for line in lines:
        if not text:
            text = line.text
        elif text.endswith("-") and line.text[0].islower():
            prior = re.search(r"([\w-]+)-$", text)
            if prior and not re.match(r"(?:based|level|scale|aware|free|style|shaped|wise|term|time|world|head)\b", line.text):
                if prior[1].casefold() not in {"self", "non", "multi", "pre", "post", "time", "look", "one"}:
                    text = text[:-1]
            text += line.text
        elif re.search(r"[\u3000-\u303f\u3400-\u9fff]$", text) and re.match(r"[\u3000-\u303f\u3400-\u9fff]", line.text):
            text += line.text
        else:
            text += " " + line.text
    return text


def _paragraphs(lines):
    current = []
    consume_list = False
    for line in lines:
        if PAGE_FURNITURE.fullmatch(line.text) or (line.size and line.size < line.body_size * .8):
            continue
        if current:
            prev = current[-1]
            complete = bool(TERMINAL.search(prev.text))
            same_column = line.page == prev.page and line.column == prev.column
            bullet = bool(BULLET.match(line.text))
            if bullet and prev.text.endswith((":", "：")):
                consume_list = True
            if line.size:
                gap = line.top - prev.bottom
                indent = line.left - line.margin >= line.size * .72 and prev.left - prev.margin < prev.size * .72
                split = complete and (not same_column or indent or (line.block != prev.block and gap >= line.size * .48))
            else:
                split = (same_column and line.block != prev.block) or (not same_column and complete)
            if split and not (consume_list and bullet):
                yield current
                current = []
                consume_list = False
        current.append(line)
    if current:
        yield current


def _clip(text, maximum=190):
    if len(text) <= maximum:
        return text
    return text[:maximum].rstrip() + "…"


def _sentences(lines):
    by_page = defaultdict(list)
    for line in lines:
        by_page[line.page].append(line)
    for page, part in by_page.items():
        for sentence in SENTENCE.split(_join_lines(part)):
            if sentence.strip():
                yield page, sentence.strip()


def _evidence(lines, cue=None):
    sentences = list(_sentences(lines))
    if cue:
        for page, sentence in sentences:
            match = cue.search(sentence)
            if match:
                start = max(0, match.start() - 50) if len(sentence) > 190 else 0
                return page, ("…" if start else "") + _clip(sentence[start:])
    if sentences:
        page, sentence = next(((page, sentence) for page, sentence in sentences if len(sentence) >= 26), sentences[0])
        return page, _clip(sentence)
    return None, ""


def _move(paragraph):
    text = _join_lines(paragraph)
    for role, label, prompt, cue in MOVES:
        if cue.search(text):
            return role, label, prompt, cue
    return ("development", "推进本段论证", "概括本段的新信息，在自己的引言中说明它承接哪个判断，并为下一段引出什么问题。", None)


def _anchor(document, page):
    return ("#source?paper=" + quote(document["paper_id"], safe="") + "&page=" + str(page))


def _writing_prompt(heading):
    title = heading.title.casefold()
    if _heading_type(heading.title) == "intro":
        return "从任务和背景推进到具体问题，交代研究动机、应对思路与贡献。"
    if re.search(r"related work|literature review|preliminar|background|相关工作|文献综述|研究背景", title):
        return "按研究问题组织已有工作，交代关键定义和假设，说明哪些做法与自己的研究最相关。"
    if re.search(r"conclusion|future work|结论|展望|总结", title):
        return "回扣研究问题，用关键发现回答它，并说明结论的适用范围或后续研究方向。"
    if re.search(r"experiment|evaluation|comparison|analys[ie]s|results|findings|实验|评估|比较|分析|结果|发现", title):
        return "按研究问题组织发现，说明证据来自哪里、如何比较，以及哪些观察支持你的判断。"
    if re.search(r"method|materials|design|framework|sampling|approach|方法|材料|框架|抽样|设计|方案", title):
        return "交代研究对象、材料来源和具体步骤，解释选择这种方法的依据及其限制。"
    if re.search(r"discussion|limitation|讨论|局限", title):
        return "解释发现产生的原因，说明证据能支持的范围，并讨论可能影响结果的条件。"
    return f"围绕「{heading.title}」安排本节的核心陈述，指出读者需要核对的材料或证据。"


def _block(document, pages, version, family, index, heading, start, end, title, step, source_text):
    bookmark = heading.manifest_id if family == "section" else ""
    reader = (_anchor(document, start).split("&page=", 1)[0] + "&section=" + quote(bookmark, safe="")
              if bookmark else _anchor(document, start))
    source = pages.get(start, {}).get("source_url") or document["pdf_url"] + "#page=" + str(start)
    evidence_page = step["evidence_page"]
    evidence_source = pages.get(evidence_page, {}).get("source_url") or document["pdf_url"] + "#page=" + str(evidence_page)
    step.update(source_heading=heading.title, source_url=source, evidence_reader_url=_anchor(document, evidence_page),
                evidence_source_url=evidence_source)
    identity = "\0".join((heading.title, heading.number, str(start), str(end), title, step["excerpt"], source_text))
    fingerprint = hashlib.sha256(identity.encode()).hexdigest()[:12]
    block_id = f"structure-{version}-{family}-{index}-{fingerprint}"
    return {
        "paper_id": document["paper_id"], "paper_name": document["title"],
        "block_id": block_id, "section_id": "intro" if family == "intro" else bookmark or heading.number or block_id,
        "kind": "section_heading" if family == "section" else "intro_paragraph", "title": title,
        "section_title": heading.title, "page": start, "page_end": end,
        "source_url": source, "reader_url": reader, "excerpt": step["excerpt"], "evidence_page": evidence_page,
        "evidence_reader_url": step["evidence_reader_url"], "evidence_source_url": evidence_source, "outline_step": step,
    }


def _outline_blocks(document, pages, version, lines, headings):
    blocks = []
    stops = sorted({heading.start for heading in headings})
    for index, heading in enumerate(_main_headings(headings), 1):
        next_heading = bisect_right(stops, heading.start)
        stop = stops[next_heading] if next_heading < len(stops) else len(lines)
        content = next(_paragraphs(lines[heading.end:stop]), []) if heading.end > heading.start else []
        evidence_page, excerpt = _evidence(content)
        last_page = max(heading.page, lines[stop - 1].page) if stop > heading.end else heading.page
        label = heading.title
        step = {
            "heading": label, "number": heading.number, "level": heading.level, "page": heading.page,
            "page_end": last_page, "excerpt": excerpt or label, "evidence_page": evidence_page or heading.page,
            "prompt": _writing_prompt(heading),
        }
        blocks.append(_block(document, pages, version, "section", index, heading, heading.page, last_page, label, step,
                             _join_lines(content)))
    return blocks


def _intro_blocks(document, pages, version, lines, headings):
    intro = next((h for h in _main_headings(headings) if _heading_type(h.title) == "intro" and h.end > h.start), None)
    if intro is None:
        return []
    limits = [heading for heading in headings if heading.start > intro.start]
    stop = next((heading.start for heading in limits if heading.level <= intro.level
                 or _heading_type(heading.title) in ("end", "other")), len(lines))
    subheading_lines = {index for heading in limits if heading.start < stop for index in range(heading.start, heading.end)}
    paragraphs = _paragraphs(line for index, line in enumerate(lines[intro.end:stop], intro.end) if index not in subheading_lines)
    blocks = []
    for paragraph in paragraphs:
        text = _join_lines(paragraph)
        if sum(char.isalpha() for char in text) < (4 if CJK.search(text) else 8):
            continue
        role, label, prompt, cue = _move(paragraph)
        start, end = paragraph[0].page, paragraph[-1].page
        evidence_page, excerpt = _evidence(paragraph, cue)
        index = len(blocks) + 1
        step = {"heading": label, "role": role, "prompt": prompt, "number": str(index), "level": 1,
                "page": start, "page_end": end, "excerpt": excerpt, "evidence_page": evidence_page}
        blocks.append(_block(document, pages, version, "intro", index, intro, start, end, label, step, text))
    return blocks


def build_structure(document, kind, *, pdf_path=None):
    """Return source blocks and their writing steps for one paper and its current PDF."""
    if kind not in {"paper_outline", "outline"}:
        raise ValueError(f"Unsupported paper structure: {kind}")
    pages = {page["page"]: page for page in document.get("pages", ())}
    physical = _pdf_lines(pdf_path)
    lines = [line for number, page in sorted(pages.items())
             for line in (physical.get(number) or _plain_lines(page.get("text", ""), number))]
    bookmarks = _bookmark_titles(document)
    readable = any(any(char.isalpha() for char in line.text) for line in lines)
    if not readable and (kind == "outline" or not bookmarks):
        raise CatalogProblem(422, "pdf_text_unavailable", "原文中没有可提取的文字，请为扫描件执行 OCR 后重新上传 PDF。")
    digest = document.get("document_id") or document.get("pdf_sha256")
    if not digest:
        digest = hashlib.sha256("\n".join(line.text for line in lines).encode()).hexdigest()
    version = digest[:16]
    headings = _heading_candidates(lines, document["title"], bookmarks)
    if kind == "paper_outline":
        blocks = _outline_blocks(document, pages, version, lines, headings)
        suffix = "全文写作提纲"
        code = "paper_outline_not_found"
        error = "未识别到论文正文章节。请使用保留章节标题或 PDF 目录的完整原件。"
    else:
        blocks = _intro_blocks(document, pages, version, lines, headings)
        suffix = "引言论证结构"
        code = "intro_outline_not_found"
        error = "未找到可提取的引言段落。请使用包含明确 Introduction、引言或绪论标题且文字可复制的完整 PDF。"
    if not blocks:
        raise CatalogProblem(422, code, error)
    return {"title": f"{document['title']} · {suffix}", "template": {"steps": [block["outline_step"] for block in blocks]},
            "blocks": blocks}
