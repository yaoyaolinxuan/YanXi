"""Deterministic index responses. No personal data, network, credentials or PDFs."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from backend.library import frontier
from scripts import refresh_frontier


def sample_paper():
    now = datetime.now(timezone.utc)
    row = frontier._crossref_paper({
        "title":["An oral history of rural towns"], "DOI":"10.1234/Example",
        "published":{"date-parts":[[now.year, now.month, now.day]]},
        "author":[{"name":"Example Author"}], "container-title":["Example Journal"],
        "abstract":"<jats:p>How did towns grow? We examine public archives.</jats:p>"
    }, now)
    frontier._brief([row], {}, generate=False)
    return row


class FrontierTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "catalog.sqlite3"
        self.today = datetime.now(timezone.utc)
        self.row = sample_paper()
        self.profile = {"keywords": [], "venues": []}
        for context in [patch.dict(os.environ, {"YANXI_BRIEF_URL": ""}),
                        patch.object(frontier, "get_profile", return_value=self.profile)]:
            context.start()
            self.addCleanup(context.stop)

    def test_fresh_workspace_is_empty_and_offline(self):
        with patch.object(frontier, "urlopen", side_effect=AssertionError("network")):
            self.assertEqual(frontier.get_feed(self.db)["items"], [])
            self.assertIsNone(frontier.find_record(self.db, "unknown"))
        self.assertFalse(self.db.exists())

    def test_openalex_requires_neither_arxiv_nor_minimum_citations(self):
        row = {
            "id": "https://openalex.org/W1234",
            "title": "Histories of art and culture",
            "publication_date": self.today.date().isoformat(),
            "cited_by_count": 0,
            "primary_topic": {"field": {"display_name": "Arts and Humanities"}},
            "primary_location": {"source": {"display_name": "Journal"}},
            "authorships": [{"author": {"display_name": "Someone"}}],
            "referenced_works": ["https://openalex.org/W5678", "unknown"],
            "abstract_inverted_index": {"paper": [1], "test":[0]},
        }
        with patch.object(frontier, "_json", return_value={"results":[row]}) as request:
            entry, = frontier._fetch(frontier.OA, self.today, ["art","culture"])
            params = parse_qs(urlsplit(request.call_args.args[0]).query)
        self.assertEqual(params["search"], ['"art" OR "culture"'])
        self.assertEqual(entry["abstract"], "test paper")
        self.assertEqual(entry["referenced_works"], ["https://openalex.org/W5678"])
        self.assertEqual(entry["id"], "openalex:W1234")
        self.assertIsNone(entry["arxiv_id"])
        self.assertEqual(entry["cited_by_count"], 0)

    def test_arxiv_query_is_user_supplied_and_excludes_stale_entries(self):
        def entry(aid, days):
            published = (self.today - timedelta(days=days)).date().isoformat()
            return f"""<entry><id>http://arxiv.org/abs/{aid}</id>
                <title>Archaeology and pottery</title><published>{published}</published>
                <author><name>Example Author</name></author><summary>Pottery history</summary></entry>"""
        xml = '<feed xmlns="http://www.w3.org/2005/Atom">' + entry("2601.00321v1",1) + entry("2601.99999",91) + "</feed>"
        with patch.object(frontier, "urlopen", return_value=BytesIO(xml.encode())) as request:
            items = frontier._fetch(frontier.PREPRINT, self.today, ["pottery"])
            query = parse_qs(urlsplit(request.call_args.args[0]).query)
        self.assertEqual(query["search_query"], ['all:"pottery"'])
        self.assertEqual([r["id"] for r in items], ["arxiv:2601.00321"])

    def test_crossref_doi_save_overlay_and_local_topic_matching(self):
        from backend.library import init_catalog, discovery, insights
        init_catalog.init_catalog(self.db)
        insights.initialize(self.db)
        self.assertEqual(self.row["id"], "doi:10.1234/example")
        self.assertNotIn("<", self.row["abstract"])
        with patch.object(frontier, "_fetch", side_effect=lambda name,now,terms: [self.row] if name==frontier.CROSSREF else []):
            status, feed = insights.route(self.db, "POST", ["refresh"], {"keywords":["oral history"]})
        self.assertEqual(status, 200)
        self.assertEqual(feed["items"][0]["topic"], "oral history")
        visible, = discovery.list_all(self.db)
        self.assertTrue(visible["is_public"])
        self.assertEqual(init_catalog.list_papers(self.db), [])
        saved = discovery.add_paper(self.db, insights.resolve(self.db, self.row["id"], "frontier"))
        self.assertEqual(saved["id"], self.row["id"])
        self.assertFalse(discovery.list_all(self.db)[0]["is_public"])
        with patch.object(insights, "get_profile", return_value={"keywords":[],"glossary":{"towns":"城镇"}}):
            pairs, = insights._rank([dict(self.row,id="new")],[dict(id="local",title="城镇",short_name="旧论文",
                               status="deep_read",topic="地方志")], {})
            self.assertIn("towns ↔ 城镇", pairs[0]["proof"])

    def test_queries_are_isolated_and_old_records_remain_addressable(self):
        with patch.object(frontier, "_fetch", return_value=[self.row]) as fetch:
            feed = frontier.get_feed(self.db, refresh=True)
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(len(feed["items"]), 1)
            self.assertEqual(frontier.get_feed(self.db, refresh=True)["refresh_status"], "cached")
            other = frontier.get_feed(self.db, refresh=True, keywords=["new query"])
            self.assertEqual(other["items"], [])
            self.assertEqual(other["refresh_status"], "empty")
            self.assertEqual(fetch.call_count, 5)
        self.assertEqual(frontier.find_record(self.db, self.row["id"]), self.row)

    def test_busy_and_failed_refresh_leave_cached_edition_intact(self):
        prior = dict(frontier.get_feed(self.db), items=[self.row], fetched_at=(self.today - timedelta(days=1)).isoformat())
        frontier._save(self.db, prior)
        with frontier.LOCK, patch.object(frontier, "_fetch") as fetch:
            self.assertEqual(frontier.get_feed(self.db, refresh=True)["refresh_status"], "busy")
            fetch.assert_not_called()
        with patch.object(frontier, "_fetch", side_effect=TimeoutError), self.assertLogs(level="WARNING"):
            failed = frontier.get_feed(self.db, refresh=True)
        self.assertEqual(failed["refresh_status"], "failed")
        self.assertEqual(failed["items"], prior["items"])
        self.assertEqual(frontier.get_feed(self.db)["fetched_at"], prior["fetched_at"])

    def test_schedule_refreshes_existing_workspace_when_closed_without_models(self):
        workspace = self.db.parent
        db = workspace / "data" / "research.sqlite3"
        db.parent.mkdir()
        with self.assertRaises(FileNotFoundError):
            refresh_frontier.refresh(workspace, 8770)
        frontier._save(db, dict(frontier.get_feed(db), fetched_at=(self.today - timedelta(days=8)).isoformat()))
        with (patch.object(refresh_frontier, "request", side_effect=ConnectionRefusedError),
              patch.object(frontier, "_fetch", return_value=[self.row]),
              patch.object(frontier, "_model_briefs") as model):
            result = refresh_frontier.refresh(workspace, 8770)
            self.assertEqual(result["status"], "updated")
            self.assertEqual(result["total"], 1)
            self.assertEqual(frontier.get_feed(db)["fetched_at"], result["fetched_at"])
            model.assert_not_called()
        with patch.object(refresh_frontier, "request", return_value={"items": [], "fetched_at": None}) as request:
            with self.assertRaises(RuntimeError):
                refresh_frontier.refresh(workspace, 8770)
            request.assert_called_once_with(8770, "")

    def test_updated_abstract_invalidates_cached_brief_and_does_not_invent_translation(self):
        prior = self.row
        changed = dict(prior, abstract="What is missing? We report an updated result.")
        with patch.object(frontier, "_model_briefs", side_effect=TimeoutError()), self.assertLogs(
            level="WARNING"
        ):
            frontier._brief([changed], {prior["id"]: prior})
        self.assertEqual(changed["problem"], "What is missing?")
        self.assertEqual(changed["contribution"], "We report an updated result.")
        self.assertEqual(changed["brief_source"], "自动摘录")
        self.assertEqual(changed["signal_url"], prior["signal_url"])

    def test_opt_in_summary_only_sends_public_fields_and_cannot_override_source(self):
        row = self.row
        model_row = {field: "模拟导读" for field in frontier.BRIEF_FIELDS}
        model_row.update(id=row["id"], source_url="https://invalid.example/")
        reply = json.dumps({"items": [model_row]})
        env = {
            "YANXI_BRIEF_URL": "https://example.com/chat/completions",
            "YANXI_BRIEF_MODEL": "example",
            "YANXI_BRIEF_KEY": "dummy",
        }
        with patch.object(
            frontier, "_json", return_value={"choices": [{"message": {"content": reply}}]}
        ) as request:
            self.assertEqual(frontier._model_briefs([row]), {})
            request.assert_not_called()
            with patch.dict(os.environ, env):
                frontier._brief([row], {})
        self.assertEqual(row["brief_source"], "模型导读")
        self.assertEqual(row["headline"], "模拟导读")
        self.assertNotEqual(row["source_url"], model_row["source_url"])
        messages = json.loads(request.call_args.args[0].data)["messages"]
        self.assertEqual(set(json.loads(messages[-1]["content"])[0]), {"id", "title", "abstract"})


if __name__ == "__main__":
    unittest.main()
