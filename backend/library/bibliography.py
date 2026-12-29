"""Local bibliography edits live separately from catalog records and draft snapshots."""
import hashlib
import json
import re
from contextlib import closing

from . import discovery, frontier, init_catalog, publication
from .materials import Problem


FIELDS = ("type", "title", "authors", "year", "venue", "doi", "arxiv_id")
LIMITS = {"title": 2000, "venue": 512, "doi": 512, "arxiv_id": 128}
TYPES = ("misc", "article", "inproceedings", "book")
KEY = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,95}")
CONTROL = re.compile(r"[\x00-\x1f\x7f\ud800-\udfff]")


def initialize(db):
    with closing(init_catalog._connect(db)) as conn, conn:
        # Preserve the key and corrections if a paper is removed then re-imported.
        conn.execute("""CREATE TABLE IF NOT EXISTS bibliography (
            source_id TEXT PRIMARY KEY,
            citekey TEXT NOT NULL UNIQUE,
            corrections TEXT NOT NULL DEFAULT '{}',
            revision INTEGER NOT NULL DEFAULT 0
        )""")


def _require(ok, message):
    if not ok:
        raise Problem(422, "invalid_bibliography", message)


def _text(value, limit):
    return isinstance(value, str) and len(value) <= limit and not CONTROL.search(value)


def _check_fields(data):
    _require(isinstance(data, dict) and set(data).issubset(FIELDS), "请只填写支持的题录字段。")
    if "type" in data:
        _require(data["type"] in TYPES, "出版类型有误。")
    for name, limit in LIMITS.items():
        if name in data:
            _require(_text(data[name], limit), f"请检查 {name} 的内容和长度。")
    if "authors" in data:
        names = data["authors"]
        _require(isinstance(names, list) and len(names) <= 1000
                 and all(_text(n, 256) and n.strip() for n in names), "每位作者请单独填写姓名。")
    year = data.get("year")
    _require(year is None or type(year) is int and 1000 <= year <= 9999, "年份应为四位数字或留空。")


def validate_citation(block):
    _require(isinstance(block, dict) and block.get("kind") == "citation"
             and set(block) == {"kind", "paper_id", "citekey", "entry"}, "引用块字段不完整。")
    pid = block["paper_id"]
    _require(_text(pid, 512) and pid.strip(), "缺少被引用的论文编号。")
    _require(isinstance(block["citekey"], str) and KEY.fullmatch(block["citekey"]), "引用键有误。")
    entry = block["entry"]
    _check_fields(entry)
    _require("type" in entry and "title" in entry, "引用须保存题录快照。")


def _catalog_entry(db, pid):
    try:
        paper = init_catalog.get_paper(db, pid)
        source = "catalog"
        work = paper.get("openalex") or {}
    except init_catalog.CatalogProblem as exc:
        if exc.status != 404:
            raise
        record = discovery.find_record(db, pid)
        if record is None:
            raise Problem(404, "paper_not_found", "论文已不在论文库中。") from None
        # Reuse the same verified public metadata as the catalog's "all" view.
        paper = discovery._public_paper(record)
        work = {"matches_catalog": paper["openalex_matches_catalog"], "authors": record.get("authors")}
        source = "recommendation"
    authors = work.get("authors") if work.get("matches_catalog") is True else []
    provider = pid.partition(":")[0]
    stored = paper.get("discovery") or {}
    if provider in publication.REFERENCE_NAMES and stored:
        authors = stored.get("authors") or []
        paper["source_url"] = stored.get("source_url")
    title, venue = paper.get("title"), paper.get("venue") or ""
    if venue == "本地上传":
        venue = ""
        if title == paper.get("short_name"):
            title = ""
    entry = dict(title=title or "", authors=authors or [], year=paper.get("year") or None,
                 venue=venue, doi=paper.get("doi") or "", arxiv_id=paper.get("arxiv_id") or init_catalog.arxiv_id_for(paper) or "")
    sources = {key: source for key in FIELDS if entry.get(key)}
    if authors:
        sources["authors"] = provider if provider in publication.REFERENCE_NAMES else "openalex"
    return entry, sources, work.get("matches_catalog"), paper


