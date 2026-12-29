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


def snapshot(db, *, reading_states=None):
    """Only active papers and the latest version of each import count toward totals."""
    with closing(sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        counts = dict.fromkeys(init_catalog.STATUSES, 0)
        counts.update(conn.execute("""
            SELECT p.status, COUNT(*) FROM papers p
            LEFT JOIN paper_trash t ON t.paper_id=p.id WHERE t.paper_id IS NULL GROUP BY p.status
        """))
        counts["papers"] = sum(counts.values())
        counts.update(conn.execute("""
            SELECT (SELECT COUNT(*) FROM drafts) AS drafts,
                   (SELECT COUNT(*) FROM materials) AS materials,
                   (SELECT COUNT(*) FROM components) AS components,
                   (SELECT COUNT(DISTINCT experiment_id) FROM writing_experiment_versions) AS experiments,
                   (SELECT COUNT(*) FROM job_tasks WHERE status IN ('queued','running')) AS active_jobs
        """).fetchone())
        # Insertion order reflects additions independently of the year of publication.
        papers = [dict(row) for row in conn.execute("""
            SELECT p.id, p.title, NULLIF(p.year, 0) AS year, p.venue, p.status FROM papers p
            LEFT JOIN paper_trash t ON t.paper_id=p.id WHERE t.paper_id IS NULL
            ORDER BY p.rowid DESC LIMIT 5
        """)]
        documents = conn.execute("""
            SELECT p.id, f.document_id FROM papers p
            JOIN paper_fulltext f ON f.paper_id=p.id
            LEFT JOIN paper_trash t ON t.paper_id=p.id
            WHERE t.paper_id IS NULL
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

    # Release the read transaction before checking the files on disk.
    ready = {pid: token for pid, doc in documents if (token := paper_store.published_document(db, pid, doc))}
    counts["fulltext"] = len(ready)
    stages, running, failed = reading_states(ready) if reading_states and ready else ({}, set(), set())
    # Count the same disjoint categories that the catalog's AI filter presents.
    counts["ai_full"] = sum(bool(stages.get(pid, {}).get("full")) for pid in ready if pid not in running)
    counts["ai_running"] = len(running)
    for paper in papers:
        pid = paper["id"]
        paper["has_fulltext"] = pid in ready
        if pid in ready:
            paper["reading_stages"] = stages.get(pid, {})
            paper["reading_running"] = pid in running
            paper["reading_failed"] = pid in failed
    return dict(counts=counts, papers=papers, drafts=drafts, experiments=experiments,
                frontier=frontier, frontier_updated_at=fetched)
