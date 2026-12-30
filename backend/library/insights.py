"""Personal reading suggestions derived locally, without uploading a reading history."""
import json
import math
import re
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone

from backend.shared.profile import get_profile
from . import discovery, init_catalog, paper_graph
from .materials import Problem


def initialize(db):
    with closing(init_catalog._connect(db)) as conn, conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS research_ideas (
            article_id TEXT PRIMARY KEY, saved_at TEXT NOT NULL, snapshot TEXT NOT NULL
        )""")


def _personal_catalog(db):
    with closing(init_catalog._connect(db)) as conn:
        conn.execute("BEGIN")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return discovery.catalog_rows(db, conn, tables, include_fulltext=True)


# Compare article and personal reading in a single TF-IDF space. Omit generic
# terms which otherwise link nearly any pair of academic abstracts.
STOP = frozenset("""results achieve achieves compared different existing high novel better
effective analysis framework research models including also demonstrate significantly
through data learning training tasks method methods performance improve show challenge challenges
real world work approach proposed proposes based both deep information well uses their system
systems without study introduce large scale recent provide important use outperforms
same words only finally links leading level still independent when where having three several
after fine four typically few then under single because observations many out way known open
two five six approximately year learn performance generic common gap gains improve improvements
using present make major low remains further need does other provides fully high limited
one zero multi available first order new make through single beyond general show either
directly simple result change strong underlying capture recent existing end across these""".split())

def _concepts(row, vocabulary):
    text = row["title"] + " " + (row.get("abstract") or "")
    return {name: match[0] for name, pattern in vocabulary if (match := pattern.search(text))}


def _vocabulary():
    profile = get_profile()
    pairs = {term: term for term in profile["keywords"]}
    pairs.update(profile.get("glossary", {}))
    return [(term, re.compile(re.escape(term) + "|" + re.escape(translated), re.I))
            for term, translated in pairs.items()]


def _counts(row):
    text = [row["title"], row["title"], row.get("abstract") or ""]
    return Counter(w for w in paper_graph._tokens(" ".join(text)) if w not in STOP)


def _rank(items, papers, personal):
    counts = [_counts(row) for row in papers + items]
    freq = Counter(w for terms in counts[:len(papers)] for w in terms)
    def vector(counter):
        weights = {w:(1 + math.log(n)) * math.log(1 + (len(papers)+1)/(freq[w]+1)) for w,n in counter.items()}
        norm = math.sqrt(sum(x*x for x in weights.values()))
        return {w:v/norm for w,v in weights.items()}
    vectors = [vector(t) for t in counts]
    vocabulary = _vocabulary()
    concepts = [_concepts(p, vocabulary) for p in papers+items]
    for i,item in enumerate(items, len(papers)):
        v = vectors[i]
        results = []
        for j,(p,other) in enumerate(zip(papers,vectors)):
            if p["id"] == personal.get(item["id"],item["id"]):
                continue
            shared = {w:v[w]*other[w] for w in v.keys() & other.keys()}
            common = [k for k in concepts[i] if k in concepts[j]]
            score = sum(shared.values()) + .11*len(common)
            if not common and (score < .08 or len(shared)<2):
                continue
            top = sorted(shared, key=lambda w:(-shared[w],w))[:3]
            proof = " · ".join(f"{concepts[i][k]} ↔ {concepts[j][k]}" for k in common[:2])
            results.append(dict(id=p["id"], name=p["short_name"] or p["title"], title=p["title"],
                                topic=p["topic"], status=p["status"], terms=common[:3] or top,
                                proof=proof, score=round(score,4)))
        results.sort(key=lambda x: (-x["score"]*(1.22 if x["status"] == "deep_read" else 1), x["id"]))
        yield results[:3]


def _question(article, matches):
    if not matches:
        return "在现有已读论文中还没有足够的词汇重合。可以先从下方的跨领域问题入手。"
    peer = matches[0]
    focus = peer["name"]
    term = peer["terms"][0]
    return f"两篇论文都涉及“{term}”。它在新论文和 {focus} 中是否表达同一种概念？借鉴新论文的思路时，{focus} 的哪个假设需要重新验证？"


def _ideas(db):
    with closing(init_catalog._connect(db)) as conn:
        return [dict(json.loads(row[0]), saved=True, saved_at=row[1]) for row in conn.execute(
            "SELECT snapshot,saved_at FROM research_ideas ORDER BY saved_at DESC")]


def annotate(db, items):
    personal = discovery.personal_ids(db, items)
    catalog = _personal_catalog(db)
    papers = [p for p in catalog.values() if p["status"] in init_catalog.READ_STATUSES]
    saved = {p["id"] for p in _ideas(db)}
    return [dict(item, personal_id=personal.get(item["id"]), matches=matches, saved=item["id"] in saved,
                 has_fulltext=catalog.get(personal.get(item["id"]), {}).get("has_fulltext", False),
                 question=_question(item, matches), read_count=len(papers))
            for item,matches in zip(items,_rank(items, papers, personal))]


def resolve(db, article_id, origin):
    if not isinstance(article_id, str) or not article_id or len(article_id)>300:
        raise Problem(422, "invalid_id", "请选择一篇论文。")
    if origin=="frontier":
        from . import frontier
        row = frontier.find_record(db, article_id)
        if row is None:
            row = next((r for r in _ideas(db) if r["id"] == article_id), None)
    elif origin=="catalog":
        row = discovery.find_record(db, article_id)
    else:
        raise Problem(422, "invalid_origin", "未知的论文来源。")
    if row is None:
        raise Problem(404, "unknown_paper", "找不到该论文，请刷新后再试。")
    return row


def route(db, method, rest, data, *, models=None):
    if (method=="GET" and not rest) or (method=="POST" and rest==["refresh"]):
        from . import frontier
        keywords = data.get("keywords")
        if keywords is not None:
            try:
                keywords = frontier.search_terms(keywords)
            except ValueError as error:
                raise Problem(422, "invalid_keywords", str(error)) from error
        feed = frontier.get_feed(db, refresh=method=="POST", models=models, manual=data.get("manual") is True,
                                 keywords=keywords, generate=data.get("generate_briefs") is True)
        return 200, dict(feed, items=annotate(db,feed["items"]), codex_briefs=models is not None)
    if rest==["ideas"]:
        if method=="GET":
            items = _ideas(db)
            personal = discovery.personal_ids(db,items)
            catalog = _personal_catalog(db)
            for item in items:
                item["personal_id"] = personal.get(item["id"])
                item["has_fulltext"] = catalog.get(item["personal_id"], {}).get("has_fulltext", False)
                item["matches"] = [m for m in item["matches"] if m["id"] in catalog]
            return 200, {"items":items}
        if method=="POST":
            article = resolve(db,data.get("id"),"frontier")
            item = annotate(db,[article])[0]
            with closing(init_catalog._connect(db)) as conn, conn:
                conn.execute("INSERT OR IGNORE INTO research_ideas VALUES (?,?,?)", (
                    item["id"],datetime.now(timezone.utc).isoformat(),json.dumps(item,ensure_ascii=False)))
            return 200, {"saved":True}
    if method=="DELETE" and len(rest)==2 and rest[0]=="ideas":
        with closing(init_catalog._connect(db)) as conn, conn:
            conn.execute("DELETE FROM research_ideas WHERE article_id=?", (rest[1],))
        return 200, {"saved":False}
    raise Problem(404, "not_found", "接口不存在。")