def _discovered_authors(conn, pid, arxiv_id):
    """Accept only author lists attached to a verified source for this exact identifier."""
    row = conn.execute("SELECT source_url, authors FROM paper_discovery WHERE paper_id=?", (pid,)).fetchone()
    if not row:
        return None
    if row["source_url"] and row["source_url"] == init_catalog.pubmed_url(pid):
        origin = "pubmed"
    elif init_catalog.ARXIV_ID.fullmatch(arxiv_id):
        origin = {"https://arxiv.org/abs/" + arxiv_id: "arxiv",
                  "https://api.datacite.org/dois/10.48550/arxiv." + arxiv_id: "datacite"}.get(row["source_url"])
    else:
        return None
    if not origin:
        return None
    try:
        names = json.loads(row["authors"])
        _check_fields({"authors": names})
    except (TypeError, ValueError):
        return None
    return (names, origin) if names else None


def _get_or_create(conn, pid):
    row = conn.execute("SELECT * FROM bibliography WHERE source_id=?", (pid,)).fetchone()
    if row:
        return row
    digest = hashlib.sha256(pid.encode()).hexdigest()
    for length in range(12, len(digest) + 1, 4):
        cursor = conn.execute("INSERT OR IGNORE INTO bibliography (source_id,citekey) VALUES (?,?)",
                              (pid, "ref_" + digest[:length]))
        if cursor.rowcount:
            return conn.execute("SELECT * FROM bibliography WHERE source_id=?", (pid,)).fetchone()
    raise Problem(409, "citekey_collision", "引用键冲突，请重新核对论文编号。")


