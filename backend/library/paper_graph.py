"""Read-only paper graph derived from the current catalog, documents and components.

An OpenAlex reference or exact canonical name match has score 1. Similarity is
the cosine of local TF-IDF vectors, not a probability or a citation. Take each
paper's top three qualifying neighbours and show a mutual match only once.
"""

import json
import math
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from itertools import combinations
from pathlib import Path

from . import discovery
from .openalex_cache import API, WORK_URL


def _read(db, include_public=False):
    uri = Path(db).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        papers = discovery.catalog_rows(db, conn, tables, include_public=include_public)
        components = conn.execute("""
            SELECT id,paper_id,name,canonical FROM components ORDER BY canonical,paper_id,id
        """).fetchall() if "components" in tables else []
    return papers, components


def _node(paper):
    group = ("public" if paper["is_public"] else "classic" if paper["is_classic"]
             else "unread" if paper["status"] == "to_read" else "read")
    keys = ("id", "short_name", "title", "year", "venue", "status", "is_classic", "is_public",
            "topic", "topic_reason", "cited_by_count", "reason", "source_url")
    return dict(group=group, **{key: paper[key] for key in keys})


def _evidence(pid, source, quote, url=None):
    result = dict(paper_id=pid, source=source, quote=quote)
    if url:
        result["url"] = url
    return result


def _citations(papers):
    # Ambiguous work IDs, stale catalog entries and self references are not evidence.
    ids = defaultdict(list)
    for pid, p in papers.items():
        if WORK_URL.fullmatch(p["work_url"] or ""):
            ids[p["work_url"]].append(pid)
    unique = {url: matches[0] for url, matches in ids.items() if len(matches) == 1}
    for url, pid in unique.items():
        try:
            refs = papers[pid]["referenced_works"]
            if isinstance(refs, str):
                refs = json.loads(refs)
        except (TypeError, ValueError):
            continue
        if not isinstance(refs, list):
            continue
        source_url = API + url.rsplit("/", 1)[-1]
        for ref in sorted({v for v in refs if isinstance(v, str) and v in unique and v != url}):
            target = unique[ref]
            yield dict(source=pid, target=target, type="cites", score=1,
                       reason="施引论文的 OpenAlex 参考文献列表包含被引论文的作品编号。",
                       evidence=[
                           _evidence(pid, "OpenAlex · referenced_works", ref, source_url),
                           _evidence(target, "OpenAlex · 被引论文", papers[target]["work_title"], ref),
                       ])


def _shared_components(papers, components):
    by_name = defaultdict(dict)
    for row in components:
        if row["paper_id"] in papers and row["canonical"].strip():
            by_name[row["canonical"].strip()].setdefault(row["paper_id"], row)
    by_pair = defaultdict(list)
    for name, entries in by_name.items():
        for pair in combinations(sorted(entries), 2):
            by_pair[pair].append(name)
    for (a, b), names in by_pair.items():
        evidence = []
        for name in names:
            for pid in (a, b):
                row = by_name[name][pid]
                evidence.append(_evidence(pid, "组件库 · " + row["id"], row["name"] + "（规范名 " + name + "）"))
        yield dict(source=a, target=b, type="shares_component", score=1,
                   reason="组件规范名一致 · " + "、".join(names), evidence=evidence)


STOP = frozenset("""
the and for from with that can these this those into over through which our are has have been
using used use also many their them most its but not how thus all than both such more new other
show propose proposed paper results existing work method methods approach approaches performance
model models experiments datasets dataset based task tasks
state art first each across well while however various github https com available code
within among could would should via they being previous one yet there
long short term traditional best against effective recent key popular demonstrate behind
provide achieve significant outperform indicate furthermore improvements application applications
problem applicable real world challenges shed light high analysis effectively property properties
modeling modelling fits issue issues multi non pre intra inter
本文 研究 提出 一种 方法 模型 我们 实验 结果 表明 基于
""".split())
TOKENS = re.compile(r"(?:(?:pre|non|zero|self|cross|multi|intra|inter)-)?[a-z][a-z0-9]+|[\u3400-\u9fff]+")


def _tokens(text):
    for word in TOKENS.findall(text.casefold()):
        if word.isascii():
            if len(word) >= 3 and word not in STOP:
                yield word
                # Match "periodicity" with "multi-periodicity" without losing the compound.
                if "-" in word:
                    suffix = word.split("-", 1)[1]
                    if len(suffix) >= 3 and suffix not in STOP:
                        yield suffix
        else:
            for i in range(len(word) - 1):
                if word[i:i + 2] not in STOP:
                    yield word[i:i + 2]


def _excerpt(paper, term):
    text, label, url = paper["abstract"], paper["abstract_source"], paper["abstract_url"]
    pattern = re.compile(r"\b" + term + r"\b" if term.isascii() else term, re.I)
    if not pattern.search(text):
        text, label, url = paper["title"], "论文标题", paper["source_url"]
    match = pattern.search(text)
    start = max(0, match.start() - 42) if match else 0
    end = start + 115
    quote = ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")
    return _evidence(paper["id"], label, quote, url)


def _similarities(papers):
    vectors, postings = {}, defaultdict(list)
    for pid, paper in papers.items():
        counts = Counter(_tokens(paper["abstract"]))
        counts.update(_tokens(paper["title"]))
        vectors[pid] = counts
        for w in counts:
            postings[w].append(pid)
    for pid, counts in vectors.items():
        weights = {w: (1 + math.log(c)) * (1 + math.log((len(papers) + 1) / (len(postings[w]) + 1)))
                   for w, c in counts.items()}
        norm = math.sqrt(sum(x * x for x in weights.values()))
        vectors[pid] = {w: x / norm for w, x in weights.items()}
    # Only visit papers that share a term; keep a single row of scores in memory.
    seen = set()
    for pid, vector in vectors.items():
        scores = defaultdict(float)
        for w, weight in vector.items():
            for other in postings[w]:
                if pid != other:
                    scores[other] += weight * vectors[other][w]
        for other in sorted(scores, key=lambda k: (-scores[k], k))[:3]:
            pair = tuple(sorted((pid, other)))
            if pair in seen or scores[other] < 0.05:
                continue
            seen.add(pair)
            shared = vector.keys() & vectors[other].keys()
            terms = sorted(shared, key=lambda w: (-vector[w] * vectors[other][w], w))[:3]
            yield dict(source=pair[0], target=pair[1], type="similar", score=round(scores[other], 4),
                       reason="标题与可用摘要的 TF-IDF 余弦相似度，重合词有 " + "、".join(terms),
                       evidence=[_excerpt(papers[i], terms[0]) for i in pair])


def build_graph(db, include_public=False):
    papers, components = _read(db, include_public=include_public)
    return {"nodes": [_node(paper) for paper in papers.values()],
            "edges": [*_citations(papers), *_shared_components(papers, components), *_similarities(papers)]}
