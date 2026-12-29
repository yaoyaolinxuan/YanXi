import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from backend.library import init_catalog as catalog, openalex_cache


def work(work_id="W123", doi="10.1234/example"):
    return {
        "source_url": openalex_cache.API + work_id,
        "fetched_at": "2025-01-01T01:00:00+00:00",
        "work": {
            "id": "https://openalex.org/" + work_id,
            "title": "River assessment",
            "doi": "https://doi.org/" + doi,
            "authorships": [{"author": {"display_name": "Example Author"}}],
            "abstract_inverted_index": {"water": [1], "Fresh": [0]},
            "cited_by_count": 3,
            "referenced_works": ["https://openalex.org/W42"],
            "referenced_works_count": 1,
        },
    }


class PaperCatalogTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "research.sqlite3"
        self.csv = self.db.with_name("papers.csv")
        self.enterContext(patch.object(catalog, "SEED_CSV", self.csv))
        self.cache = self.db.with_name("cache.json")
        self.enterContext(patch.object(catalog, "load_cache", lambda: openalex_cache.load_cache(self.cache)))

    def test_empty_until_user_supplies_a_catalog(self):
        self.assertEqual(catalog.init_catalog(self.db), 0)
        self.assertEqual(catalog.list_papers(self.db), [])
        self.csv.write_text("title\n文化景观\n文化景观\n", encoding="utf-8-sig")
        self.assertEqual(catalog.init_catalog(self.db), 1)
        paper, = catalog.list_papers(self.db)
        self.assertTrue(paper["id"].startswith("seed:"))
        self.assertEqual(paper["short_name"], "文化景观")
        self.assertIsNone(paper["year"])
        self.assertEqual(paper["venue"], "")

    def test_example_csv_is_valid(self):
        self.csv.write_bytes((catalog.ROOT / "config/papers.example.csv").read_bytes())
        self.assertEqual(catalog.init_catalog(self.db), 2)
        self.assertEqual(len(catalog.list_papers(self.db, is_classic=True)), 1)

    def test_csv_adds_never_overwrites_or_resurrects(self):
        self.csv.write_text("title,doi,year,status,is_classic\nRiver assessment,10.1234/ABC,2024,skimmed,true\n",
                            encoding="utf-8")
        catalog.init_catalog(self.db)
        paper, = catalog.list_papers(self.db, status="skimmed", is_classic=True, query="river")
        pid = paper["id"]
        self.assertEqual(pid, "doi:10.1234/abc")
        catalog.set_paper_status(self.db, pid, "deep_read")
        catalog.update_paper(self.db, pid, {"title": "Edited"})
        self.csv.write_text("title,doi\nUpdated,10.1234/ABC\nNew title,\n", encoding="utf-8")
        self.assertEqual(catalog.init_catalog(self.db), 2)
        paper, = catalog.list_papers(self.db, status="deep_read")
        self.assertEqual(paper["title"], "Edited")
        catalog.delete_paper(self.db, pid)
        self.assertEqual(catalog.init_catalog(self.db), 1)

    def test_bad_csv_reports_line_and_is_atomic(self):
        catalog.init_catalog(self.db)
        for row in ("Missing year,xx,,", "Invalid status,,read,", "Bad DOI,,,xyz", ",2025,,"):
            with self.subTest(row=row):
                self.csv.write_text("title,year,status,doi\nA study,2021,,\n" + row, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "papers.csv 第 3 行"):
                    catalog.init_catalog(self.db)
                self.assertEqual(catalog.list_papers(self.db), [])

    def test_status_only_emits_log_entries_for_real_changes(self):
        self.csv.write_text("title,openalex_id\nExcavation,W22", encoding="utf-8")
        catalog.init_catalog(self.db)
        pid = "openalex:W22"
        for invalid in ("done", None, []):
            with self.assertRaises(catalog.CatalogProblem):
                catalog.set_paper_status(self.db, pid, invalid)
        for status in ("skimmed", "skimmed", "reread"):
            catalog.set_paper_status(self.db, pid, status)
        with closing(sqlite3.connect(self.db)) as conn:
            rows = conn.execute("SELECT old_status,new_status FROM paper_status_changes ORDER BY id").fetchall()
        self.assertEqual(rows, [("to_read", "skimmed"), ("skimmed", "reread")])

    def test_crud_deduplicates_versions_and_protects_dependencies(self):
        catalog.init_catalog(self.db)
        for identity, pid in [
            ({"arxiv_id": "2512.12345v2"}, "arxiv:2512.12345"),
            ({"openreview_forum": "example"}, "openreview:example"),
            ({"doi": "https://doi.org/10.1234/Ex.1"}, "doi:10.1234/ex.1"),
        ]:
            status, paper = catalog.upsert_paper(self.db, dict(
                identity, short_name="Local", title="First Upload", venue="Journal", year=2025))
            self.assertEqual((status, paper["id"]), (201, pid))
            catalog.set_paper_status(self.db, pid, "reread")
            status, paper = catalog.upsert_paper(self.db, {"id": pid, "title": "Revised"})
            self.assertEqual((status, paper["status"]), (200, "reread"))
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("CREATE TABLE components (paper_id TEXT)")
            conn.execute("INSERT INTO components VALUES (?)", (pid,))
        with self.assertRaises(catalog.CatalogProblem) as caught:
            catalog.delete_paper(self.db, pid)
        self.assertEqual(caught.exception.status, 409)
        with self.assertRaises(catalog.CatalogProblem):
            catalog.update_paper(self.db, pid, {"doi": "10.5678/wrong"})

    def test_trash_survives_restart_and_preserves_status_and_deletion_order(self):
        catalog.init_catalog(self.db)
        first, second = "arxiv:2411.12345", "arxiv:2411.12346"
        for pid in (first, second):
            catalog.upsert_paper(self.db, dict(id=pid, title="Example", short_name="Sample",
                                               year=2024, venue="Test"))
        catalog.set_paper_status(self.db, first, "reread")
        catalog.set_trashed(self.db, first, True)
        stamp = catalog.get_paper(self.db, first)["trashed_at"]
        self.assertTrue(stamp.endswith("Z"))
        catalog.set_trashed(self.db, second, True)
        catalog.set_trashed(self.db, first, True)
        catalog.init_catalog(self.db)
        self.assertEqual(len(catalog.list_papers(self.db)), 0)
        trashed = catalog.list_papers(self.db, trashed=True)
        self.assertEqual([p["id"] for p in trashed], [second, first])
        self.assertEqual(trashed[1]["trashed_at"], stamp)
        self.assertTrue(all(p["is_trashed"] for p in trashed))
        for _ in range(2):
            catalog.set_trashed(self.db, first, False)
        paper, = catalog.list_papers(self.db, query=first)
        self.assertFalse(paper["is_trashed"])
        self.assertEqual(paper["status"], "reread")
        with self.assertRaises(catalog.CatalogProblem) as caught:
            catalog.set_trashed(self.db, "arxiv:9999.99999", True)
        self.assertEqual(caught.exception.status, 404)

    def test_explicit_save_restores_paper_but_hard_delete_remains_available(self):
        catalog.init_catalog(self.db)
        payload = {"arxiv_id": "2512.12345", "short_name": "New", "title": "Saved paper",
                   "year": 2025, "venue": "arXiv"}
        _, paper = catalog.upsert_paper(self.db, payload)
        pid = paper["id"]
        catalog.set_trashed(self.db, pid, True)
        self.assertTrue(catalog.update_paper(self.db, pid, {"title": "Renamed"})["is_trashed"])
        code, restored = catalog.upsert_paper(self.db, payload)
        self.assertEqual(code, 200)
        self.assertFalse(restored["is_trashed"])
        catalog.set_trashed(self.db, pid, True)
        self.assertEqual(catalog.delete_paper(self.db, pid), {"id": pid})
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM paper_trash").fetchone()[0], 0)

    def test_offline_references_and_doi_mismatch(self):
        self.csv.write_text("title,openalex_id,doi\nRiver,W123,\nLake,W222,10.5678/different", encoding="utf-8")
        openalex_cache.save_cache(self.cache, {"W123": work(), "W222": work("W222")})
        with patch.object(openalex_cache, "urlopen", side_effect=AssertionError("network during offline init")):
            catalog.init_catalog(self.db)
        detail = catalog.get_paper(self.db, "openalex:W123")
        self.assertEqual(detail["doi"], "10.1234/example")
        self.assertEqual(detail["openalex"]["abstract"], "Fresh water")
        self.assertEqual(detail["openalex"]["authors"], ["Example Author"])
        self.assertEqual(detail["openalex"]["referenced_works"], ["https://openalex.org/W42"])
        wrong = catalog.get_paper(self.db, "doi:10.5678/different")
        self.assertFalse(wrong["openalex"]["matches_catalog"])
        self.assertIsNone(wrong["cited_by_count"])
        self.assertNotIn("abstract", wrong["openalex"])

    def test_openalex_refresh_retries_only_missing_records(self):
        self.csv.write_text("title,openalex_id\nFirst,W123\nSecond,W222", encoding="utf-8")
        openalex_cache.save_cache(self.cache, {"W123": work()})
        args = ["--cache", str(self.cache), "--missing-only"]
        with patch.object(openalex_cache, "SEED_CSV", self.csv), redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            with patch.object(openalex_cache, "fetch_work", side_effect=RuntimeError("OpenAlex HTTP 429")):
                self.assertEqual(openalex_cache.main(args), 1)
            self.assertEqual(openalex_cache.load_cache(self.cache), {"W123": work()})
            with patch.object(openalex_cache, "fetch_work", return_value=work("W222")) as fetch:
                self.assertEqual(openalex_cache.main(args), 0)
                self.assertEqual([call.args[0] for call in fetch.call_args_list], ["W222"])


if __name__ == "__main__":
    unittest.main()
