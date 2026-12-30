"""Offline arXiv API fixtures, with a fresh catalog and no real PDF downloads."""

import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pymupdf

from backend.library import arxiv_search as search, bibliography, discovery, init_catalog as catalog, paper_store
from backend.library.materials import Problem


ID = "1502.99991"
PID = "arxiv:" + ID
TITLE = "Test: Photons and Spins"


def atom(*identifiers, total=None):
    entries = "".join(f"""
      <entry>
        <id>http://arxiv.org/abs/{identifier}</id>
        <title>Test: Photons
        and Spins</title>
        <author><name>Ada Example</name></author><author><name>Bo Song</name></author>
        <published>2015-02-19T10:00:00Z</published>
        <summary>Short  abstract.</summary>
        <link title="pdf" href="https://example.invalid/fake.pdf" />
      </entry>""" for identifier in identifiers)
    return io.BytesIO(f"""<feed xmlns="http://www.w3.org/2005/Atom"
       xmlns:os="http://a9.com/-/spec/opensearch/1.1/">
       <os:totalResults>{len(identifiers) if total is None else total}</os:totalResults>
       {entries}</feed>""".encode())


def datacite(identifier):
    return io.BytesIO(json.dumps({"data": {"id": "10.48550/arXiv." + identifier, "attributes": {
        "titles": [{"title": TITLE}], "creators": [{"name": "Bo Song"}], "publicationYear": 2015,
        "descriptions": [{"descriptionType": "Abstract", "description": "A result."}]
    }}}).encode())


def datacite_page(*identifiers, total=None):
    rows = [json.loads(datacite(aid).read())["data"] for aid in identifiers]
    return io.BytesIO(json.dumps({
        "meta": {"total": len(rows) if total is None else total}, "data": rows,
    }).encode())


class SearchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "search.sqlite3"
        catalog.init_catalog(self.db)
        paper_store.initialize(self.db)
        self.before = catalog.list_papers(self.db)
        self.fetch = self.enterContext(patch.object(search, "urlopen"))
        self.wait = self.enterContext(patch.object(search.time, "sleep"))
        self.enterContext(patch.object(search, "_last_request", None))
        self.enterContext(patch.object(search, "_retry_after", 0))
        self.enterContext(patch.dict(search._pages, clear=True))

    def get(self, q, **options):
        status, result = search.route(self.db, "GET", [], dict(q=q, **options), {})
        self.assertEqual(status, 200)
        return result

    def save(self, pid=PID, **options):
        status, result = search.route(self.db, "POST", [], {}, dict(id=pid, **options))
        self.assertEqual(status, 200)
        return result

    def query(self):
        url = urlsplit(self.fetch.call_args[0][0].full_url)
        self.assertEqual((url.scheme, url.netloc, url.path), ("https", "export.arxiv.org", "/api/query"))
        return {k: v[0] for k, v in parse_qs(url.query).items()}

    def test_search_paging_keyword_title_author_and_duplicate_cache(self):
        self.fetch.side_effect = [atom(ID + "v3", ID + "v1", total=32), atom(), atom()]
        page = self.get("photons spin", page="2", sort="newest")
        self.assertEqual(self.query(), dict(search_query="all:photons AND all:spin", start="10",
                                            max_results="10", sortBy="submittedDate", sortOrder="descending"))
        self.assertEqual((page["page"], page["has_more"], page["total"]), (2, True, 32))
        item, = page["items"]
        self.assertEqual(item["title"], TITLE)
        self.assertEqual(item["abstract"], "Short abstract.")
        self.assertEqual(item["authors"], ["Ada Example", "Bo Song"])
        self.assertEqual((item["date"], item["year"]), ("2015-02-19", 2015))
        self.assertEqual(item["source_url"], "https://arxiv.org/abs/" + ID)
        self.assertIsNone(item["personal_id"])
        self.assertEqual(self.get("photons  spin", page=2, sort="newest"), page)
        self.assertEqual(self.fetch.call_count, 1)
        self.assertEqual(self.get('ti:"quantum theory"')["items"], [])
        self.assertEqual(self.query()["search_query"], 'ti:"quantum theory"')
        self.assertEqual(self.query()["sortBy"], "relevance")
        self.assertFalse(self.get("作者：Ada Example")["has_more"])
        self.assertEqual(self.query()["search_query"], 'au:"Ada Example"')
        self.assertEqual(self.wait.call_count, 2)
        self.assertEqual(catalog.list_papers(self.db), self.before)

    def test_accept_ids_and_links_only_on_arxiv_hosts(self):
        self.fetch.side_effect = [atom(ID + "v2"), atom("hep-th/9901234v2")]
        for query in (ID, "arXiv: 1502.99991v3", "https://arxiv.org/pdf/1502.99991v3.pdf?download=1",
                      "https://www.arxiv.org/html/1502.99991v1#section", "arxiv.org/abs/1502.99991"):
            self.assertEqual(self.get(query)["items"][0]["id"], PID)
            self.assertEqual(self.query(), {"id_list": ID})
        self.assertEqual(self.fetch.call_count, 1)
        self.assertEqual(self.get("https://arxiv.org/abs/hep-th/9901234")["items"][0]["id"],
                         "arxiv:hep-th/9901234")
        self.assertEqual(self.query()["id_list"], "hep-th/9901234")

    def test_reopening_dialog_checks_local_membership_without_an_outbound_query(self):
        self.fetch.return_value = atom(ID)
        self.get(ID)
        self.assertEqual(self.save()["status"], "unread")
        self.assertEqual(self.get(ID, cached_only="1")["items"][0]["personal_id"], PID)
        catalog.delete_paper(self.db, PID)
        self.assertIsNone(self.get(ID, cached_only="1")["items"][0]["personal_id"])
        with self.assertRaises(Problem):
            self.get("unseen", cached_only="1")
        self.fetch.assert_called_once()

    def test_stale_save_requires_explicit_restore_even_with_cached_results(self):
        self.fetch.return_value = atom(ID)
        self.get(ID)
        with self.assertRaises(Problem) as missing:
            self.save(restore=True)
        self.assertEqual(missing.exception.code, "expired_result")
        self.assertEqual(catalog.list_papers(self.db), self.before)
        self.assertEqual(self.save()["save_status"], "created")
        catalog.set_paper_status(self.db, PID, "skimmed")
        catalog.set_trashed(self.db, PID, True)
        before = catalog.get_paper(self.db, PID)
        for options in ({}, {"restore":False}):
            with self.assertRaises(Problem) as blocked:
                self.save(**options)
            self.assertEqual((blocked.exception.status, blocked.exception.code), (409, "in_trash"))
        for options in ({"restore":1}, {"restore":"true"}, {"restore":None}, {"restore":True, "enrich":True}):
            with self.assertRaises(Problem) as invalid:
                self.save(**options)
            self.assertEqual(invalid.exception.status, 422)
        self.assertEqual(catalog.get_paper(self.db, PID), before)
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: self.save(restore=True), range(2)))
        self.assertCountEqual([p["save_status"] for p in outcomes], ["restored", "existing"])
        self.assertTrue(all(p["status"] == "skimmed" and not p["is_trashed"] for p in outcomes))
        self.fetch.assert_called_once()

    def test_explicit_save_only_uses_own_fresh_cached_metadata(self):
        self.fetch.return_value = atom(ID)
        page = self.get("photons")
        page["items"][0]["title"] = "tampered"
        with self.assertRaises(Problem):
            self.save(title="tampered")
        with self.assertRaises(Problem):
            self.save("arxiv:2301.12345")
        with self.assertRaises(Problem):
            search.route(self.db.with_name("other.sqlite3"), "POST", [], {}, {"id": PID})
        with patch.object(search, "_CACHE_SECONDS", 0), self.assertRaises(Problem):
            self.save()
        self.assertEqual(catalog.list_papers(self.db), self.before)
        with ThreadPoolExecutor(max_workers=3) as pool:
            rows = list(pool.map(lambda _: self.save(), range(3)))
        self.assertEqual([r["title"] for r in rows], [TITLE] * 3)
        self.assertEqual(len(catalog.list_papers(self.db)), len(self.before) + 1)
        self.assertEqual(self.get("photons")["items"][0]["personal_id"], PID)
        self.assertEqual(self.fetch.call_count, 1)
        with closing(sqlite3.connect(self.db)) as conn:
            source, abstract, authors = conn.execute(
                "SELECT source_url, abstract, authors FROM paper_discovery WHERE paper_id=?", (PID,)
            ).fetchone()
            self.assertEqual((source, abstract), ("https://arxiv.org/abs/" + ID, "Short abstract."))
            self.assertEqual(json.loads(authors), ["Ada Example", "Bo Song"])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM paper_fulltext").fetchone()[0], 0)

    def test_same_title_is_not_identity_and_existing_upload_keeps_status(self):
        local_id = "local:" + "a" * 64
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("INSERT INTO papers (id,short_name,title,year,venue,arxiv_id,status,is_classic)"
                         " VALUES (?, 'Edited', ?, 0, '本地上传', ?, 'skimmed', 0)", (local_id, TITLE, ID + "v4"))
        other = "1502.99992"
        self.fetch.return_value = atom(ID, other)
        a, b = self.get("photons")["items"]
        self.assertEqual(a["personal_id"], local_id)
        self.assertIsNone(b["personal_id"])
        self.assertEqual(self.save(b["id"])["id"], b["id"])
        saved = self.save()
        self.assertEqual((saved["id"], saved["short_name"], saved["status"]),
                         (local_id, "Edited", "skimmed"))
        self.assertEqual(len(catalog.list_papers(self.db)), len(self.before) + 2)

    def test_direct_id_fallback_to_local_or_verified_datacite(self):
        catalog.upsert_paper(self.db, dict(arxiv_id="1706.03762", title="Attention Is All You Need",
                                           short_name="Transformer", year=2017, venue="NeurIPS"))
        self.fetch.side_effect = [TimeoutError(), TimeoutError(), datacite(ID)]
        local = self.get("1706.03762")
        self.assertEqual(local["items"][0]["personal_id"], "arxiv:1706.03762")
        self.assertIn("本地", local["notice"])
        remote = self.get(ID)
        self.assertIn("DataCite", remote["notice"])
        self.assertEqual(remote["items"][0]["authors"], ["Bo Song"])
        self.assertEqual(self.save()["id"], PID)
        self.assertEqual(self.fetch.call_args[0][0].full_url, "https://api.datacite.org/dois/10.48550/arxiv." + ID)

    def test_rate_limit_uses_verified_arxiv_dois_and_respects_retry_after(self):
        self.fetch.side_effect = [
            HTTPError("", 429, "rate", {"Retry-After": "120"}, None),
            datacite_page(ID, ID, "not-an-id", total=11), datacite_page("1502.99992", total=11),
            datacite_page(ID), atom(ID),
        ]
        with patch.object(search.time, "monotonic", return_value=100):
            first = self.get("pat")
            self.assertEqual(search._retry_after, 220)
            self.assertEqual(self.get("pat"), first)
            self.assertEqual(self.fetch.call_count, 2)
            self.assertIn("DataCite", first["notice"])
            self.assertTrue(first["has_more"])
            item, = first["items"]
            self.assertEqual(item["id"], PID)
            self.assertEqual(item["source_url"], "https://arxiv.org/abs/" + ID)
            self.assertEqual(item["abstract_source_url"], "https://api.datacite.org/dois/10.48550/arxiv." + ID)
            url = urlsplit(self.fetch.call_args[0][0].full_url)
            self.assertEqual((url.scheme, url.netloc, url.path), ("https", "api.datacite.org", "/dois"))
            params = parse_qs(url.query)
            self.assertEqual(params["prefix"], ["10.48550"])
            self.assertIn('titles.title:"pat"', params["query"][0])
            self.assertEqual(params["sort"], ["relevance"])
            second = self.get("pat", page=2)
            self.assertFalse(second["has_more"])
            self.assertEqual(parse_qs(urlsplit(self.fetch.call_args[0][0].full_url).query)["page[number]"], ["2"])
            self.get("au:Ada Example", sort="newest")
            params = parse_qs(urlsplit(self.fetch.call_args[0][0].full_url).query)
            self.assertEqual(params["query"], ['creators.name:("Ada" AND "Example")'])
            self.assertEqual(params["sort"], ["-created"])
            self.assertEqual(catalog.list_papers(self.db), self.before)
            self.assertEqual(self.save()["id"], PID)
        with patch.object(search.time, "monotonic", return_value=221):
            self.assertNotIn("notice", self.get("new search"))
            self.assertEqual(self.query()["search_query"], "all:new AND all:search")

    def test_timeout_preserves_title_phrases_and_paging_source(self):
        self.fetch.side_effect = [TimeoutError(), datacite_page(ID, total=12), datacite_page(ID, total=12)]
        self.get('ti:"time series" forecasting')
        self.get('ti:"time series" forecasting', page=2)
        params = parse_qs(urlsplit(self.fetch.call_args[0][0].full_url).query)
        self.assertEqual(params["query"], ['titles.title:"time series" AND titles.title:"forecasting"'])
        self.assertEqual(self.fetch.call_count, 3)

    def test_failed_page_does_not_mix_rankings_or_discard_the_first_page(self):
        self.fetch.side_effect = [atom(ID, total=12), TimeoutError(), atom("1502.99992", total=12)]
        first = self.get("pat")
        with self.assertRaises(Problem):
            self.get("pat", page=2)
        self.assertEqual(self.get("pat", cached_only="1"), first)
        self.assertEqual(self.get("pat", page=2)["items"][0]["arxiv_id"], "1502.99992")
        self.assertEqual(self.query()["start"], "10")

    def test_local_matches_when_both_sources_fail_and_online_recovery(self):
        catalog.upsert_paper(self.db, dict(id="doi:10.48550/arxiv.2211.14730", title="A Time Series",
                                           short_name="PatchTST", year=2023, venue="ICLR"))
        discovery.add_paper(self.db, dict(id="arxiv:1512.03385", arxiv_id="1512.03385", title="ResNet",
                                          year=2015, venue="arXiv", authors=["Kaiming He"]))
        before = catalog.list_papers(self.db)
        self.fetch.side_effect = TimeoutError()
        with patch.object(search.time, "monotonic", return_value=100):
            first = self.get("pat")
            self.assertIn("本地", first["notice"])
            self.assertTrue(any(p["short_name"] == "PatchTST" for p in first["items"]))
            self.assertFalse(any(p["can_enrich"] for p in first["items"]))
            self.assertEqual(self.get("pat", cached_only="1"), first)
            self.assertEqual(self.fetch.call_count, 2)
            self.assertTrue(self.get("au:Kaiming He")["items"])
            self.assertEqual(catalog.list_papers(self.db), before)
        with patch.object(search.time, "monotonic", return_value=135):
            self.fetch.side_effect = [atom(ID)]
            self.assertNotIn("notice", self.get("pat"))
            self.assertEqual(self.query()["search_query"], "all:pat")

    def test_opt_in_enrichment_of_real_batch_pdf_preserves_file_identity_and_status(self):
        with pymupdf.open() as doc:
            doc.new_page().insert_text((60, 60), "arXiv:1502.99991v2 [quant-ph] 19 Feb 2015\nAbstract\nText")
            pdf = doc.tobytes()
        digest = hashlib.sha256(pdf).hexdigest()
        pid = "local:" + digest
        imported = paper_store._attach(self.db, None, digest, pdf, {"kind": "upload", "filename": "batch.pdf"},
                                       lambda *_: None, batch=True)
        self.assertEqual(imported["paper_id"], pid)
        catalog.set_paper_status(self.db, pid, "deep_read")
        before = catalog.get_paper(self.db, pid)
        self.fetch.return_value = atom(ID + "v3")
        result, = self.get(ID)["items"]
        self.assertEqual((result["personal_id"], result["has_fulltext"], result["can_enrich"]), (pid, True, True))
        self.assertEqual(self.save()["id"], pid)
        self.assertEqual(catalog.get_paper(self.db, pid), before)
        self.assertIsNone(before["year"])
        with self.assertRaises(Problem):
            self.save(enrich=1)
        saved = self.save(enrich=True)
        self.assertEqual(set(saved["enriched_fields"]), {"title", "year", "venue", "authors", "abstract"})
        self.assertEqual((saved["id"], saved["short_name"], saved["status"]), (pid, "batch", "deep_read"))
        self.assertEqual((saved["year"], saved["title"], saved["venue"]), (2015, TITLE, "arXiv"))
        self.assertEqual([p["id"] for p in catalog.list_papers(self.db, query=ID)], [pid])
        self.assertEqual([p["id"] for p in discovery.list_all(self.db, query=PID)], [pid])
        self.assertEqual(paper_store.source_pdf(self.db, pid).read_bytes(), pdf)
        self.assertFalse(self.get(ID)["items"][0]["can_enrich"])
        with self.assertRaises(Problem):
            self.save(enrich=True)
        with closing(sqlite3.connect(self.db)) as conn:
            authors, abstract = conn.execute("SELECT authors,abstract FROM paper_discovery WHERE paper_id=?",
                                             (pid,)).fetchone()
            self.assertEqual((json.loads(authors), abstract), (result["authors"], result["abstract"]))
        bibliography.initialize(self.db)
        _, citation = bibliography.route(self.db, "GET", [pid], {})
        self.assertEqual(citation["entry"]["authors"], result["authors"])
        self.assertEqual(citation["sources"]["authors"], "arxiv")
        self.assertEqual(len(catalog.list_papers(self.db)), len(self.before) + 1)

    def test_enrich_does_not_replace_existing_data_or_user_corrections(self):
        bibliography.initialize(self.db)
        pid = "local:" + "b" * 64
        corrections = json.dumps({"authors": ["Edited"], "year": 2018, "title": "Manually edited"})
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("INSERT INTO papers(id,short_name,title,year,venue,arxiv_id,status,is_classic)"
                         " VALUES (?, 'upload', 'upload', 0, '本地上传', ?, 'skimmed', 1)", (pid, ID))
            conn.execute("INSERT INTO bibliography VALUES (?, 'key', ?, 7)", (pid, corrections))
            conn.execute("INSERT INTO paper_discovery(paper_id,abstract) VALUES (?, 'Original abstract')", (pid,))
        self.fetch.return_value = atom(ID)
        self.assertTrue(self.get(ID)["items"][0]["can_enrich"])
        saved = self.save(enrich=True)
        self.assertEqual(saved["enriched_fields"], ["venue"])
        self.assertEqual((saved["title"], saved["year"], saved["is_classic"]), ("upload", None, True))
        self.assertFalse(self.get(ID)["items"][0]["can_enrich"])
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT * FROM bibliography WHERE source_id=?", (pid,)).fetchone(),
                             (pid, "key", corrections, 7))
            self.assertEqual(conn.execute("SELECT abstract,authors FROM paper_discovery WHERE paper_id=?",
                                          (pid,)).fetchone(), ("Original abstract", None))

    def test_enrichment_rechecks_current_matching_id_and_ambiguity(self):
        pid = "local:" + "c" * 64
        bibliography.initialize(self.db)
        self.fetch.return_value = atom(ID, "1706.03762")
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("INSERT INTO papers(id,short_name,title,year,venue,arxiv_id,status,is_classic)"
                         " VALUES (?, 'pdf', ?, 0, '本地上传', ?, 'skimmed', 0)", (pid, TITLE, ID))
        item, other = self.get("photons")["items"]
        self.assertTrue(item["can_enrich"])
        self.assertFalse(other["can_enrich"])
        with self.assertRaises(Problem):
            self.save(other["id"], enrich=True)
        catalog.set_trashed(self.db, pid, True)
        with self.assertRaises(Problem):
            self.save(enrich=True)
        self.assertTrue(catalog.get_paper(self.db, pid)["is_trashed"])
        catalog.set_trashed(self.db, pid, False)
        for stamp in (None, "1502.99992", ID):
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute("UPDATE papers SET arxiv_id=? WHERE id=?", (stamp, pid))
                if stamp == ID:
                    conn.execute("INSERT INTO bibliography VALUES (?, 'k', ?, 1)",
                                 (pid, json.dumps({"arxiv_id": "1502.99992"})))
            self.assertFalse(self.get("photons")["items"][0]["can_enrich"])
            with self.assertRaises(Problem):
                self.save(enrich=True)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("DELETE FROM bibliography WHERE source_id=?", (pid,))
            conn.execute("INSERT INTO papers(id,short_name,title,year,venue,arxiv_id,status,is_classic)"
                         " VALUES ('local:second', 'b', ?, 0, '本地上传', ?, 'to_read', 0)", (TITLE, ID + "v3"))
        self.assertFalse(self.get("photons")["items"][0]["can_enrich"])
        with self.assertRaises(Problem):
            self.save(enrich=True)
        # A CSV record may refer to the same upload using only its registered DOI.
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE papers SET arxiv_id=NULL, doi=? WHERE id='local:second'",
                         ("10.48550/arXiv." + ID,))
        self.assertFalse(self.get("photons")["items"][0]["can_enrich"])
        with self.assertRaises(Problem):
            self.save(enrich=True)
        self.assertIsNone(catalog.get_paper(self.db, pid)["year"])

    def test_bad_requests_upstream_errors_and_mismatched_ids_never_get_saved(self):
        for q, params in [(" ", {}), ("x" * 301, {}), ("https://arxiv.org.example.net/pdf/" + ID, {}),
                          ("arxiv:invalid", {}), ("ti: ", {}), ("abc", {"sort": "abc"}), ("abc", {"page": 0})]:
            with self.subTest(q=q, params=params), self.assertRaises(Problem) as ctx:
                self.get(q, **params)
            self.assertEqual(ctx.exception.status, 422)
        self.fetch.assert_not_called()
        self.fetch.side_effect = [io.BytesIO(b"<html/>"), datacite_page("invalid"),
                                  atom("1502.99992"), datacite("1502.99992"),
                                  HTTPError("", 429, "rate", {}, None), TimeoutError()]
        for q, status in (("photons", 502), (ID, 502), ("spins", 429)):
            with self.assertRaises(Problem) as ctx:
                self.get(q)
            self.assertEqual(ctx.exception.status, status)
        with self.assertRaises(Problem):
            self.save()
        self.assertEqual(catalog.list_papers(self.db), self.before)
