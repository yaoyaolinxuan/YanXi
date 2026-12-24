"""Publication filters use only temporary catalogs and isolated metadata."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from backend.library import bibliography, discovery, frontier, init_catalog as catalog, paper_store, publication
from backend.shared import profile


class PublicationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.db = root / "test.sqlite"
        (root / "default.json").write_text("{}", encoding="utf-8")
        self.enterContext(patch.object(profile, "CONFIG", root))
        self.enterContext(patch.object(catalog, "SEED_CSV", root / "papers.csv"))
        self.enterContext(patch.object(catalog, "load_cache", return_value={}))
        self.enterContext(patch.object(discovery, "RECOMMENDATIONS", root / "recommended-papers.json"))
        catalog.init_catalog(self.db)

    def test_empty_library_and_personal_csv_are_read_only(self):
        bibliography.initialize(self.db)
        self.assertEqual(publication.enrich(self.db, discovery.list_all(self.db)), [])
        catalog.SEED_CSV.write_text(
            "title,year,venue,arxiv_id,doi,openreview_id,openalex_id,status,is_classic\n"
            "River,2025,ICML,2501.01111,10.1000/abc,river,W12,skimmed,true\n"
            "Pond,2024,Nature,,,,,to_read,false\n"
            "Lake,2023,arXiv,,10.48550/arXiv.2304.01234,,,to_read,false\n"
            "Reef,,,,,,,to_read,false\n", encoding="utf-8")
        catalog.init_catalog(self.db)
        papers = discovery.list_all(self.db)
        originals = [dict(p) for p in papers]
        queries = []
        connection = catalog._connect(self.db)
        connection.execute("PRAGMA query_only=ON")
        connection.set_trace_callback(queries.append)
        with patch.object(catalog, "_connect", return_value=connection), \
                patch.object(bibliography, "route", side_effect=AssertionError):
            self.assertIs(publication.enrich(self.db, papers), papers)
        self.assertLessEqual(len(queries), 6)
        self.assertEqual(len(papers), len(originals))
        for before, after in zip(originals, papers):
            self.assertEqual({key: after[key] for key in before}, before)
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM bibliography").fetchone()[0], 0)
        self.assertEqual([p["publication_type"] for p in papers], ["inproceedings", "article", "preprint", "misc"])
        self.assertEqual(set(papers[0]["sources"]), {"arxiv", "openreview", "openalex"})
        self.assertEqual(papers[2]["source"], "arxiv")
        self.assertEqual(papers[-1]["source"], "other")
        self.assertEqual(catalog.list_papers(self.db, query="10.1000/ABC")[0]["title"], "River")
        self.assertEqual(discovery.list_all(self.db, query="10.1000/ABC", is_classic=True,
                                            status="skimmed")[0]["title"], "River")

    def test_profile_deadlines_and_public_venue_names(self):
        self.assertEqual(publication.classify("International Conference on 3D Vision 2025"), "inproceedings")
        self.assertEqual(publication.classify("ECCV"), "inproceedings")
        self.assertEqual(publication.classify("Example venue"), "misc")
        events = [dict(name="Example venue", category="期刊", deadline="2026-01-01"),
                  dict(name="Project meeting", deadline="2026-02-01", description="Not a venue")]
        (profile.CONFIG / "local.json").write_text(json.dumps(dict(deadlines=events)), encoding="utf-8")
        self.assertEqual(publication.classify("Example venue"), "article")
        self.assertEqual(publication.classify("Project meeting"), "misc")
        self.assertEqual(publication.classify("Not a venue"), "misc")
        self.assertEqual(publication.classify(""), "misc")

    def test_recommendation_keeps_corrections_after_saving(self):
        bibliography.initialize(self.db)
        row = dict(id="arxiv:2501.11111", arxiv_id="2501.11111", title="Example", year=2024, venue="arXiv 2024")
        discovery.RECOMMENDATIONS.write_text(json.dumps([row]), encoding="utf-8")
        pid = row["id"]

        def read():
            paper, = discovery.list_all(self.db)
            return publication.enrich(self.db, [paper])[0]

        self.assertEqual(read()["publication_type"], "preprint")
        self.assertEqual(bibliography.route(self.db, "GET", [pid], None)[1]["entry"]["type"], "misc")
        saved = bibliography.route(self.db, "PATCH", [pid], {"venue": "ICML", "year": 2025})[1]
        self.assertEqual(saved["entry"]["type"], "inproceedings")
        self.assertEqual(read()["publication_type"], "inproceedings")
        discovery.add_paper(self.db, row)
        paper = read()
        self.assertFalse(paper["is_public"])
        self.assertEqual(paper["publication_venue"], "ICML")
        self.assertEqual(paper["publication_year"], 2025)
        self.assertEqual(paper["venue"], row["venue"])
        for kind in ("article", "book", "misc"):
            bibliography.route(self.db, "PATCH", [pid], {"type": kind})
            self.assertEqual(read()["publication_type"], kind)
        bibliography.route(self.db, "PATCH", [pid], {"venue": "", "year": None})
        cleared = read()
        self.assertEqual(cleared["publication_venue"], "")
        self.assertIsNone(cleared["publication_year"])
        self.assertEqual(bibliography.route(self.db, "GET", [pid], None)[1]["citekey"], saved["citekey"])

    def test_sources_are_independent_of_publication_status(self):
        pid = "arxiv:2501.11111"
        catalog.upsert_paper(self.db, dict(id=pid, title="Example", short_name="One", venue="ICLR", year=2025))
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.executescript(paper_store.SCHEMA)
            conn.execute("INSERT INTO paper_documents VALUES ('doc', 1)")
            conn.execute("INSERT INTO paper_fulltext VALUES (?, 'doc', ?)",
                         (pid, json.dumps({"kind": "upload", "filename": "private.pdf"})))
            conn.execute("INSERT INTO paper_discovery (paper_id,source_url) VALUES (?, ?)",
                         (pid, "https://openreview.net/forum?id=example"))
            conn.execute("""INSERT INTO papers (id,title,short_name,venue,year,arxiv_id,status,is_classic)
                            VALUES ('local:1','Sample','Sample','本地上传',0,'2412.01234','to_read',0)""")
        uploaded, = catalog.list_papers(self.db, query="arXiv:2412.01234")
        rows = publication.enrich(self.db, [
            catalog.get_paper(self.db, pid), uploaded,
            dict(id="arxiv:2401.12345", venue="Unknown Workshop", year=2024),
            dict(id="example", venue="ICML-like", source_url="https://wrongarxiv.org/abs/1"),
        ])
        self.assertEqual(rows[0]["source"], "local")
        self.assertEqual(rows[0]["publication_type"], "inproceedings")
        self.assertNotIn("private.pdf", str(rows))
        self.assertIn("openreview", rows[0]["sources"])
        self.assertEqual(rows[1]["sources"], ["local", "arxiv"])
        self.assertIsNone(rows[1]["publication_year"])
        self.assertEqual(rows[1]["publication_venue"], "")
        self.assertTrue(all(r["publication_type"] == "misc" for r in rows[1:]))
        self.assertEqual(rows[3]["source"], "other")

    def test_frontier_evidence_is_version_specific(self):
        row = dict(id="arxiv:2501.11111", venue="New outlet", openalex_id="W123")
        record = dict(row, source_name="OpenAlex", publication_type="article")
        frontier._save(self.db, {"items": [record]})
        rows = publication.enrich(self.db, [
            row, dict(row, openalex_id="W987"), dict(row, openalex_matches_catalog=False),
            dict(row, venue="Different outlet"),
        ])
        self.assertEqual([p["publication_type"] for p in rows], ["article", "misc", "misc", "misc"])
        self.assertNotIn("openalex", rows[2]["sources"])

    def test_crossref_source_requires_doi_match(self):
        bibliography.initialize(self.db)
        record = dict(id="doi:10.1234/paper", doi="10.1234/paper", title="Methods", year=2026,
                      venue="Example venue", source_name="Crossref", publication_type="inproceedings")
        frontier._save(self.db, {"items": [record]})
        row, = publication.enrich(self.db, discovery.list_all(self.db))
        self.assertEqual(row["source"], "crossref")
        self.assertEqual(publication.filter_papers([row], {"source": "crossref"}), [row])
        self.assertEqual(row["publication_type"], "inproceedings")
        discovery.add_paper(self.db, record)
        saved, = publication.enrich(self.db, catalog.list_papers(self.db))
        self.assertEqual(saved["sources"], ["crossref"])
        self.assertEqual(bibliography.route(self.db, "GET", [saved["id"]], None)[1]["entry"]["type"], "inproceedings")
        frontier._save(self.db, {"items": [dict(record, doi="10.1234/different")]})
        before, = publication.enrich(self.db, catalog.list_papers(self.db))
        self.assertEqual(before["source"], "other")
        self.assertEqual(before["publication_type"], "misc")

    def test_filters_intersect_and_unknown_year_does_not_match_a_bound(self):
        rows = publication.enrich(self.db, [
            dict(id="local:a", venue="IEEE TPAMI 2024", arxiv_id="2401.11111", year=2024),
            dict(id="arxiv:b", venue="IEEE TPAMI", year=2023),
            dict(id="arxiv:c", venue="ICLR", year=2024),
            dict(id="local:d", venue="IEEE TPAMI", year=None),
        ])
        params = dict(publication_type="article", source="arxiv", venue=" tpami ", year_from="2024", year_to=2024)
        self.assertEqual(publication.filter_papers(rows, params), [rows[0]])
        self.assertEqual(publication.filter_papers(rows, {"year_to": "2024"}), rows[:3])
        self.assertEqual(publication.filter_papers(rows, {"venue": " ", "source": "", "year_from": ""}), rows)
        for invalid in ({"year_from": "24"}, {"year_to": "0"}, {"year_from": "2026", "year_to": "2023"},
                        {"source": "example"}, {"publication_type": "unknown"}, {"venue": []}):
            with self.subTest(invalid=invalid), self.assertRaises(catalog.CatalogProblem) as raised:
                publication.filter_papers(rows, invalid)
            self.assertEqual(raised.exception.status, 422)

    def test_saved_arxiv_authors_require_matching_provenance_and_respect_manual_edits(self):
        bibliography.initialize(self.db)
        pid = "arxiv:2501.00001"
        discovery.add_paper(self.db, dict(id=pid, arxiv_id="2501.00001", title="Publication test example",
                                          year=2025, venue="arXiv", authors=["One", "Two"]))

        def read():
            return bibliography.route(self.db, "GET", [pid], None)[1]

        self.assertEqual(read()["entry"]["authors"], ["One", "Two"])
        self.assertEqual(read()["sources"]["authors"], "arxiv")
        datacite = "https://api.datacite.org/dois/10.48550/arxiv.2501.00001"
        for url, names in [(None, '["A"]'), ("https://arxiv.org/abs/2501.00002", '["A"]'),
                           (datacite, "invalid"), (datacite, '["A",null]'), (datacite, '[" "]'),
                           (datacite, json.dumps(["B" * 257])), (datacite, '["B"]')]:
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute("UPDATE paper_discovery SET source_url=?, authors=? WHERE paper_id=?", (url, names, pid))
            self.assertEqual(read()["entry"]["authors"], ["B"] if names == '["B"]' else [])
        self.assertEqual(read()["sources"]["authors"], "datacite")
        for names in (["Manual"], []):
            bibliography.route(self.db, "PATCH", [pid], {"authors": names})
            self.assertEqual(read()["entry"]["authors"], names)
            self.assertEqual(read()["sources"]["authors"], "user")

    def test_verified_openalex_authors_take_priority(self):
        bibliography.initialize(self.db)
        pid = "arxiv:2501.00001"
        discovery.add_paper(self.db, dict(id=pid, arxiv_id="2501.00001", title="Publication test example",
                                          year=2025, venue="arXiv", authors=["Primary"],
                                          openalex_id="W123", cited_by_count=1))
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE paper_discovery SET authors=? WHERE paper_id=?", ('["Fallback"]', pid))
        record = bibliography.route(self.db, "GET", [pid], None)[1]
        self.assertEqual(record["entry"]["authors"], ["Primary"])
        self.assertEqual(record["sources"]["authors"], "openalex")
