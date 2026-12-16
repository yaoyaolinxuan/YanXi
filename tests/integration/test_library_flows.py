"""Exercise the team handoffs through the same HTTP entry point as the workbench."""
import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import ProxyHandler, Request, build_opener

from backend.library import discovery, frontier, paper_store
from backend.library.server import make_server
from backend.shared import jobs


class TeamHandoffTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "workspace.sqlite3"
        self.server = make_server(0, self.db)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.open = build_opener(ProxyHandler({})).open

    def call(self, path, method="GET", data=None, headers=None):
        body = json.dumps(data).encode() if data is not None else None
        request = Request(self.origin + path, data=body, method=method,
                          headers={"Content-Type": "application/json", "Origin": self.origin, **(headers or {})})
        try:
            response = self.open(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            if response.headers.get_content_type() == "text/event-stream":
                return response.status, response.read().decode()
            return response.status, json.load(response)

    def seed(self):
        for work, title, refs in (("W9001", "Rural towns and county archives", ["W9002"]),
                                  ("W9002", "Local history", [])):
            discovery.add_paper(self.db, dict(id="openalex:"+work, openalex_id=work,
                                title=title, year=2025, venue="Example", cited_by_count=3, referenced_works=refs))

    def feed(self):
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        row = frontier._crossref_paper({
            "title":["An oral history of rural towns"], "DOI":"10.1234/test",
            "published":{"date-parts":[[now.year, now.month, now.day]]},
            "author":[{"name":"Example Author"}], "abstract":"We examine county archives."
        }, now)
        frontier._brief([row], {}, generate=False)
        frontier._save(self.db, dict(items=[row], keywords=[], lead_id=row["id"], fetched_at=now.isoformat()))

    def test_graph_tracks_reading_state_and_references(self):
        self.seed()
        url = "/api/library/graph"
        status, graph = self.call(url)
        self.assertEqual(status, 200, graph if status != 200 else None)
        nodes = {paper["id"]: paper for paper in graph["nodes"]}
        self.assertEqual(set(nodes), {paper["id"] for paper in self.call("/api/library/papers")[1]["papers"]})
        source = "openalex:W9001"
        self.assertEqual(nodes[source]["group"], "unread")
        self.assertTrue(nodes[source]["topic"])
        cited = {e["target"] for e in graph["edges"] if e["source"] == source and e["type"] == "cites"}
        self.assertTrue(cited and cited.issubset(nodes))
        self.assertEqual(self.call("/api/library/papers/openalex%3AW9001/status",
                                   "PATCH", {"status": "deep_read"})[0], 200)
        current = next(n for n in self.call(url)[1]["nodes"] if n["id"] == source)
        self.assertEqual(current["group"], "read")
        self.assertEqual(current["topic"], nodes[source]["topic"])

    def test_public_paper_becomes_personal_only_on_explicit_save(self):
        self.feed()
        root = "/api/library/"
        personal = self.call(root + "papers")[1]["papers"]
        all_papers = self.call(root + "papers?scope=all")[1]["papers"]
        public = [p for p in all_papers if p["is_public"]]
        self.assertEqual(len(public), 1)
        self.assertEqual(len(all_papers), len(personal) + len(public))
        self.assertTrue(all(p["status"] is None and not p["has_fulltext"] for p in public))
        self.assertEqual({p["id"] for p in all_papers},
                         {p["id"] for p in self.call(root + "graph?scope=all")[1]["nodes"]})
        self.assertEqual(self.call(root + "papers")[1]["papers"], personal)
        path = root + "recommendations"
        self.assertEqual(self.call(path, "POST", {"id": "made-up-id"})[0], 404)
        row = public[0]
        status, paper = self.call(path, "POST", {"id": row["id"], "title": "not a trusted title"})
        self.assertEqual((status,paper["title"],paper["status"]), (200,row["title"],"to_read"))
        self.call(path,"POST",{"id":row["id"]})
        self.assertEqual(len(self.call(root + "papers")[1]["papers"]), len(personal)+1)
        self.assertEqual(len(self.call(root + "papers?scope=all")[1]["papers"]), len(all_papers))
        self.assertFalse(self.call(root+"papers/"+quote(paper["id"],safe=""))[1]["has_fulltext"])

    def test_frontier_idea_and_reading_list_have_independent_lifetimes(self):
        self.seed()
        self.call("/api/library/papers/openalex%3AW9001/status", "PATCH", {"status":"deep_read"})
        self.feed()
        path = "/api/library/frontier"
        news = self.call(path)[1]
        lead = next(p for p in news["items"] if p["id"] == news["lead_id"])
        self.assertTrue(lead["question"])
        self.assertTrue(lead["matches"])
        self.assertTrue(lead["signal_url"].startswith("https://"))
        self.assertFalse(lead["saved"])
        current = self.call("/api/library/papers")[1]["papers"]
        read = {p["id"] for p in current if p["status"]!="to_read"}
        for item in news["items"]:
            for ref in item["matches"]:
                self.assertIn(ref["id"], read)
                self.assertNotEqual(ref["id"], item["id"])
        ideas = path + "/ideas"
        for _ in range(2):
            self.assertEqual(self.call(ideas, "POST", {"id":lead["id"]}), (200,{"saved":True}))
        self.assertEqual([r["question"] for r in self.call(ideas)[1]["items"]], [lead["question"]])
        self.assertEqual(self.call("/api/library/papers")[1]["papers"], current)
        code,paper = self.call("/api/library/recommendations","POST",{"id":lead["id"],"origin":"frontier"})
        self.assertEqual(code,200)
        self.assertEqual(self.call(ideas)[1]["items"][0]["personal_id"],paper["id"])
        self.assertEqual(self.call(ideas+"/"+quote(lead["id"],safe=""),"DELETE")[0],200)
        self.assertEqual(self.call(ideas)[1]["items"],[])
        self.assertEqual(len(self.call("/api/library/papers")[1]["papers"]),len(current)+1)

    def test_select_method_from_paper_and_reopen_its_original_page(self):
        import pymupdf
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((72,120), "Methods\nWe conducted interviews with forty local residents.")
            pdf.set_toc([[1,"Methods",1]])
            data = pdf.tobytes()
        result = paper_store._attach(self.db, None, hashlib.sha256(data).hexdigest(), data,
                                     paper_store._source("upload", "test.pdf"), lambda *_: None)
        encoded = quote(result["paper_id"], safe="")
        base = "/api/library/papers/" + encoded
        status, discovery = self.call(base + "/component-candidates")
        self.assertEqual(status, 200, discovery)
        self.assertTrue(discovery["candidates"])
        self.assertEqual(self.call(base + "/component-candidates?page=0")[0], 422)
        self.assertEqual(self.call(base + "/component-candidates?page=x")[0], 422)
        first = discovery["candidates"][0]
        self.assertEqual(self.call("/api/library/components"), (200, []))
        path = base + "/components"
        pick = {key:first[key] for key in ("name", "page", "procedure", "excerpt", "tags")}
        pick["document_id"] = discovery["document_id"]
        bad = dict(pick, excerpt="This invented sentence does not occur in the document.")
        self.assertGreaterEqual(self.call(path, "POST", bad)[0], 400)
        status, card = self.call(path, "POST", pick)
        self.assertEqual(status, 201, card)
        self.assertEqual(self.call(path, "POST", pick), (200, card))
        self.assertEqual(card["provenance"], "reading")
        self.assertFalse(card["is_new"])
        ref = card["source_refs"][0]
        self.assertIn("paper=" + encoded, ref["reader_url"])
        self.assertIn("page=" + str(first["page"]), ref["reader_url"])
        self.assertTrue(ref["excerpt"])
        self.assertEqual(self.call("/api/library/components/" + card["id"])[1], card)
        self.assertEqual(self.call("/api/library/components")[1], [card])
        endpoint = "/api/library/components/" + card["id"]
        self.assertEqual(self.call(endpoint, "PATCH", {"name":"访谈整理"})[1]["name"], "访谈整理")
        self.assertEqual(self.call(endpoint, "DELETE")[0], 200)
        self.assertEqual(self.call(endpoint)[0], 404)

    def test_registered_reading_block_collect_tag_reopen_delete(self):
        self.seed()
        pid = "openalex:W9001"
        block = {"paper_id": pid, "block_id": "p2-b1"}
        with closing(sqlite3.connect(self.db)) as con, con:
            con.execute("""INSERT INTO blocks(paper_id,id,page,bbox,kind,en,zh)
                           VALUES (?, 'p2-b1', 2, '[1,2,3,4]', 'paragraph', 'Example', '联调段落')""", (pid,))
        preview = self.call("/api/library/material-preview", "POST", block)[1]
        self.assertEqual(preview["template"]["excerpt"], "联调段落")
        url = "/api/library/materials"
        self.assertEqual(self.call(url), (200, []))
        status, card = self.call(url, "POST", block)
        self.assertEqual(status, 201)
        self.assertEqual(self.call(url, "POST", block), (200, card))
        self.assertEqual(card["type"], "source_clip")
        self.assertIn("openalex%3AW9001&block=p2-b1", card["reader_url"])
        endpoint = url + "/" + card["id"]
        self.assertEqual(self.call(endpoint, "PATCH", {"tags":["联调"], "note":"可复用"})[0], 200)
        self.assertEqual(self.call(url + "?" + urlencode({"tag":"联调"}))[1][0]["id"], card["id"])
        self.assertEqual(self.call("/api/library/material-tags"), (200, ["联调"]))
        self.assertEqual(self.call("/api/library/papers/" + pid + "/blocks/p2-b1")[1]["zh"], "联调段落")
        self.assertEqual(self.call(endpoint, "DELETE")[0], 200)
        self.assertEqual(self.call(endpoint)[0], 404)
        self.assertEqual(self.call(url + "?" + urlencode({"tag":"联调"})), (200, []))

    def test_terminal_sse_replay_through_same_origin(self):
        task = jobs.enqueue(self.db, "demo.count", {"total":2})

        def count(payload, report_progress):
            report_progress(50, "half")
            return payload["total"]

        jobs.work_one(self.db, {"demo.count":count})
        endpoint = "/api/tasks/" + task["id"]
        self.assertEqual(self.call(endpoint)[1]["result"], 2)
        status, stream = self.call(endpoint+"/events")
        self.assertEqual(status, 200)
        frames = stream.strip().split("\n\n")
        self.assertEqual([f.splitlines()[1] for f in frames],
                         ["event: queued","event: running","event: progress","event: succeeded"])
        prior_id = frames[-2].splitlines()[0].split()[-1]
        self.assertEqual(self.call(endpoint+"/events", headers={"Last-Event-ID":prior_id})[1].strip(), frames[-1])
        self.assertEqual(self.call(endpoint+"/events?after=-1")[0], 422)
        self.assertEqual(self.call("/api/tasks/nonexistent/events")[0], 404)
