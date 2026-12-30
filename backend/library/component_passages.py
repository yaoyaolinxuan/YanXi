"""Find reusable research methods in page text extracted from a local PDF."""

import hashlib
import re
import unicodedata

from backend.shared.component_tags import ACTIVATION, REGULARIZATION


SKIP_SECTION = re.compile(
    r"abstract|summary|related works?|"
    r"(?:author )?acknowledg(?:e)?ments?|(?:ethics|reproducibility|impact|funding) statements?|"
    r"摘要|目录|参考文献|致谢|相关工作|作者贡献", re.I,
)
CONTENTS = re.compile(r"(?:table of )?contents|目录", re.I)
REFERENCES = re.compile(r"references|bibliography|works cited|参考文献", re.I)
APPENDIX = re.compile(r"appendi(?:x|ces)(?:\s+[A-Z])?|supplementary materials?|附录", re.I)
METHOD_SECTION = re.compile(
    r"method|approach|design|sampling|framework|data collection|materials|analysis|"
    r"方法|研究设计|采样|抽样|框架|资料|数据收集|研究对象|研究材料|分析策略", re.I,
)
HEADING_PREFIX = re.compile(r"^(?:\d+(?:\.\d+)*\.?\s+|[A-Z](?:\.\d+)*\.\s+|[一二三四五六七八九十]+[、.]\s*)")
COMMON_HEADING = re.compile(
    r"introduction|background|preliminaries|(?:materials and )?methods?|methodology|"
    r"experiments?|results|discussion|conclusions?|research design|sampling|data collection|analysis|"
    r"引言|背景|研究方法|研究设计|资料与方法|方法|数据收集|分析策略|实验|结果|讨论|结论",
    re.I,
)
FURNITURE = re.compile(r"(?:published as a conference paper|arxiv:|\*?equal contribution|corresponding author)", re.I)
CAPTION = re.compile(r"^\s*(?:figure|fig\.?|table|图|表)\s*[A-Z]?\d+(?:\.\d+)?\s*[.:：]", re.I)
SENTENCE_BREAK = re.compile(r"(?<=[。！？])\s*|(?<=[.!?])\s+(?=[A-Z“‘\"(•❶❷❸])")
LINE_WRAP = re.compile(r"(?<=[^\W\d_])[-‐]\s*\n\s*(?=[a-z])")
CJK = re.compile(r"[\u3400-\u9fff]")
CHINESE_ACTOR = r"(?:本文|本研究|我们)(?:首先|然后|最后|分别|进一步|接着|先)?"
OWN_ACTION = re.compile(
    r"\bwe\s+(?:(?:first|then|finally|subsequently|also|initially|separately|iteratively)\s+)*(?:"
    r"appl(?:y|ied)|assign(?:ed)?|build|built|calculat(?:e|ed)|collect(?:ed)?|combin(?:e|ed)|"
    r"construct(?:ed)?|creat(?:e|ed)|design(?:ed)?|employ(?:ed)?|estimat(?:e|ed)|extract(?:ed)?|"
    r"group(?:ed)?|integrat(?:e|ed)|measur(?:e|ed)|interview(?:ed)?|observ(?:e|ed)|"
    r"review(?:ed)?|recruit(?:ed)?|conduct(?:ed)?|analy[sz](?:e|ed)|compar(?:e|ed)|"
    r"examin(?:e|ed)|sampl(?:e|ed)|cod(?:e|ed)|select(?:ed)?|survey(?:ed)?|us(?:e|ed)|fit)\b|"
    + CHINESE_ACTOR + r"(?:使用|采用|构建|设计|计算|提取|估计|分组|筛选|编码|选择|访谈|调查|测量|"
    r"对比|比较|考察|检验|观察|搜集|收集|采集|分析|归纳|梳理|抽取|选取|开展|通过|依据)",
    re.I,
)
OPERATION = re.compile(
    r"\b(?:appl(?:y|ies|ied)|assign(?:s|ed)?|collect(?:s|ed)?|interview(?:s|ed)?|select(?:s|ed)?|"
    r"measur(?:e|es|ed)|compar(?:e|es|ed)|analy[sz](?:e|es|ed)|us(?:e|ed)|conduct(?:s|ed)?)\b|"
    r"采用|选取|开展|比较|测量|提取|计算|编码|分析|抽取|收集|调查|考察|检验|采集|访谈", re.I,
)
DESCRIPTIVE = re.compile(r"\b(?:for comparison|for visualization|denoted as|number of parameters)\b|"
                         r"\b(?:some|other|previous|recent|existing) (?:methods|approaches|studies|work)\b", re.I)
