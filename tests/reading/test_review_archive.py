"""用合成归档检查跨版本索引、隐私过滤、重名和原子更新。"""

import io
import json
import tarfile

import pytest

from backend.reading import review_archive as archive


def test_archive_lookup_and_atomic_rebuild(tmp_path, monkeypatch):
    index = tmp_path / "openreview.sqlite3"
    monkeypatch.setenv("READING_REVIEW_INDEX", str(index))
    assert archive.lookup(["A Long Example Title"]) is None
    source = tmp_path / "iclr.tar.bz2"
    title = "A Long Example Title"
    public = {"readers": ["everyone"]}
    note = {**public, "id": "r1", "forum": "a", "_kind": "Official_Review",
            "content": {"review": "public", "hidden": {"value": "private", "readers": ["AC"]}}}
    with tarfile.open(source, "w:bz2") as stream:
        def add(name, records):
            content = b"".join(json.dumps(r).encode() + b"\n" for r in records)
            info = tarfile.TarInfo(name)
            info.size = len(content)
            stream.addfile(info, io.BytesIO(content))
        add("data/iclr_2023/reviews.jsonl", [note, {**note, "readers": ["AC"]}, {**note, "ddate": 1}])
        add("data/iclr_2023/papers.jsonl", [{**public, "id": "a", "content": {"title": title}}])
        add("data/iclr_2024/papers.jsonl", [
            {**public, "id": k, "content": {"title": {"value": "The same repeated title"}}}
            for k in ("b", "c")])
    assert archive.build(source, index) == (3, 1)
    forum, notes = archive.lookup(["A LONG EXAMPLE:\nTitle"])
    assert forum == "a" and notes[0]["content"] == {"review": "public"}
    assert archive.lookup([title], "unknown") is None
    with pytest.raises(archive.AmbiguousTitle):
        archive.lookup(["The same repeated title"])
    source.write_bytes(b"corrupt")
    with pytest.raises(tarfile.TarError):
        archive.build(source, index)
    assert archive.lookup([], "a") == (forum, notes)
