"""Refresh one existing workbench from a local schedule, without model calls."""
import argparse
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.library import frontier


def request(port, path, payload=None):
    body = None if payload is None else json.dumps(payload)
    with closing(HTTPConnection("127.0.0.1", port, timeout=30)) as client:
        client.request("GET" if body is None else "POST", "/api/library/frontier" + path,
                       body=body, headers={"Content-Type": "application/json"})
        response = client.getresponse()
        if response.status != 200:
            raise RuntimeError(f"前沿服务返回 HTTP {response.status}")
        return json.load(response)


def edition(feed):
    return feed["fetched_at"], [r["id"] for r in feed["items"]]


def refresh(workspace, port):
    db = workspace / "data" / "research.sqlite3"
    if not db.is_file():
        raise FileNotFoundError(f"未找到本地工作台 {db}")
    previous = frontier.get_feed(db)
    try:
        current = request(port, "")
    except ConnectionRefusedError:
        # Match server.workspace_lock without importing the PDF and UI dependencies.
        with closing(sqlite3.connect(str(db) + ".lock", timeout=0)) as lock:
            lock.execute("BEGIN EXCLUSIVE")
            result = frontier.get_feed(db, refresh=True, generate=False)
    else:
        if edition(current) != edition(previous):
            raise RuntimeError("该端口的前沿数据与指定工作台不一致，已取消更新")
        result = request(port, "/refresh", {"generate_briefs": False})
    if result.get("refresh_status") not in ("updated", "partial", "cached"):
        raise RuntimeError(result.get("notice") or "前沿更新未完成")
    if edition(result) != edition(frontier.get_feed(db)):
        raise RuntimeError("更新结果未写入指定工作台")
    return {"status": result["refresh_status"], "fetched_at": result["fetched_at"],
            "total": len(result["items"]), "added": len(result.get("added_ids", [])),
            "notice": result.get("notice", "")}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--port", required=True, type=int)
    args = parser.parse_args()
    print(json.dumps(refresh(args.workspace.resolve(), args.port), ensure_ascii=False))
