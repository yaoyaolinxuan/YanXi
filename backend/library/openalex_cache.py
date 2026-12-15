"""Refresh the source snapshot with python -m backend.library.openalex_cache."""

import argparse
import csv
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen


LIBRARY_DIR = Path(__file__).absolute().parent
SEED_CSV = LIBRARY_DIR.parents[1] / "config" / "papers.csv"
CACHE = LIBRARY_DIR.parents[1] / "data" / "openalex-seed-cache.json"
API = "https://api.openalex.org/works/"
WORK_ID = re.compile(r"W[0-9]+")
WORK_URL = re.compile(r"https://openalex\.org/W[0-9]+")
FIELDS = (
    "id", "title", "doi", "publication_year", "publication_date", "authorships",
    "abstract_inverted_index", "cited_by_count", "referenced_works", "referenced_works_count",
)


def read_catalog_rows(path):
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames or "title" not in reader.fieldnames:
            raise ValueError(f"{path.name} 需要包含 title 表头。")
        rows = []
        for row in reader:
            if None in row:
                raise ValueError(f"{path.name} 第 {reader.line_num} 行列数过多，请给含逗号的字段加双引号。")
            row = {key: (value or "").strip() for key, value in row.items()}
            if any(row.values()):
                row["_line"] = reader.line_num
                rows.append(row)
        return rows


def validate_record(work_id, record):
    work = record.get("work", {})
    references = work.get("referenced_works")
    if (
        not WORK_ID.fullmatch(work_id)
        or record.get("source_url") != API + work_id
        or work.get("id") != "https://openalex.org/" + work_id
        or not work.get("title")
        or not isinstance(work.get("cited_by_count"), int)
        or not isinstance(references, list)
        or len(references) != work.get("referenced_works_count")
        or not all(isinstance(ref, str) and WORK_URL.fullmatch(ref) for ref in references)
    ):
        raise ValueError(f"{work_id}: OpenAlex 返回的标识、元数据或引用列表不完整。")
    fetched_at = datetime.fromisoformat(record["fetched_at"])
    if fetched_at.utcoffset() is None:
        raise ValueError(f"{work_id}: 缓存时间需要时区。")
    return record


def load_cache(path=CACHE):
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as stream:
        records = json.load(stream)["works"]
    return {work_id: validate_record(work_id, record) for work_id, record in records.items()}


def save_cache(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False
        ) as stream:
            temporary_path = Path(stream.name)
            stream.write('{"works": {\n')
            stream.write(",\n".join(
                f"    {json.dumps(work_id)}: {json.dumps(record, ensure_ascii=False, separators=(',', ':'))}"
                for work_id, record in records.items()
            ))
            stream.write("\n}}\n")
        temporary_path.replace(path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def fetch_work(work_id, api_key=None):
    source_url = API + work_id
    params = {"select": ",".join(FIELDS)}
    if api_key:
        params["api_key"] = api_key
    url = source_url + "?" + urlencode(params)
    for attempt in range(3):
        try:
            with urlopen(url, timeout=15) as response:
                work = json.load(response)
            return validate_record(work_id, {
                "source_url": source_url,
                "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "work": work,
            })
        except HTTPError as exc:
            if attempt == 2 or exc.code not in (408, 429, 500, 502, 503, 504):
                raise RuntimeError(f"OpenAlex HTTP {exc.code}") from exc
            retry_after = exc.headers.get("Retry-After", "")
            time.sleep(min(30, int(retry_after)) if retry_after.isdecimal() else 2 ** attempt)
        except (URLError, TimeoutError) as exc:
            if attempt == 2:
                raise RuntimeError("无法连接 OpenAlex 或请求超时。") from exc
            time.sleep(2 ** attempt)


def main(argv=None):
    parser = argparse.ArgumentParser(description="按 config/papers.csv 的 OpenAlex ID 刷新或核查离线缓存。")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="只核查本地缓存，不访问网络。")
    mode.add_argument("--missing-only", action="store_true", help="仅获取尚未缓存的论文。")
    parser.add_argument("--cache", type=Path, default=CACHE, help="离线 JSON 缓存路径。")
    args = parser.parse_args(argv)
    ids = list(dict.fromkeys(row["openalex_id"] for row in read_catalog_rows(SEED_CSV)
                             if row.get("openalex_id")))
    if any(not WORK_ID.fullmatch(key) for key in ids):
        parser.error("openalex_id 应为 W 开头的 OpenAlex 作品编号。")
    records = load_cache(args.cache)
    failures = []
    if not args.check:
        api_key = os.getenv("OPENALEX_API_KEY")
        for work_id in ids:
            if args.missing_only and work_id in records:
                continue
            try:
                records[work_id] = fetch_work(work_id, api_key)
                save_cache(args.cache, records)
            except (RuntimeError, ValueError) as exc:
                failures.append(work_id)
                print(f"{work_id}: {exc}", file=sys.stderr)

    works = [records[work_id]["work"] for work_id in ids if work_id in records]
    with_references = sum(bool(work["referenced_works"]) for work in works)
    references = sum(len(work["referenced_works"]) for work in works)
    print(f"OpenAlex: {len(works)}/{len(ids)} 条记录，{with_references} 条返回非空参考文献，共 {references} 个引用 ID。")
    if failures:
        print("刷新失败，原有缓存已保留：" + ", ".join(failures), file=sys.stderr)
    if len(works) != len(ids):
        print("缺少记录：" + ", ".join(work_id for work_id in ids if work_id not in records), file=sys.stderr)
    return int(bool(failures) or len(works) != len(ids))


if __name__ == "__main__":
    raise SystemExit(main())
