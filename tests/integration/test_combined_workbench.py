"""Offline checks through the same entry point as the desktop launcher."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import quote

from fastapi.testclient import TestClient
import pymupdf

from backend.workbench import create_app


class LauncherTest(unittest.TestCase):
    def test_second_launcher_cannot_recover_live_jobs_on_another_port(self):
        from backend import workbench
        from backend.library import server

        with TemporaryDirectory() as folder:
            db = Path(folder) / "workbench.sqlite3"
            with patch.object(server, "DB", db), patch.object(server, "make_server") as make, \
                    patch.object(workbench, "create_app") as create:
                with server.workspace_lock(db):
                    with self.assertRaisesRegex(SystemExit, "正在使用"):
                        workbench.launch(0)
                    with self.assertRaisesRegex(SystemExit, "正在使用"):
                        server.launch(0)
                    make.assert_not_called()
                    create.assert_not_called()
                    with server.workspace_lock(Path(folder) / "other.sqlite3"):
                        self.assertFalse(db.exists())
                with server.workspace_lock(db):
                    self.assertFalse(db.exists())


class Workbench(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.db = Path(folder) / "research.sqlite3"
        self.client = self.enterContext(TestClient(create_app(self.db)))

    def test_embedded_reader_revalidates_document_and_assets(self):
        for path in ("?embed=1", "reading.js", "minimap.js", "minimap.css",
                     "research.js", "research.css", "research-data.js", "research-topics.js"):
            with self.subTest(path=path):
                response = self.client.get("/reading/" + path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["cache-control"], "no-cache")
                cached = self.client.get("/reading/" + path, headers={"If-None-Match": response.headers["etag"]})
                self.assertEqual(cached.status_code, 304)
                self.assertEqual(cached.headers["cache-control"], "no-cache")

    def test_navigation_and_shared_status(self):
        client = self.client
        self.assertIn("研析", client.get("/").text)
        health = client.get("/api/reading/health").json()
        self.assertTrue(health["connected"])
        self.assertEqual(client.get(health["page_url"]).status_code, 200)
        for path in ("/api/lab/health", "/lab/", "/data/research.sqlite3"):
            self.assertEqual(client.get(path).status_code, 404)
        self.assertEqual(client.get("/api/library/papers").json()["papers"], [])
        self.assertEqual(client.get("/api/library/components").json(), [])
        self.assertEqual(client.get("/api/reading/papers").json(), [])
        # Experiments use the existing research-data workspace, never a separate lab server.
        html = client.get("/").text
        self.assertIn('href="#experiments">实验台</a>', html)
        self.assertIn('href="#overview"', html)
        self.assertNotIn('href="/lab/', html)
        for path in ("/overview.js", "/overview.css"):
            self.assertEqual(client.get(path).status_code, 200)
        self.assertEqual(client.get("/api/library/overview").json()["counts"]["papers"], 0)

    def test_pdf_import_and_task_stream(self):
        with pymupdf.open() as doc:
            doc.new_page().insert_text((50, 100), "Offline paper for the shared catalog.")
            data = doc.tobytes()
        client = self.client
        task = client.post("/api/library/import?filename=team.pdf", content=data,
                           headers={"Content-Type": "application/pdf"})
        self.assertTrue(task.is_success, task.text)
        url = "/api/tasks/" + task.json()["id"]
        stream = client.get(url + "/events")
        self.assertIn("event: succeeded", stream.text)
        pid = client.get(url).json()["result"]["paper_id"]
        self.assertIn(pid, [p["id"] for p in client.get("/api/reading/papers").json()])

        library = f"/api/library/papers/{quote(pid)}"
        reading = f"/api/reading/papers/{quote(pid)}"
        self.assertTrue(client.patch(library + "/status", json={"status": "deep_read"}).is_success)
        self.assertEqual(client.get(reading).json()["paper"]["status"], "deep_read")
        self.assertTrue(client.post(reading + "/status", json={"status": "reread"}).is_success)
        self.assertEqual(client.get(library).json()["status"], "reread")
        clip = {"type":"source_clip", "paper_id":pid, "block_id":"page-1"}
        material = client.post("/api/library/materials",json=clip)
        self.assertEqual(material.status_code,201)
        self.assertIn("Offline paper",material.json()["template"]["original"])
        self.assertEqual(client.post("/api/library/materials",json=clip).status_code,200)
        self.assertEqual(client.get("/api/library/materials").json(),[material.json()])
