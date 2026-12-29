"""Read corrected metadata without changing the catalog. Create new Obsidian files only."""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import quote, urlencode

from . import init_catalog as catalog, publication
from .materials import Problem

FOLDER = Path("YanXi", "paper_cards")
_TYPES = {"article":"article-journal", "inproceedings":"paper-conference", "preprint":"article",
          "book":"book", "misc":"document"}
_STATUS = {"to_read":"待读", "skimmed":"已略读", "deep_read":"已精读", "reread":"值得再读"}


def _paper(db, pid):
    if not isinstance(pid, str) or not pid:
        raise Problem(422, "invalid_paper", "请从已入库的论文中选择。")
    paper = catalog.get_paper(db, pid)
    if paper["is_trashed"]:
        raise Problem(409, "in_trash", "这篇论文已在回收站中，请先恢复。")
    with closing(catalog._connect(db)) as conn:
        row = conn.execute("SELECT corrections FROM bibliography WHERE source_id=?", (pid,)).fetchone()
    fields = publication._object(row[0]) if row else {}
    sources = [paper.get(k) or {} for k in ("pubmed", "discovery", "openalex")]
    for name in ("authors", "abstract"):
        paper[name] = next((src[name] for src in sources if src.get(name)), None)
    paper["type"] = publication.classify(fields.get("venue", paper["venue"]), paper)
    paper.update({k:v for k,v in fields.items() if k in ("title","venue","year","authors","doi","type","arxiv_id")})
    if paper["venue"] == "本地上传":
        paper["venue"] = ""
    if paper.get("doi"):
        paper["doi"] = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", paper["doi"].strip(), flags=re.I)
    return paper


def _url(paper):
    if paper.get("doi"):
        return "https://doi.org/" + quote(paper["doi"], safe="/:")
    if paper.get("arxiv_id"):
        return "https://arxiv.org/abs/" + quote(paper["arxiv_id"])
    forum = paper.get("openreview_forum")
    if forum:
        return "https://openreview.net/forum?id=" + quote(forum, safe="")
    source = paper.get("source_url") or (paper.get("discovery") or {}).get("source_url")
    return source if source and source.startswith("https://") else None


def csl(db, ids):
    if not isinstance(ids, list) or not 1 <= len(ids) <= 500 or not all(isinstance(k, str) for k in ids):
        raise Problem(422, "invalid_selection", "请选择 1 至 500 篇已入库论文。")
    result = []
    for pid in dict.fromkeys(ids):
        p = _paper(db, pid)
        # Retain the exact displayed name. Splitting on spaces loses compound family names.
        entry = {"id":pid, "type":_TYPES.get(p["type"], "document"), "title":p["title"],
                 "container-title":p["venue"], "DOI":p.get("doi"), "URL":_url(p), "abstract":p.get("abstract"),
                 "author":[{"literal":name} for name in p.get("authors") or []]}
        if p["year"]:
            entry["issued"] = {"date-parts":[[p["year"]]]}
        if p.get("arxiv_id"):
            entry.update({"archive":"arXiv", "archive_location":p["arxiv_id"]})
        result.append({k:v for k,v in entry.items() if v})
    return result


def _registry():
    if sys.platform == "darwin":
        config = Path.home() / "Library/Application Support"
    elif sys.platform == "win32":
        config = Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming")
    else:
        config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return config / "obsidian/obsidian.json"


def _vaults():
    try:
        registered = json.loads(_registry().read_text(encoding="utf-8")).get("vaults", {})
        pairs = sorted(registered.items(), key=lambda kv: not (isinstance(kv[1], dict) and kv[1].get("open")))
    except (OSError, ValueError, AttributeError):
        return {}
    known = {}
    for key, value in pairs:
        if not re.fullmatch("[a-zA-Z0-9_-]{1,64}", key) or not isinstance(value, dict):
            continue
        raw = value.get("path")
        if isinstance(raw, str) and "\0" not in raw and Path(raw).is_absolute():
            try:
                path = Path(raw).resolve(strict=True)
                if path.is_dir() and (path / ".obsidian").is_dir():
                    known[key] = path
            except (OSError, RuntimeError):
                continue
    return known


