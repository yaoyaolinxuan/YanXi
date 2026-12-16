import json
import sqlite3
import tempfile
import unittest
from collections import Counter
from contextlib import closing
from pathlib import Path

from unittest.mock import patch
from backend.library import discovery, init_catalog, paper_graph, paper_store


class PaperGraphTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "papers.sqlite3"
        init_catalog.init_catalog(self.db)
        profile = patch.object(discovery, "get_profile", return_value={"keywords":["community", "urban", "田野调查"]})
        profile.start()
        self.addCleanup(profile.stop)

    def seed(self):
        for index, (short, title) in enumerate([("Study", "Community memory"),
                                                ("Archive", "Urban heritage"),
                                                ("Context", "Landscape and tradition")]):
            work = "W900" + str(index)
            record = dict(id="openalex:" + work, openalex_id=work, title=title, short_name=short,
                          venue="Example", year=2025, cited_by_count=3, is_classic=index==1,
                          referenced_works=["W9001"] if index==0 else [])
            discovery.add_paper(self.db, record)

    def execute(self, sql, values=()):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute(sql, values)

    def test_catalog_and_provenance(self):
        self.seed()
        graph = paper_graph.build_graph(self.db)
        nodes = {n["id"]: n for n in graph["nodes"]}
        names = {n["short_name"]: n for n in nodes.values()}
        self.assertEqual(len(nodes), len(init_catalog.list_papers(self.db)))
        self.assertEqual(names["Study"]["topic"], "community")
        self.assertIn("community", names["Study"]["topic_reason"])
        self.assertEqual(names["Archive"]["topic"], "urban")
        self.assertEqual(names["Context"]["topic"], "未分类")
        self.assertEqual(names["Archive"]["group"], "classic")
        self.assertEqual(names["Study"]["group"], "unread")
        pairs = set()
        for edge in graph["edges"]:
            a, b = edge["source"], edge["target"]
            self.assertIn(a, nodes)
            self.assertIn(b, nodes)
            self.assertNotEqual(a, b)
            self.assertEqual({a, b}, {item["paper_id"] for item in edge["evidence"]})
            for ev in edge["evidence"]:
                self.assertTrue(ev["source"] and ev["quote"])
            if edge["type"] == "cites":
                self.assertTrue(all(ev["url"].startswith("https://") for ev in edge["evidence"]))
                self.assertNotIn((a, b), pairs)
                pairs.add((a, b))
        self.assertIn((names["Study"]["id"], names["Archive"]["id"]), pairs)
        self.assertNotIn((names["Archive"]["id"], names["Study"]["id"]), pairs)
        init_catalog.set_paper_status(self.db, names["Study"]["id"], "deep_read")
        changed = {n["id"]: n for n in paper_graph.build_graph(self.db)["nodes"]}
        self.assertEqual(changed[names["Study"]["id"]]["group"], "read")

    def test_stale_openalex_record_and_deleted_papers(self):
        self.seed()
        self.execute("UPDATE papers SET openalex_id='W1' WHERE short_name='Study'")
        self.execute("DELETE FROM papers WHERE short_name='Archive'")
        graph = paper_graph.build_graph(self.db)
        paper = next(n for n in graph["nodes"] if n["short_name"] == "Study")
        self.assertIsNone(paper["cited_by_count"])
        for edge in graph["edges"]:
            self.assertNotIn("openalex:W9001", (edge["source"], edge["target"]))
            if edge["type"] == "cites":
                self.assertNotIn(paper["id"], (edge["source"], edge["target"]))

    def test_only_unambiguous_in_library_references_become_citations(self):
        self.seed()
        with closing(sqlite3.connect(self.db)) as conn:
            ids = dict(conn.execute("SELECT short_name,id FROM papers"))
            works = dict(conn.execute("SELECT paper_id,openalex_id FROM paper_openalex"))
        source, target, third = ids["Study"], ids["Archive"], ids["Context"]
        self.execute("UPDATE paper_openalex SET referenced_works='invalid'")
        refs = [works[source], works[target], works[target], {}, "https://openalex.org/W1"]
        self.execute("UPDATE paper_openalex SET referenced_works=? WHERE paper_id=?", (json.dumps(refs), source))
        citations = [e for e in paper_graph.build_graph(self.db)["edges"] if e["type"] == "cites"]
        self.assertEqual([(e["source"], e["target"]) for e in citations], [(source, target)])
        self.execute("UPDATE paper_openalex SET openalex_id=? WHERE paper_id=?", (works[target], third))
        self.execute("UPDATE papers SET openalex_id=? WHERE id=?", (works[target].split("/")[-1], third))
        self.assertFalse(any(e["type"] == "cites" for e in paper_graph.build_graph(self.db)["edges"]))

    def test_imported_pdf_and_components(self):
        self.execute("DELETE FROM papers")
        self.assertEqual(paper_graph.build_graph(self.db), {"nodes": [], "edges": []})
        paper_store.initialize(self.db)
        for pid, title in [("x", "乡村地方志"), ("y", "乡村田野调查"), ("z", "Human motion")]:
            self.execute("INSERT INTO papers (id,short_name,title,year,venue,status,is_classic)"
                         " VALUES (?,?,?,0,'本地上传','to_read',0)", (pid, pid, title))
        document = "a" * 64
        folder = self.db.with_name(self.db.name + ".papers") / document
        folder.mkdir(parents=True)
        (folder / "paper.pdf").touch()
        manifest = {"authors": [], "sections": [], "pages": [
            {"page": 1, "text": "摘 要：本研究探索田野调查在乡村地方志中的应用。\n1 引言\n其他背景说明"}
        ]}
        (folder / "fulltext.json").write_text(json.dumps(manifest), encoding="utf8")
        self.execute("INSERT INTO paper_documents VALUES (?,1)", (document,))
        self.execute("INSERT INTO paper_fulltext VALUES ('x',?,'{}')", (document,))
        self.execute("CREATE TABLE components(id TEXT, paper_id TEXT, name TEXT, canonical TEXT)")
        for index, (pid, canonical) in enumerate([("x", "口述史"), ("x", "口述史"),
                                                  ("y", "口述史"), ("z", "文献整理")]):
            self.execute("INSERT INTO components VALUES (?,?,'同名不同规范',?)", (str(index), pid, canonical))
        graph = paper_graph.build_graph(self.db)
        nodes = {n["id"]: n for n in graph["nodes"]}
        self.assertEqual(nodes["x"]["topic"], "田野调查")
        self.assertIn("摘要", nodes["x"]["topic_reason"])
        self.assertIsNone(nodes["x"]["year"])
        self.assertEqual(nodes["z"]["topic"], "未分类")
        self.assertEqual(Counter(e["type"] for e in graph["edges"]), {"similar": 1, "shares_component": 1})
        for edge in graph["edges"]:
            self.assertEqual({edge["source"], edge["target"]}, {"x", "y"})
            if edge["type"] == "similar":
                self.assertGreater(edge["score"], 0)
                self.assertLessEqual(edge["score"], 1)
                self.assertIn("TF-IDF", edge["reason"])
                self.assertTrue(any("PDF" in e["source"] for e in edge["evidence"]))
            else:
                self.assertIn("口述史", edge["reason"])

    def test_similarity_ties_are_stable_and_bidirectional_duplicates_removed(self):
        self.execute("DELETE FROM papers")
        for pid in "fedcba":
            self.execute("INSERT INTO papers (id,short_name,title,year,venue,status,is_classic)"
                         " VALUES (?,?, 'Tree canopy detection',0,'本地上传','to_read',0)", (pid, pid))
        graph = paper_graph.build_graph(self.db)
        self.assertEqual(graph, paper_graph.build_graph(self.db))
        pairs = {frozenset([e["source"], e["target"]]) for e in graph["edges"]}
        self.assertEqual(len(pairs), len(graph["edges"]))
        self.assertEqual(len(pairs), 12)  # top three per paper, stable paper-ID tie break, union
        self.assertTrue(all(e["score"] == 1 for e in graph["edges"]))