def route(db, method, rest, data):
    if len(rest) != 1 or method not in {"GET", "PATCH"}:
        raise Problem(404, "not_found", "题录接口不存在。")
    pid = rest[0]
    entry, sources, matches, paper = _catalog_entry(db, pid)
    with closing(init_catalog._connect(db)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _get_or_create(conn, pid)
        corrections, revision = json.loads(row["corrections"]), row["revision"]
        if method == "PATCH":
            _require(isinstance(data, dict), "请提交题录字段。")
            changes = dict(data)
            expected = changes.pop("revision", revision)
            _require(type(expected) is int and expected >= 0, "题录版本号无效。")
            if expected != revision:
                raise Problem(409, "bibliography_conflict", "题录已在别处修改，请重新打开后再核对。")
            _check_fields(changes)
            if changes.get("arxiv_id"):
                _require(init_catalog.ARXIV_ID.fullmatch(changes["arxiv_id"]), "请填写有效的 arXiv 编号。")
            if changes.get("doi"):
                _require(re.fullmatch(r"(?:https?://(?:dx\.)?doi\.org/)?10\.\d{4,9}/\S+",
                                      changes["doi"], re.I), "请填写有效的 DOI 或 doi.org 链接。")
            corrections.update(changes)
            revision += 1
            conn.execute("UPDATE bibliography SET corrections=?, revision=? WHERE source_id=?",
                         (json.dumps(corrections, ensure_ascii=False), revision, pid))
        if (not entry["authors"] and "authors" not in corrections and matches is not False
                and (entry["arxiv_id"] or paper.get("pubmed"))
                and corrections.get("arxiv_id", entry["arxiv_id"]) == entry["arxiv_id"]):
            saved = _discovered_authors(conn, pid, entry["arxiv_id"])
            if saved:
                entry["authors"], sources["authors"] = saved
    entry.update(corrections)
    sources.update({key: "user" for key in corrections})
    if "type" not in corrections:
        record = frontier._cached(db, pid) if paper.get("doi") or paper.get("openalex_id") else None
        kind = publication.classify(entry["venue"], paper, record)
        # BibTeX uses @misc with eprint/archivePrefix for preprints.
        entry["type"] = kind if kind in TYPES else "misc"
        if entry["type"] != "misc":
            sources["type"] = sources["venue"]
    missing = [key for key in ("title", "authors", "year", "venue") if not entry[key]]
    if "type" not in sources:
        missing.append("type")
    return 200, dict(paper_id=pid, citekey=row["citekey"], entry=entry, revision=revision,
                     missing=missing, sources=sources, matches_catalog=matches, source_url=paper.get("source_url"))


# Keep this positive list in sync with formula.js. The client also parses the
# expression with local KaTeX before insertion and again before exporting TeX.
MATH_COMMANDS = frozenset("""
alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta iota kappa lambda mu nu xi
pi varpi rho varrho sigma varsigma tau upsilon phi varphi chi psi omega
Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega
frac dfrac tfrac sqrt binom sum prod coprod int iint iiint oint lim limsup liminf
log ln lg exp sin cos tan cot sec csc arcsin arccos arctan sinh cosh tanh
max min arg det gcd inf sup dim ker mod bmod pmod Pr operatorname
infty partial nabla forall exists neg emptyset varnothing ell hbar Re Im top bot
cdot times div pm mp ast star circ bullet oplus otimes odot cap cup bigcap bigcup
le ge leq geq ne neq approx sim simeq equiv cong propto in notin subset subseteq
supset supseteq setminus mid parallel perp ll gg land lor wedge vee to mapsto
rightarrow leftarrow leftrightarrow Rightarrow Leftarrow Leftrightarrow implies iff
left right big Big bigg Bigg langle rangle lceil rceil lfloor rfloor lvert rvert
lVert rVert vert Vert backslash cdots ldots dots vdots ddots
hat widehat bar overline underline tilde widetilde vec dot ddot acute grave breve check
overbrace underbrace overset underset substack limits nolimits
mathrm mathbf mathit mathcal mathsf mathtt mathbb
mathfrak boldsymbol text textrm textbf textit quad qquad space
""".split())


def validate_formula(block):
    def check(ok, message):
        if not ok:
            raise Problem(422, "invalid_formula", message)

    check(isinstance(block, dict) and set(block) == {"kind", "display", "latex"}
          and block.get("kind") == "formula" and type(block.get("display")) is bool, "公式块格式有误。")
    latex = block["latex"]
    check(isinstance(latex, str) and latex.strip() and len(latex) <= 2048, "公式长度须在 1 至 2048 个字符之间。")
    check(not re.search(r"\^\^|\n\s*\n|[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]", latex), "公式含不支持的字符。")
    depth = commands = 0
    for match in re.finditer(r"\\(?:[A-Za-z]+|.)?|[{}$%&#~]", latex):
        token = match.group()
        if token.startswith("\\"):
            command = token[1:]
            check(command in MATH_COMMANDS or len(command) == 1 and command in ",;:! {}|%#&_$",
                  f"第 {match.start()+1} 个字符有不支持的公式命令。")
            commands += 1
            check(commands <= 256, "公式命令最多 256 个。")
        elif token == "{":
            depth += 1
            check(depth <= 32, "公式嵌套最多 32 层。")
        elif token == "}":
            depth -= 1
            check(depth >= 0, f"第 {match.start()+1} 个字符缺少左花括号。")
        else:
            check(False, "请使用不含定界符的数学源码。")
    check(not depth, "公式缺少右花括号。")
    if not re.search(r"\\(?:left|right)\b", latex):
        pairs = 0
        for match in re.finditer(r"[()[\]]", latex):
            pairs += 1 if match.group() in "([" else -1
            check(pairs >= 0, f"第 {match.start()+1} 个字符缺少左括号。")
        check(not pairs, "公式缺少右括号。")
