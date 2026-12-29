"""Versioned local experiment imports for writing."""

import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import PurePosixPath
from uuid import uuid4

from scripts.collect_experiments import (
    InvalidResult, TYPES, collect, label,
)

from .materials import Problem
from . import experiment_comparison, experiment_writing


def _connect(db):
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def initialize(db):
    with closing(_connect(db)) as con, con:
        con.execute("""CREATE TABLE IF NOT EXISTS writing_experiment_versions (
            experiment_id TEXT NOT NULL,
            version INTEGER NOT NULL CHECK(version > 0),
            snapshot TEXT NOT NULL,
            PRIMARY KEY (experiment_id, version)
        ) WITHOUT ROWID""")


def _version(value):
    if not re.fullmatch("[1-9][0-9]{0,15}", str(value)) or int(value) > 2**53 - 1:
        raise Problem(422, "invalid_experiment_version", "请输入有效版本号。")
    return int(value)


def _missing():
    raise Problem(404, "experiment_not_found", "找不到该实验或指定的结果版本。")


def _preview(data):
    try:
        result = collect(data.get("files"), data.get("model", ""), data.get("dataset", ""))
        name = label(data.get("name", ""), "实验名称", 180, optional=True)
        kind = data.get("type", "main")
        if kind not in TYPES:
            raise InvalidResult("实验类型无效。")
        if not name:
            name = PurePosixPath(result["files"][0]).stem[:180]
        result.update(id=None, name=name, type=kind, source="import", version=1,
                      status="completed", created_at=None, updated_at=None, warnings=[])
        # Ensure all nested strings are encodable before returning them to the HTTP server.
        json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
        return result
    except InvalidResult as exc:
        raise Problem(422, "invalid_experiment", str(exc)) from exc
    except (ValueError, RecursionError) as exc:
        raise Problem(422, "invalid_experiment", "结果文件含有无效的字符或数值。") from exc


def _store(db, data, experiment_id=None):
    expected = _version(data.get("version")) if experiment_id else None
    card = _preview(data)
    with closing(_connect(db)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        if experiment_id:
            old = _local(con, experiment_id)
            if expected != old["version"]:
                raise Problem(409, "experiment_changed", "实验已有新版本，请刷新核对后重试。")
            card.update(id=experiment_id, created_at=old["created_at"], version=expected+1)
            for key in ("name", "type"):
                if key not in data:
                    card[key] = old[key]
        else:
            card.update(id="exp-" + uuid4().hex, created_at=now)
        card["updated_at"] = now
        con.execute("INSERT INTO writing_experiment_versions VALUES (?,?,?)",
                    (card["id"], card["version"], json.dumps(card, ensure_ascii=False, allow_nan=False)))
    return card


def _local(con, experiment_id, version=None):
    row = con.execute("""SELECT snapshot FROM writing_experiment_versions
                         WHERE experiment_id=? AND (? IS NULL OR version=?)
                         ORDER BY version DESC LIMIT 1""", (experiment_id, version, version)).fetchone()
    if row is None:
        _missing()
    return json.loads(row["snapshot"])


def get(db, experiment_id, version=None):
    if version is not None:
        version = _version(version)
    with closing(_connect(db)) as con:
        return _local(con, experiment_id, version)


def list_experiments(db):
    with closing(_connect(db)) as con:
        records = [json.loads(row["snapshot"]) for row in con.execute("""
            SELECT snapshot FROM writing_experiment_versions
            JOIN (SELECT experiment_id, MAX(version) AS version FROM writing_experiment_versions
                  GROUP BY experiment_id) USING(experiment_id,version)""")]
    return sorted(records, key=lambda r: r["updated_at"] or "", reverse=True)


def _compare(db, data):
    """Resolve exact imported versions within a single read-only transaction."""
    wanted = data.get("records") if isinstance(data, dict) else None
    if not isinstance(wanted, list) or not 1 <= len(wanted) <= 64:
        raise Problem(422, "invalid_selection", "请选取 1 至 64 条数据记录或历史版本。")
    keys = {}
    for spec in wanted:
        if not isinstance(spec, dict) or not isinstance(spec.get("id"), str):
            raise Problem(422, "invalid_selection", "请指定数据记录和版本。")
        keys[spec["id"], _version(spec.get("version"))] = None
    with closing(_connect(db)) as con:
        con.execute("PRAGMA query_only=ON")
        con.execute("BEGIN")
        cards = [_local(con, key, version) for key, version in keys]
    return experiment_comparison.analyze(cards, data.get("metric", ""), data.get("axis", ""))


def route(db, method, rest, params, data, *, models=None):
    if rest == ["compare"] and method == "POST":
        return 200, _compare(db, data)
    if rest == ["writing"] and method == "GET":
        return 200, experiment_writing.status(models=models)
    if rest == ["writing"] and method == "POST":
        return 200, experiment_writing.rewrite(data, models=models)
    if method == "GET":
        if not rest:
            return 200, list_experiments(db)
        if len(rest) == 1:
            return 200, get(db, rest[0], params.get("version"))
    if method == "POST":
        if rest == ["preview"]:
            return 200, _preview(data)
        if not rest:
            return 201, _store(db, data)
        if len(rest) == 2 and rest[0] and rest[1] == "versions":
            return 201, _store(db, data, rest[0])
    raise Problem(404, "not_found", "实验接口不存在。")
