import hashlib
import json
import re
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from backend.library import bibliography, init_catalog, server


class BibliographyTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "test.sqlite"
        host = server.make_server(0, self.db)
        threading.Thread(target=host.serve_forever, daemon=True).start()
        self.addCleanup(host.server_close)
        self.addCleanup(host.shutdown)
        self.base = f"http://127.0.0.1:{host.server_port}"
        self.fetch = build_opener(ProxyHandler({})).open

    def api(self, path, body=None, *, method=None, status=200):
        raw = json.dumps(body).encode() if body is not None else None
        req = Request(self.base + "/api/library/" + path, data=raw,
                      headers={"Content-Type": "application/json"}, method=method)
        try:
            res = self.fetch(req)
        except HTTPError as err:
            res = err
        with res:
            payload = json.load(res)
            self.assertEqual(res.code, status, payload)
            return payload

    def test_real_catalog_versions_manual_changes_and_key_stability(self):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("""INSERT INTO papers (id,short_name,title,venue,year,status,is_classic)
                          VALUES ('local:water', 'Water', 'Coastal water quality', 'Journal', 2025, 'to_read', 0)""")
        path = "bibliography/local%3Awater"
        sparse = self.api(path)
        self.assertFalse(sparse["matches_catalog"])
        self.assertEqual(sparse["entry"]["authors"], [])
        self.assertFalse(sparse["entry"]["doi"])
        self.assertIn("authors", sparse["missing"])
        changes = {"authors": ["A. Author", "B & C"], "title": "A {test} · 50%_A & B", "revision": 0}
        revised = self.api(path, changes, method="PATCH")
        self.assertEqual(revised["sources"]["authors"], "user")
        self.assertNotIn("authors", revised["missing"])
        self.assertEqual(revised["citekey"], sparse["citekey"])
        self.api(path, changes, method="PATCH", status=409)
        bibliography.initialize(self.db)
        self.assertEqual(self.api(path), revised)
        self.assertFalse((init_catalog.get_paper(self.db, sparse["paper_id"]).get("openalex") or {}).get("authors"))
        for data in [{"authors": "Not a list"}, {"year": True}, {"year": 0}, {"type": []},
                     {"citekey": "forced"}, {"title": "a\0b"}, {"doi": "not a DOI"}]:
            self.api(path, data, method="PATCH", status=422)
        self.assertEqual(self.api(path), revised)

    def test_upload_filename_not_used_and_colliding_key_extended(self):
        pid = "local:unnamed"
        digest = hashlib.sha256(pid.encode()).hexdigest()
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("""INSERT INTO papers (id,short_name,title,venue,year,status,is_classic)
                          VALUES (?, 'my file', 'my file', '本地上传', 0, 'to_read', 0)""", (pid,))
            conn.execute("INSERT INTO bibliography (source_id,citekey) VALUES (?,?)",
                         ("other", "ref_" + digest[:12]))
        record = self.api("bibliography/local%3Aunnamed")
        self.assertEqual(record["citekey"], "ref_" + digest[:16])
        self.assertEqual(record["entry"]["title"], "")
        self.assertEqual(record["entry"]["venue"], "")
        self.assertIsNone(record["entry"]["year"])
        self.assertEqual(self.api("drafts"), [])
        self.api("bibliography/local%3Aunknown", status=404)

    def test_static_assets_and_matching_formula_allow_lists(self):
        for path, mime in [("katex/katex.mjs", "text/javascript"), ("katex/katex.min.css", "text/css"),
                           ("katex/fonts/KaTeX_Main-Regular.woff2", "font/woff2"), ("formula.js", "text/javascript")]:
            with self.fetch(self.base + "/" + path) as response:
                self.assertEqual(response.headers.get_content_type(), mime)
                raw = response.read()
                self.assertTrue(raw)
        commands = re.search(r"const commands = new Set\(\x60([^\x60]+)\x60", raw.decode()).group(1)
        self.assertEqual(set(commands.split()), bibliography.MATH_COMMANDS)

    def test_formula_and_citation_validation_preserves_previous_draft(self):
        text = {"kind": "text", "text": "50%_A & B"}
        cite = {"kind": "citation", "paper_id": "local:demo", "citekey": "ref_demo",
                "entry": {"type": "misc", "title": "示例题录"}}
        math = {"kind": "formula", "display": False, "latex": "x_i^2"}
        display = dict(math, display=True, latex=r"\frac{1}{n}\sum_{i=1}^{n}(y_i-\hat{y}_i)^2")
        blocks = [text, cite, text, math, text, display, text]
        draft = self.api("drafts", {"blocks": blocks}, status=201)
        self.assertEqual(draft["blocks"], blocks)
        path = "drafts/" + draft["id"]
        illegal = [r"\input{x}", r"\includegraphics{a}", r"\href{x}{y}", r"\def\x{1}",
                   r"\csname input\endcsname", "^^5cfoo", "$x$", "x%a", "x_{n", "{a}}", "(x+y", "x)",
                   "x"*2049, "{"*33+"x"+"}"*33, r"\pi"*257, "x\n\nx"]
        bad = [dict(math, latex=x) for x in illegal]
        bad.extend([dict(math, display=0), dict(cite, citekey="a}"), dict(cite, entry={"type":"misc"}),
                    dict(cite, entry={"type":"misc", "title":"x", "authors":[None]})])
        for item in bad:
            self.api(path, {"revision":draft["revision"], "blocks":[text,item,text]}, method="PATCH", status=422)
        self.assertEqual(self.api(path), draft)
