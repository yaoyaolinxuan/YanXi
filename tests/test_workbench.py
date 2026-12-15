import json
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


urlopen = build_opener(ProxyHandler({})).open


class WorkbenchTest(unittest.TestCase):
    def setUp(self):
        from backend.library.server import make_server
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "library.db"
        self.server = make_server(0, self.db)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def api(self, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = Request(self.base + path, data=data, headers={"Content-Type": "application/json"})
        with urlopen(req) as response:
            return response.status, json.load(response)

    def wait_task(self, task_id, status="succeeded"):
        for _ in range(200):
            state = self.api("/api/tasks/" + task_id)[1]
            if state["status"] in ("failed", "succeeded"):
                self.assertEqual(state["status"], status, state.get("error"))
                return state
            time.sleep(.05)
        self.fail("The background job did not finish")

    def test_launcher_reuses_live_workbench_and_all_browser_modules_are_served(self):
        import re
        from backend.library import server
        with patch.object(server.webbrowser, "open") as open_browser, patch.object(server, "make_server") as create:
            server.launch(self.server.server_port, open_browser=True)
            create.assert_not_called()
            open_browser.assert_called_once_with(self.base + "/")
        with urlopen(self.base + "/") as response:
            page = response.read().decode("utf-8")
        pending = set(re.findall(r'(?:href|src)="(/[^"]+\.(?:css|js)(?:\?[^"]*)?)"', page))
        visited = set()
        while pending:
            name = pending.pop()
            with urlopen(self.base + name) as response:
                self.assertIn(response.headers.get_content_type(), ("text/css", "text/javascript"))
                content = response.read().decode("utf-8")
            visited.add(name)
            for specifier in re.findall(r'from\s+["\'](\.?/[^"\']+\.js(?:\?[^"\']*)?)["\']', content):
                dependency = urljoin(name, specifier)
                if dependency not in visited:
                    pending.add(dependency)
        paths = {urlsplit(url).path for url in visited}
        for module in ("/reading-components.js", "/frontier.js", "/reading/research.js",
                       "/reading/research-data.js", "/reading/research-topics.js", "/reading/research.css"):
            self.assertIn(module, paths)

    def test_imported_paper_templates_keep_their_own_steps_and_sources(self):
        import fitz
        with fitz.open() as pdf:
            headings = ["1 Introduction", "2 Sensor calibration", "3 Field evaluation", "References"]
            for i, heading in enumerate(headings):
                page = pdf.new_page()
                page.insert_text((70, 90), heading, fontsize=15)
                if i == 0:
                    page.insert_text((70, 140), "Coastal sensors measure the salt content of the water.")
                    page.insert_text((70, 180), "However, existing sensors drift during long deployments.")
                    page.insert_text((70, 220), "We introduce a calibration procedure based on paired readings.")
                else:
                    page.insert_text((70, 140), "We record the sensor response in the field.")
            pdf.set_toc([[1, title, i + 1] for i, title in enumerate(headings)])
            body = pdf.tobytes()
        upload = Request(self.base + "/api/library/import?filename=Coastal.pdf", data=body,
                         headers={"Content-Type": "application/pdf"})
        with urlopen(upload) as response:
            paper = self.wait_task(json.load(response)["task_id"])["result"]["paper_id"]
        manifest = self.api("/api/library/papers/" + paper + "/fulltext")[1]
        self.assertEqual(self.api("/api/library/materials")[1], [])
        saved_ids = set()
        for kind in ("paper_outline", "outline"):
            request = {"paper_id":paper, "type":kind}
            _, view = self.api("/api/library/material-preview", request)
            steps = view["template"]["steps"]
            self.assertEqual(len(steps), len(view["sources"]))
            if kind == "paper_outline":
                self.assertEqual([step["source_heading"] for step in steps],
                                 ["Introduction", "Sensor calibration", "Field evaluation"])
            else:
                self.assertIn("sensors", " ".join(s["excerpt"] for s in view["sources"]).lower())
            for source in view["sources"]:
                self.assertEqual(paper, source["paper_id"])
                self.assertIn(urlencode({"paper":paper}), source["reader_url"])
                self.assertEqual(source["source_url"], manifest["pdf_url"] + "#page=" + str(source["page"]))
            self.assertFalse(self.api("/api/library/materials?type=" + kind)[1])
            with self.assertRaises(HTTPError) as stale:
                self.api("/api/library/materials", dict(request, source_block_ids=["an-old-selection"]))
            self.assertEqual(stale.exception.code, 409)
            request.update(block_id=view["block_id"], source_block_ids=view["source_block_ids"])
            status, card = self.api("/api/library/materials", request)
            self.assertEqual((status, card["template"], card["sources"]), (201, view["template"], view["sources"]))
            self.assertEqual(self.api("/api/library/materials", request), (200, card))
            self.assertEqual(self.api("/api/library/materials/" + card["id"])[1], card)
            saved_ids.add(card["id"])
        self.assertEqual(len(saved_ids), 2)

    def upload_diagram(self):
        import fitz
        from backend.library import figure_extraction
        with fitz.open() as pdf:
            for number in range(1, 3):
                page = pdf.new_page()
                page.insert_text((55, 55), "A local document")
                page.draw_rect(fitz.Rect(70,100,260,210),color=(0,0,0),fill=(0.8,0.9,1))
                page.insert_text((80,150), "Editable label")
                page.insert_text((70,232), f"Figure {number}: A test diagram.")
            body = pdf.tobytes()
        upload = Request(self.base+"/api/library/import?filename=local-diagram.pdf",data=body,
                         headers={"Content-Type":"application/pdf"})
        with urlopen(upload) as response:
            self.assertEqual(response.status, 202)
            task_id = json.load(response)["task_id"]
        pid = self.wait_task(task_id)["result"]["paper_id"]
        return pid

    def test_upload_scan_crop_collect_and_reopen_figure(self):
        from backend.library import figure_extraction
        pid = self.upload_diagram()
        base = "/api/library/papers/" + pid
        self.assertTrue(self.api(base)[1]["has_fulltext"])
        self.assertEqual(self.api(base+"/fulltext")[1]["page_count"],2)
        figures = base+"/figures"
        self.assertFalse(self.api(figures)[1]["ready"])
        self.wait_task(self.api(figures,{})[1]["task_id"])
        index = self.api(figures)[1]
        self.assertTrue(index["ready"])
        first, second = index["figures"]
        self.assertEqual([(figure["page"], figure["status"]) for figure in index["figures"]],
                         [(1,"available"), (2,"available")])
        for figure in (first, second):
            self.assertNotIn("image_url",figure)
            self.assertNotIn("svg_url",figure)
        assets = self.db.parent / "paper-figures"
        self.assertEqual(list(assets.rglob("*.png")) + list(assets.rglob("*.svg")), [])

        endpoint = figures + "/" + first["id"] + "/extract"
        release = threading.Event()
        extract = figure_extraction.extract_selected_figure

        def blocked_extract(*args, **kwargs):
            if not release.wait(5):
                raise RuntimeError("The test did not release the extraction")
            return extract(*args, **kwargs)

        with patch.object(figure_extraction,"extract_selected_figure",side_effect=blocked_extract) as worker:
            try:
                with urlopen(Request(self.base + endpoint, method="POST")) as response:
                    self.assertEqual(response.status,202)
                    selected_task = json.load(response)["task_id"]
                self.assertEqual(self.api(endpoint,{}),(202,{"task_id":selected_task}))
                pending = self.api(figures)[1]["figures"]
                self.assertEqual((pending[0]["status"], pending[0]["task_id"]),("extracting",selected_task))
                self.assertEqual(pending[1],second)
            finally:
                release.set()
            extracted = self.wait_task(selected_task)["result"]["figure"]
            self.assertEqual(extracted["status"],"ready")
            self.assertEqual(self.api(endpoint,{}),(200,{"figure":extracted,"cached":True}))
            worker.assert_called_once()
        self.assertEqual(self.api(figures)[1]["figures"],[extracted,second])
        self.assertEqual(len(list(assets.rglob("*.png"))),1)
        self.assertEqual(len(list(assets.rglob("*.svg"))),1)
        with urlopen(self.base + extracted["image_url"]) as response:
            self.assertEqual(response.read(4),b"\x89PNG")

        second_endpoint = figures + "/" + second["id"] + "/extract"
        with patch.object(figure_extraction,"extract_selected_figure",side_effect=ValueError("Render failed")):
            failed_id = self.api(second_endpoint,{})[1]["task_id"]
            self.wait_task(failed_id, "failed")
        retry_state = self.api(figures)[1]["figures"][1]
        self.assertEqual((retry_state["status"],retry_state["error"]),("error","Render failed"))
        self.assertNotIn("svg_url",retry_state)
        retried_id = self.api(second_endpoint,{})[1]["task_id"]
        self.assertNotEqual(retried_id,failed_id)
        self.assertEqual(self.wait_task(retried_id)["result"]["figure"]["status"],"ready")

        status, manual = self.api(figures+"/crop", {"page":1, "bbox":[.10,.10,.47,.27]})
        self.assertEqual(status,201)
        self.assertEqual(manual["mode"],"manual")
        request = {"type":"figure_layout","paper_id":pid,"block_id":manual["id"]}
        status, card = self.api("/api/library/materials",request)
        self.assertEqual(status,201)
        self.assertEqual(self.api("/api/library/materials",request), (200,card))
        self.assertEqual(card["template"]["svg_url"],manual["svg_url"])
        self.assertEqual(card["reader_url"],manual["reader_url"])
        with urlopen(self.base + manual["svg_url"]) as response:
            self.assertEqual(response.headers.get_content_type(),"image/svg+xml")
            self.assertIn(b"data-edit-id",response.read())
        self.assertEqual(self.api("/api/library/materials/"+card["id"])[1],card)

    def test_legacy_saved_figure_remains_reachable_after_candidate_index_upgrade(self):
        from backend.library import figure_extraction, figure_library, paper_store
        from backend.library.pdf_runtime import PDF_LOCK
        from backend.shared import jobs

        paper_id = self.upload_diagram()
        doc = paper_store.fulltext(self.db, paper_id)["document_id"]
        original = paper_store.source_pdf(self.db, paper_id)
        folder = self.db.parent / "paper-figures" / doc
        with PDF_LOCK, patch.object(figure_extraction, "VERSION", 3):
            previous = figure_extraction.discover_figures(original)["figures"][0]
            legacy = figure_extraction.extract_selected_figure(original, folder, previous)
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.executescript("""
                DROP TABLE figure_scans;
                CREATE TABLE figure_scans(document_id TEXT PRIMARY KEY,task_id TEXT,ready INTEGER NOT NULL);
            """)
            connection.execute("INSERT INTO figure_scans VALUES (?,NULL,1)",(doc,))
            connection.execute("INSERT INTO document_figures VALUES (?,?,?,?)",
                               (doc,legacy["id"],legacy["page"],json.dumps(legacy)))
        figure_library.initialize(self.db)
        status, card = self.api("/api/library/materials", {"type":"figure_layout", "paper_id":paper_id,
                                                           "block_id":legacy["id"]})
        self.assertEqual(status,201)
        figures = "/api/library/papers/" + paper_id + "/figures"
        self.assertFalse(self.api(figures)[1]["ready"])
        queued = jobs.enqueue(self.db, "library.extract_figures", {"paper_id":paper_id,"document_id":doc})
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute("UPDATE figure_scans SET task_id=? WHERE document_id=?",(queued["id"],doc))
        figure_library.initialize(self.db)
        self.wait_task(queued["id"])
        discovery = self.api(figures)[1]
        self.assertTrue(discovery["ready"])
        self.assertTrue(discovery["figures"])
        self.assertTrue(all(item["status"] == "available" for item in discovery["figures"]))
        self.assertEqual(len(list(folder.glob("*.svg"))),1)
        old = self.api(figures + "?" + urlencode({"figure_id":legacy["id"]}))[1]["figures"]
        ready, = [item for item in old if item["status"] == "ready"]
        self.assertEqual(ready["id"],legacy["id"])
        self.assertEqual(ready["reader_url"],card["reader_url"])
        with urlopen(self.base + card["template"]["svg_url"]) as response:
            self.assertIn(b"data-edit-id", response.read())