def vaults():
    return dict(items=[dict(id=k, name=v.name) for k,v in _vaults().items()], folder=FOLDER.as_posix())


def _text(value):
    # Treat imported titles and abstracts as text, never as embedded links, HTML or templates.
    return re.sub(r"([\\`*_{}\[\]()<>!|#$~^=%])", r"\\\1", " ".join(str(value or "").split()))


def _markdown(paper, port):
    pid = paper["id"]
    lines = ["# " + _text(paper["title"]), "", "[[论文索引]] · #研析/论文卡片", ""]
    for label, value in (("作者", "、".join(paper["authors"] or [])), ("年份", paper.get("year")),
                         ("发表", paper.get("venue")), ("DOI", paper.get("doi")),
                         ("arXiv", paper.get("arxiv_id")), ("阅读标记", _STATUS.get(paper["status"]))):
        if value:
            lines.append(f"- **{label}**　{_text(value)}")
    lines.append(f"- [返回研析题录](http://127.0.0.1:{port}/#papers?paper=" + quote(pid, safe="") + ")")
    source = _url(paper)
    if source:
        lines.append("- [论文来源](" + quote(source, safe=":/%?=&") + ")")
    if paper.get("abstract"):
        lines.extend(["", "## 摘要", "", _text(paper["abstract"])])
    lines.extend(["", "## 阅读笔记", "", "## 待验证的问题", ""])
    return "\n".join(lines)


def card(db, pid, vault, *, create=False, revision=None, port=8780):
    p = _paper(db, pid)
    title = re.sub(r'[^\w .-]+', " ", p["title"], flags=re.UNICODE)
    stem = " ".join(title.split())[:48].strip(". ") or "论文"
    filename = stem + " - " + sha256(pid.encode()).hexdigest()[:12] + ".md"
    result = dict(filename=filename, markdown=_markdown(p, port), exists=False, open_url=None)
    if vault == "" and not create:
        return result
    root = _vaults().get(vault) if isinstance(vault, str) else None
    if root is None:
        raise Problem(422, "unknown_vault", "请先在 Obsidian 打开目标仓库，然后重新选择。")
    # The saved file must be the exact card the reader reviewed, even if another
    # tab corrected the record or the selected vault changed in the meantime.
    snapshot = json.dumps([str(root), filename, result["markdown"]]).encode()
    result["revision"] = sha256(snapshot).hexdigest()
    folder = root
    try:
        for part in FOLDER.parts:
            folder = folder / part
            if folder.is_symlink() or folder.resolve() != folder:
                raise Problem(409, "unsafe_folder", "论文卡片目录是链接，请使用普通文件夹。")
        if create:
            if revision != result["revision"]:
                raise Problem(409, "card_changed", "题录或仓库已变更，请重新核对预览再创建。")
            folder.mkdir(exist_ok=True, parents=True)
        target = folder / filename
        if target.is_symlink():
            raise Problem(409, "unsafe_file", "同名笔记是链接，已停止写入。")
        if create:
            # Exclusive creation protects existing notes, even across browser tabs.
            with target.open("x", encoding="utf-8", newline="\n") as out:
                out.write(result["markdown"])
        if target.is_file():
            params = urlencode({"vault":vault, "file":(FOLDER / filename).as_posix()}, quote_via=quote)
            result.update(exists=True, open_url="obsidian://open?" + params)
        return result
    except FileExistsError:
        raise Problem(409, "note_exists", "同名笔记已存在，已保留原内容。") from None
    except (OSError, RuntimeError):
        raise Problem(422, "vault_unavailable", "无法访问该仓库，请检查文件夹权限或下载 Markdown。") from None