TECHNIQUES = {
    "激活函数": ACTIVATION,
    "正则化": REGULARIZATION,
    "研究设计": r"case stud(?:y|ies)|controlled trial|research design|mixed[- ]methods?|案例研究|对照试验|混合研究|研究设计",
    "资料采集": r"(?:semi[- ]structured )?interviews?|survey|questionnaires?|sampling|fieldwork|档案搜集|问卷|(?:半结构化)?访谈|抽样|采样|田野调查",
    "分析方法": r"(?:thematic|comparative|content|statistical|regression) analysis|close reading|coding|主题分析|内容分析|回归分析|统计分析|文本细读|编码",
    "理论框架": r"(?:theoretical|conceptual) framework|grounded theory|理论框架|概念框架|扎根理论",
    "评价与验证": r"validation|sensitivity analysis|reliability|robustness checks?|敏感性分析|交叉验证|信度检验|稳健性检验",
}
TAGS = tuple(TECHNIQUES)
TECHNIQUES = tuple((tag, re.compile(pattern, re.I)) for tag, pattern in TECHNIQUES.items())


def fold(text):
    return " ".join(unicodedata.normalize("NFKC", text).replace("\u00ad", "").split())


def _fold_with_offsets(text):
    """Map collapsed whitespace and ligatures to their original character spans."""
    chars, offsets = [], []
    start = 0
    while start < len(text):
        end = start + 1
        while end < len(text) and unicodedata.category(text[end]).startswith("M"):
            end += 1
        for char in unicodedata.normalize("NFKC", text[start:end]).replace("\u00ad", ""):
            if char.isspace():
                if chars and chars[-1] != " ":
                    chars.append(" ")
                    offsets.append((start, end))
            else:
                chars.append(char)
                offsets.append((start, end))
        start = end
    if chars and chars[-1] == " ":
        chars.pop()
        offsets.pop()
    return "".join(chars), offsets


def match_excerpt(page_text, normalized_excerpt):
    if not normalized_excerpt:
        return None
    if normalized_excerpt in page_text:
        return normalized_excerpt
    normalized, offsets = _fold_with_offsets(page_text)
    start = normalized.find(normalized_excerpt)
    while start >= 0:
        stop = start + len(normalized_excerpt) - 1
        original = page_text[offsets[start][0]:offsets[stop][1]]
        if fold(original) == normalized_excerpt:
            return original
        start = normalized.find(normalized_excerpt, start + 1)
    return None


def _heading(line, index):
    heading = HEADING_PREFIX.sub("", line).strip(" .:：")
    if len(heading) > 145 or len(heading.split()) > 18 or re.search(r"\.{3,}|[!?。！；;,，]$", line):
        return None
    opening = re.match(r"^([^:：]+)[:：]", heading)
    short_heading = opening[1] if opening else heading
    if CONTENTS.fullmatch(short_heading):
        return heading, "contents"
    if REFERENCES.fullmatch(short_heading):
        return heading, "references"
    if SKIP_SECTION.fullmatch(short_heading):
        return heading, "skip"
    if APPENDIX.fullmatch(short_heading):
        return heading, "body"
    if (heading.casefold() in index or (COMMON_HEADING.fullmatch(heading)
                                        and (line != heading or not line[0].isascii() or line[0].isupper()))):
        return heading, "method" if METHOD_SECTION.search(heading) else "body"
    if (line != heading and HEADING_PREFIX.match(line) and METHOD_SECTION.search(heading)
            and not line.endswith(".")):
        return heading, "method"
    return None


