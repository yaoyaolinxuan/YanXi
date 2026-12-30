"""One persistent, serial component queue per running workbench."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import logging

from backend.library import components as library, paper_store
from . import components, pipeline, store, team


def snapshot(db, documents):
    if not documents:
        return {}
    # A detail page polls one row while the model is busy. Read both counts
    # and job states from the same transaction as the atomically published cards.
    single = len(documents) == 1
    where = " WHERE paper_id=?" if single else ""
    params = tuple(documents) if single else ()
    with closing(library.connect(db)) as con:
        con.execute("BEGIN")
        counts = dict(con.execute("SELECT paper_id,count(*) FROM components" + where + " GROUP BY paper_id", params))
        states = {r["paper_id"]: dict(status=r["status"], error=r["error"], added=r["added"])
                  for r in con.execute("SELECT * FROM reading_extractions" + where, params)
                  if documents.get(r["paper_id"]) == r["token"]}
    return {pid: dict(count=counts.get(pid, 0), **states.get(pid, {"status": "pending"}))
            for pid in documents}


def eligible():
    documents = paper_store.available_documents(team.db_path)
    stages, busy, _ = team.catalog_states(documents)
    return {p["id"]: (documents[p["id"]], p["short_name"] or p["title"])
            for p in team.catalog.list_papers(team.db_path)
            if p["id"] not in busy and stages.get(p["id"], {}).get("full")}


def checked_blocks(pid, token):
    paper = team.paper(pid)
    blocks = store.get_blocks(pid, shared_ids=True)
    if (not paper or paper["is_trashed"] or team.current_document(pid) != token
            or not team.stage_state(pid, token, blocks, store.get_summary(pid))["full"]):
        raise ValueError("当前版本尚未完成精读，或论文已移入回收站。")
    return paper, pipeline.body_blocks(blocks)


class ExtractionQueue:
    def __init__(self, db):
        self.db = db
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="methods")
        with closing(library.connect(db)) as con, con:
            con.execute("UPDATE reading_extractions SET status='queued' WHERE status='running'")
            pending = list(con.execute("SELECT paper_id,token FROM reading_extractions WHERE status='queued'"))
        for pid, token in pending:
            self.pool.submit(self.run, pid, token)

    def enqueue(self, documents):
        queued = []
        with closing(library.connect(self.db)) as con, con:
            for pid, token in documents.items():
                changed = con.execute("""INSERT INTO reading_extractions(paper_id,token,status)
                    VALUES (?,?,'queued') ON CONFLICT(paper_id,token) DO UPDATE
                    SET status='queued',error='',added=0 WHERE status='failed'""", (pid, token))
                if changed.rowcount:
                    queued.append((pid, token))
        for item in queued:
            self.pool.submit(self.run, *item)
        return len(queued)

    def run(self, pid, token):
        try:
            with closing(library.connect(self.db)) as con, con:
                con.execute("UPDATE reading_extractions SET status='running' WHERE paper_id=? AND token=?", (pid, token))
            paper, blocks = checked_blocks(pid, token)
            cards = components.generate(paper, blocks)
            sources = {b["id"]: b["shared_id"] for b in blocks}
            with pipeline._JOB_LOCK:
                _, latest = checked_blocks(pid, token)
                if sources != {b["id"]: b["shared_id"] for b in latest}:
                    raise ValueError("精读原文已更新，请重试。")
                self.publish(pid, token, cards, sources)
        except Exception as exc:
            logging.exception("组件提取失败 %s", pid)
            with closing(library.connect(self.db)) as con, con:
                con.execute("""UPDATE reading_extractions SET status='failed',error=?
                    WHERE paper_id=? AND token=?""", (str(exc)[:300], pid, token))

    def publish(self, pid, token, cards, sources):
        with closing(library.connect(self.db)) as con, con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT document_id FROM paper_fulltext WHERE paper_id=?", (pid,)).fetchone()
            if (paper_store.published_document(self.db, pid, row[0] if row else None) != token
                    or con.execute("SELECT 1 FROM paper_trash WHERE paper_id=?", (pid,)).fetchone()):
                raise ValueError("论文已更新或移入回收站。")
            known = {components.name_key(value) for pair in con.execute(
                "SELECT name,canonical FROM components WHERE paper_id=?", (pid,)) for value in pair}
            added = 0
            for card in cards:
                keys = {components.name_key(card[k]) for k in ("canonical", "name")}
                if keys & known:
                    continue
                card["sources"] = [sources[s] for s in card["sources"]]
                if not all(s and library._source(con, pid, s) for s in card["sources"]):
                    raise ValueError("原文出处不完整，请重新生成精读。")
                identity = pid + "/" + token + "/" + components.name_key(card["canonical"])
                card["id"] = "method-" + sha256(identity.encode()).hexdigest()[:32]
                values = tuple(library.dump(card[k]) if k in ("tags", "sources") else card[k]
                               for k in library.FIELDS)
                added += con.execute(library.INSERT + " ON CONFLICT(id) DO NOTHING", values).rowcount
                known.update(keys)
            con.execute("""UPDATE reading_extractions SET status='done',added=?
                WHERE paper_id=? AND token=?""", (added, pid, token))
