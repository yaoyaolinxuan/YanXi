import hashlib
import tempfile
import unittest
from pathlib import Path

import fitz

from backend.library import init_catalog, materials, paper_store


class OriginalPagesTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "library.db"
        materials.initialize(self.db)
        paper_store.initialize(self.db)
        with fitz.open() as pdf:
            pdf.new_page().insert_text((50, 100), "Introduction\nCommunity gardens support biodiversity.")
            pdf.new_page().insert_text((50, 100), "Findings\nWe observed ten species.")
            pdf.set_toc([[1, "Introduction", 1], [1, "Findings", 2]])
            self.data = pdf.tobytes()
        self.sha = hashlib.sha256(self.data).hexdigest()
        self.pid = paper_store._attach(self.db, None, self.sha, self.data,
                                       paper_store._source("upload", "report.pdf"), lambda *_: None)["paper_id"]

    def test_original_and_page_urls_are_content_addressed(self):
        document = paper_store.fulltext(self.db, self.pid)
        self.assertEqual(document["pdf_sha256"], self.sha)
        self.assertEqual(document["page_count"], 2)
        self.assertEqual(paper_store.source_pdf(self.db, self.pid).read_bytes(), self.data)
        for number, page in enumerate(document["pages"], 1):
            self.assertEqual(page["source_url"], f"/api/library/documents/{self.sha}/paper.pdf#page={number}")
            self.assertEqual(page["image_url"], f"/api/library/documents/{self.sha}/pages/{number}.webp")
            self.assertEqual(paper_store.document_file(self.db, self.sha, number).read_bytes()[8:12], b"WEBP")
            self.assertEqual(document["sections"][number - 1]["source_url"], page["source_url"])

    def test_invalid_locators_do_not_return_another_page(self):
        for number in (0, -1, True, 3, "1"):
            with self.assertRaises(init_catalog.CatalogProblem):
                paper_store.document_file(self.db, self.sha, number)
        for token in ("../", "x" * 64, "0" * 64):
            with self.assertRaises(init_catalog.CatalogProblem):
                paper_store.document_file(self.db, token)

    def test_material_points_to_the_selected_original(self):
        _, clip = materials.collect(self.db, {"paper_id": self.pid, "block_id": "page-2"})
        self.assertIn("ten species", clip["template"]["original"])
        self.assertEqual(clip["source_url"], f"/api/library/documents/{self.sha}/paper.pdf#page=2")
        self.assertIn("page=2", clip["reader_url"])


if __name__ == "__main__":
    unittest.main()