def _regions(document, target_page):
    headings = {}
    for section in document["sections"]:
        headings.setdefault(section["page"], set()).add(fold(section["title"]).strip(" .:：").casefold())
    kind, title = "body", ""
    for page in document["pages"]:
        number = page["page"]
        if target_page is not None and number > target_page:
            break
        first = offset = 0
        text = page["text"]
        index = headings.get(number, set())
        relevant_page = target_page is None or target_page == number
        for line in text.splitlines(keepends=True):
            mark = fold(line)
            heading = _heading(mark, index) if mark else None
            if (heading and kind in ("references", "contents") and heading[1] not in ("references", "contents")
                    and heading[0].casefold() not in index and not APPENDIX.fullmatch(heading[0])):
                heading = None
            separator = not mark or FURNITURE.match(mark) or mark.isdecimal()
            if heading or separator:
                if offset > first and kind in ("body", "method") and relevant_page:
                    yield page, title, kind, text[first:offset]
                first = offset + len(line)
                if heading:
                    title, kind = heading
                    if kind == "contents":
                        break
            offset += len(line)
        if offset > first and kind in ("body", "method") and relevant_page:
            yield page, title, kind, text[first:offset]


def _sentences(raw):
    start = 0
    for boundary in SENTENCE_BREAK.finditer(raw):
        yield raw[start:boundary.start()].strip()
        start = boundary.end()
    yield raw[start:].strip()


def _generic(excerpt, method, rules):
    sentence = fold(LINE_WRAP.sub("", excerpt)).lstrip("•❶❷❸❹ ")
    chinese_sentence = len(CJK.findall(sentence)) >= 14
    min_length = 16 if chinese_sentence else 50
    if (not min_length <= len(sentence) <= 720 or CAPTION.match(sentence) or "https://" in sentence
            or DESCRIPTIVE.search(sentence)):
        return None
    action = OWN_ACTION.search(sentence)
    techniques = [(tag, match[0], match.start()) for tag, pattern in rules
                  if (match := pattern.search(sentence))]
    if not action and (not method or not techniques or not OPERATION.search(sentence)):
        return None
    if action and not techniques and not method:
        return None
    if not chinese_sentence and len(re.findall(r"\b[^\W\d_]{2,}\b", sentence)) < 7:
        return None
    if techniques:
        name = min(techniques, key=lambda item: item[2])[1]
    else:
        name = re.split(r"\s+(?:to|by|using|with|for|from|on|into|in|and)\s+|[，,;；。.]",
                        sentence[action.start():], maxsplit=1)[0]
        name = re.sub(r"^we\s+(?:(?:first|then|finally|also|subsequently|initially)\s+)*", "", name, flags=re.I)
        if chinese_sentence:
            name = re.sub("^" + CHINESE_ACTOR, "", name)
        if len(name) > 90:
            name = name[:90].rsplit(" ", 1)[0] or name[:90]
    if len(name.strip()) < (2 if chinese_sentence else 3):
        return None
    score = 10 * bool(method) + 8 * bool(action) + 3 * bool(techniques)
    return score, name, sentence, [tag for tag, _, _ in techniques]


def _candidate(page, title, name, procedure, tags, excerpt):
    digest = hashlib.sha256(f"{page['page']}:{fold(excerpt)}".encode()).hexdigest()[:20]
    return {"id": digest, "page": page["page"], "name": name, "procedure": procedure,
            "tags": tags, "excerpt": excerpt, "source_url": page["source_url"], "section_title": title}


def suggest(document, target_page, custom_tags=()):
    # Custom tags are literal terms. They never override the evidence and action checks.
    rules = tuple((tag, re.compile(re.escape(fold(tag)), re.I)) for tag in custom_tags if tag not in TAGS)
    rules += TECHNIQUES
    ranked = []
    for page, title, kind, raw in _regions(document, target_page):
        for excerpt in _sentences(raw):
            result = _generic(excerpt, kind == "method", rules)
            if result:
                score, name, procedure, tags = result
                ranked.append((score, _candidate(page, title, name, procedure, tags, excerpt)))

    result, names, excerpts = [], set(), {}
    limit = 8 if target_page is not None else 12
    for _, candidate in sorted(ranked, key=lambda item: (-item[0], item[1]["page"])):
        name = candidate["name"].casefold()
        excerpt = fold(candidate["excerpt"])
        previous = excerpts.setdefault(candidate["page"], [])
        if name in names or any(excerpt in prior or prior in excerpt
                                or (len(excerpt) >= 80 and (excerpt[:80] in prior or excerpt[-80:] in prior))
                                for prior in previous):
            continue
        result.append(candidate)
        if len(result) == limit:
            break
        names.add(name)
        previous.append(excerpt)
    return result
