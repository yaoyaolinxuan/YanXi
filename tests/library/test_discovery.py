"""Exercise the public overlay and saving trusted feed records without fetching papers."""

import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from backend.library import discovery, init_catalog, paper_graph


REFERENCE = "openalex:W7127438318"


def sample():
    return dict(id="arxiv:2504.12345", arxiv_id="2504.12345", title="Example Visual Search",
                short_name="Example", year=2025, venue="ExampleConf 2025", authors=["A. Example"],
                doi="https://doi.org/10.1234/example", openalex_id="W999999999991", cited_by_count=10,
                referenced_works=["W7127438318", "https://openalex.org/W7127438318", "bad-reference"],
                fetched_at="2026-12-12T00:00:00+00:00", topic="多模态与视觉", is_classic=True,
                abstract="Example visual search with visual culture and artistic traditions.",
                reason="视觉检索方法示例")


class DiscoveryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "research.sqlite3"
        init_catalog.init_catalog(self.db)
        target = dict(id=REFERENCE, title="Referenced work", year=2020, venue="Example",
                      authors=["A"], openalex_id="W7127438318", cited_by_count=0)
        discovery.add_paper(self.db, target)
        self.record = sample()
        self.paper_id = self.record["id"]
        self.snapshot = self.db.with_name("test-recommendations.json")
        self.snapshot.write_text(json.dumps([self.record]), encoding="utf8")
        patcher = patch.object(discovery, "RECOMMENDATIONS", self.snapshot)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_read_only_overlay_and_filters(self):
        self.assertIsNone(discovery.find_record(self.db, "unknown"))
        self.assertEqual(discovery.find_record(self.db, self.paper_id), self.record)
        original = init_catalog.list_papers(self.db)
        rows = discovery.list_all(self.db)
        public = rows[-1]
        self.assertEqual(len(rows), len(original)+1)
        self.assertEqual(public["id"], self.paper_id)
        self.assertTrue(public["is_public"])
        self.assertFalse(public["has_fulltext"])
        self.assertIsNone(public["status"])
        self.assertNotIn("referenced_works", public)
        self.assertEqual(discovery.list_all(self.db, query="视觉", is_classic=True), [public])
        self.assertEqual(discovery.list_all(self.db, query="VISUAL SEARCH", status="to_read"), [])
        self.assertEqual(discovery.list_all(self.db, query="VISUAL SEARCH", is_classic=False), [])
        with self.assertRaises(init_catalog.CatalogProblem):
            discovery.list_all(self.db, status="bogus")
        graph = paper_graph.build_graph(self.db, include_public=True)
        node = next(n for n in graph["nodes"] if n["id"] == self.paper_id)
        self.assertTrue(node["is_public"])
        self.assertEqual(node["group"], "public")
        self.assertEqual(node["topic"], "多模态与视觉")
        cites = [e for e in graph["edges"] if e["type"] == "cites" and e["source"] == self.paper_id]
        self.assertEqual([e["target"] for e in cites], [REFERENCE])
        self.assertEqual(init_catalog.list_papers(self.db), original)
        self.assertEqual(len(paper_graph.build_graph(self.db)["nodes"]), len(original))
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM paper_discovery").fetchone()[0], 1)
        self.assertFalse(self.db.with_name(self.db.name + ".papers").exists())

    def test_save_preserves_attribution_and_existing_reading_state(self):
        self.assertIsNone(discovery.personal_id(self.db, self.record))
        with ThreadPoolExecutor(max_workers=3) as pool:
            saves = list(pool.map(lambda _: discovery.add_paper(self.db, self.record), range(3)))
        self.assertEqual([s["status"] for s in saves], ["to_read"]*3)
        self.assertEqual(len(init_catalog.list_papers(self.db)), 2)
        self.assertEqual(len(discovery.list_all(self.db)), 2)
        self.assertFalse(any(p["is_public"] for p in discovery.list_all(self.db)))
        init_catalog.set_paper_status(self.db, self.paper_id, "deep_read")
        self.assertEqual(discovery.add_paper(self.db, self.record)["status"], "deep_read")
        self.snapshot.unlink()
        init_catalog.init_catalog(self.db)
        paper = init_catalog.get_paper(self.db, self.paper_id)
        self.assertEqual(paper["openalex"]["authors"], self.record["authors"])
        self.assertEqual(paper["openalex"]["referenced_works"], ["https://openalex.org/W7127438318"])
        self.assertEqual(paper["openalex"]["abstract"], self.record["abstract"])
        node = next(n for n in paper_graph.build_graph(self.db)["nodes"] if n["id"] == self.paper_id)
        self.assertEqual(node["topic"], self.record["topic"])
        self.assertEqual(node["reason"], self.record["reason"])
        self.assertEqual(node["group"], "classic")
        init_catalog.delete_paper(self.db, self.paper_id)
        self.assertEqual(len(discovery.list_all(self.db)), 1)

    def test_identify_local_pdf_and_equivalent_records(self):
        local = "local:" + "f"*64
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("INSERT INTO papers(id,short_name,title,year,venue,arxiv_id,doi,status,is_classic)"
                         " VALUES(?,?,?,0,'本地上传',?,?,'reread',0)",
                         (local, "visual.pdf", "Example – Visual Search!", "2504.12345v3", "10.1234/EXAMPLE"))
        feed = [{"id": "one", "doi": self.record["doi"]}, {"id": "two", "title": self.record["title"]},
                {"id": "three", "arxiv_id": self.record["arxiv_id"]}, {"id": "no-match"}]
        self.assertEqual(discovery.personal_ids(self.db, feed), {k: local for k in ("one", "two", "three")})
        self.assertEqual(discovery.add_paper(self.db, self.record)["id"], local)
        self.assertEqual(init_catalog.get_paper(self.db, local)["status"], "reread")
        self.assertFalse(any(p["is_public"] for p in discovery.list_all(self.db)))
        self.assertEqual(len(paper_graph.build_graph(self.db, True)["nodes"]), 2)
        # The public version is already present under the upload's local ID.
        graph = paper_graph.build_graph(self.db)
        node = next(n for n in graph["nodes"] if n["id"] == local)
        self.assertEqual(node["topic"], self.record["topic"])
        self.assertTrue(any(e["source"] == local and e["target"] == REFERENCE and e["type"] == "cites"
                            for e in graph["edges"]))
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE papers SET arxiv_id=NULL, doi=NULL WHERE id=?", (local,))
        # The title is still a duplicate but can no longer prove this citation.
        graph = paper_graph.build_graph(self.db, True)
        self.assertEqual(len(graph["nodes"]), 2)
        self.assertFalse(any(e["source"] == local and e["type"] == "cites" for e in graph["edges"]))

    def test_openalex_feed_without_arxiv_or_count(self):
        feed = dict(self.record, id="openalex:W999999999991", arxiv_id=None, cited_by_count=None,
                    topic="艺术史", is_classic=False)
        saved = discovery.add_paper(self.db, feed)
        self.assertEqual(saved["id"], feed["id"])
        self.assertIsNone(saved["cited_by_count"])
        self.assertIsNone(saved["arxiv_id"])
        self.assertEqual(discovery.personal_id(self.db, self.record), saved["id"])
        row, = discovery.list_all(self.db, query="Example Visual")
        self.assertEqual(row["source_url"], "https://openalex.org/W999999999991")
        self.assertEqual(row["topic"], feed["topic"])
        self.assertEqual(row["status"], "to_read")

    def test_removing_personal_paper_preserves_public_feed(self):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("CREATE TABLE frontier_records (paper_id TEXT PRIMARY KEY, content TEXT)")
            conn.execute("INSERT INTO frontier_records VALUES (?,?)", (self.paper_id, json.dumps(self.record)))
        discovery.add_paper(self.db, self.record)
        init_catalog.delete_paper(self.db, self.paper_id)
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT paper_id FROM frontier_records").fetchone()[0], self.paper_id)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM paper_discovery").fetchone()[0], 1)
        self.assertTrue(discovery.list_all(self.db, query="Example Visual")[0]["is_public"])

    def test_invalid_record_rolls_back(self):
        for invalid in (None, dict(self.record, arxiv_id="2504.12346"), dict(self.record, year=-1)):
            with self.assertRaises(init_catalog.CatalogProblem):
                discovery.add_paper(self.db, invalid)
        self.assertEqual(len(init_catalog.list_papers(self.db)), 1)

    def test_supplemental_abstract_keeps_its_own_source(self):
        url = "https://api.datacite.org/dois/10.48550/arxiv.2504.12345"
        record = dict(self.record, abstract_source_url=url)
        self.snapshot.write_text(json.dumps([record]), encoding="utf8")
        before = paper_graph._read(self.db, True)[0][self.paper_id]
        discovery.add_paper(self.db, record)
        after = paper_graph._read(self.db)[0][self.paper_id]
        for row in (before, after):
            ev = paper_graph._excerpt(row, "artistic")
            self.assertEqual(ev["url"], url)
            self.assertEqual(ev["source"], "DataCite 摘要")
            self.assertEqual(row["source_url"], "https://arxiv.org/abs/2504.12345")
        self.assertIsNone(init_catalog.get_paper(self.db, self.paper_id)["openalex"]["abstract"])


class KeywordTest(unittest.TestCase):
    def test_title_precedes_abstract_and_unmatched_works_have_no_preset_label(self):
        row = dict(title="Books and towns", short_name="", abstract="食物史", abstract_source="摘要")
        self.assertEqual(discovery._topic(row, ["食物史","books"])[0], "books")
        self.assertEqual(discovery._topic(row, ["食物史"])[0], "食物史")
        self.assertEqual(discovery._topic(row, [])[0], "未分类")
