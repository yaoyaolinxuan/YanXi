"""Read-only summaries of local work, without opening PDFs or refreshing the frontier."""

import sqlite3
from contextlib import closing
from pathlib import Path

from . import init_catalog, paper_store


def _frontier(conn):
    # The edition table exists only after the first successful manual refresh.
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='frontier_edition'").fetchone():
        return [], None
    rows = conn.execute("""
        SELECT json_extract(e.content, '$.fetched_at') AS fetched_at,
               json_extract(item.value, '$.id') AS id,
               json_extract(item.value, '$.title') AS title,
               json_extract(item.value, '$.year') AS year,
               json_extract(item.value, '$.venue') AS venue,
               json_extract(item.value, '$.source_name') AS source_name
        FROM frontier_edition e, json_each(e.content, '$.items') item
        WHERE e.id=1 AND json_valid(e.content) AND item.type='object'
        ORDER BY item.key LIMIT 3
    """)
    results = []
    fetched = None
    for row in rows:
        item = dict(row)
        fetched = item.pop("fetched_at")
        if item["id"] and item["title"]:
            results.append(item)
    return results, fetched


def snapshot(db):
    """Use one SQLite snapshot. Only the newest version counts as an experiment."""
    with closing(sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        counts = dict.fromkeys(init_catalog.STATUSES, 0)
        counts.update(conn.execute("SELECT status, COUNT(*) FROM papers GROUP BY status"))
        counts["papers"] = sum(counts.values())
        counts.update(conn.execute("""
            SELECT (SELECT COUNT(*) FROM drafts) AS drafts,
                   (SELECT COUNT(*) FROM materials) AS materials,
                   (SELECT COUNT(*) FROM components) AS components,
                   (SELECT COUNT(DISTINCT experiment_id) FROM writing_experiment_versions) AS experiments,
                   (SELECT COUNT(*) FROM job_tasks WHERE status IN ('queued','running')) AS active_jobs
        """).fetchone())
        # No added-at column exists. Insertion order is independent of publication year.
        papers = [dict(row) for row in conn.execute("""
            SELECT id, title, NULLIF(year, 0) AS year, venue, status
            FROM papers ORDER BY rowid DESC LIMIT 5
        """)]
        documents = conn.execute("""
            SELECT paper_id, document_id FROM paper_fulltext JOIN papers ON papers.id=paper_id
        """).fetchall()
        drafts = [dict(row) for row in conn.execute("""
            SELECT id, title, venue, word_count, updated_at FROM drafts
            ORDER BY updated_at DESC, rowid DESC LIMIT 3
        """)]
        experiments = [dict(row) for row in conn.execute("""
            SELECT experiment_id AS id, version,
                   json_extract(snapshot, '$.name') AS title, json_extract(snapshot, '$.type') AS type,
                   json_extract(snapshot, '$.status') AS status, json_extract(snapshot, '$.updated_at') AS updated_at
            FROM writing_experiment_versions JOIN (
                SELECT experiment_id, MAX(version) AS version
                FROM writing_experiment_versions GROUP BY experiment_id
            ) USING (experiment_id, version)
            WHERE json_valid(snapshot)
            ORDER BY updated_at DESC, experiment_id LIMIT 3
        """)]
        frontier, fetched = _frontier(conn)

    # Run filesystem checks outside the read transaction so imports can commit.
    folder = paper_store._storage(db)
    ready = {pid for pid, doc in documents if paper_store._artifact_ready(folder / doc)}
    counts["fulltext"] = len(ready)
    for paper in papers:
        paper["has_fulltext"] = paper["id"] in ready
    return dict(counts=counts, papers=papers, drafts=drafts, experiments=experiments,
                frontier=frontier, frontier_updated_at=fetched)
