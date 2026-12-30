import hashlib
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import fitz

from backend.library import components, init_catalog, materials, paper_store
from backend.shared import workspace


class ComponentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "research.sqlite3"
        materials.initialize(self.db)
        workspace.initialize(self.db)
        components.initialize(self.db)

        paper_store.initialize(self.db)
        self.pid = "doi:10.1234/example"
        init_catalog.upsert_paper(self.db, dict(id=self.pid, title="A garden study", year=2025,
                                                short_name="Gardens", venue="Journal"))
        self.card = dict(id="garden-survey", name="使用体验", canonical="半结构化访谈", paper_id=self.pid,
                         tags=["资料采集", "社区研究"], procedure="对周边居民进行访谈。")

    def test_empty_library_and_custom_labels(self):
        self.assertEqual(components.search(self.db), [])
        with patch.object(components, "get_profile", return_value={"component_tags": ["社区研究"]}):
            self.assertIn("社区研究", components.tags())
            self.assertIn("资料采集", components.tags())
            self.assertIn("激活函数", components.tags())
            self.assertIn("正则化", components.tags())
            status, card = components.save(self.db, self.card)
        self.assertEqual(status, 201)
        self.assertEqual(card["paper_url"], "https://doi.org/10.1234/example")
        self.assertEqual(components.save(self.db, self.card), (200, card))
        self.assertEqual(components.search(self.db, query="garden 访谈", tag="社区研究"), [card])
        self.assertEqual(components.search(self.db, tag="研究设计"), [])

    def test_attach_registered_block_and_preserve_on_restart(self):
        components.save(self.db, self.card)
        block_id = "reading-" + "a" * 64 + "-p3-b2"
        with closing(sqlite3.connect(self.db)) as con, con:
            con.execute("INSERT INTO blocks(paper_id,id,page,bbox,kind,en) VALUES (?,?,?,?,?,?)",
                        (self.pid, block_id, 3, "[0,0,100,100]", "text", "Original text"))
        updated = components.update(self.db, self.card["id"], {"sources": [block_id]})
        ref, = updated["source_refs"]
        self.assertEqual(ref["page"], 3)
        self.assertEqual(ref["excerpt"], "Original text")
        self.assertEqual(parse_qs(urlsplit(ref["reader_url"]).fragment.partition("?")[2]),
                         {"paper": [self.pid], "block": [block_id]})
        components.initialize(self.db)
        self.assertEqual(components.get(self.db, updated["id"]), updated)

    def test_invalid_component_patch_preserves_the_previous_row(self):
        cid = self.card["id"]
        _, before = components.save(self.db, self.card)
        cases = [({"tags": ["  "]}, "invalid_tags"), ({"tags": {}}, "invalid_tags"),
                 ({"sources": ["p9-b1"]}, "block_not_found"), ({"name": "  "}, "invalid_component"),
                 ({"paper_id": "doi:10.1234/unknown"}, "paper_not_found")]
        for payload, code in cases:
            with self.subTest(payload=payload):
                with self.assertRaises(materials.Problem) as problem:
                    components.update(self.db, cid, payload)
                self.assertEqual(problem.exception.code, code)
                self.assertEqual(components.get(self.db, cid), before)

    def test_delete_preserves_other_components(self):
        components.save(self.db, self.card)
        _, other = components.save(self.db, dict(self.card, id="other-survey"))
        components.delete(self.db, self.card["id"])
        components.initialize(self.db)
        self.assertEqual(components.search(self.db), [other])

    def _attach_interviews(self):
        with fitz.open() as doc:
            doc.new_page().insert_text((72, 120), "Introduction")
            doc.new_page().insert_text((72, 120), "Methods\nWe conducted interviews with residents of the garden area.")
            data = doc.tobytes()
        paper_store._attach(self.db, self.pid, hashlib.sha256(data).hexdigest(), data,
                            paper_store._source("upload", "study.pdf"), lambda *_: None)
        return self.pid

    def test_custom_terms_are_literal_and_suggestions_still_require_evidence(self):
        paper = self._attach_interviews()
        with patch.object(components, "get_profile", return_value={"component_tags": ["Residents", ".*"]}):
            candidate, = components.suggestions(self.db, paper)["candidates"]
        self.assertEqual(set(candidate["tags"]), {"Residents", "资料采集"})
        self.assertIn("residents", candidate["excerpt"])
        self.assertEqual(components.search(self.db), [])

    def test_reading_save_is_atomic_idempotent_and_keeps_an_exact_pdf_excerpt(self):
        paper_id = self._attach_interviews()
        result = components.suggestions(self.db, paper_id, 2)
        item = result["candidates"][0]
        body = dict(document_id=result["document_id"], page=item["page"],
                    excerpt=" ".join(item["excerpt"].split()), name=item["name"],
                    procedure=item["procedure"], tags=item["tags"], source_url="https://example.invalid")
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(components.collect_reading, self.db, paper_id, body) for _ in range(2)]
            records = sorted(future.result() for future in futures)
        self.assertEqual([record[0] for record in records], [200, 201])
        self.assertEqual(records[0][1], records[1][1])
        card = records[0][1]
        self.assertEqual(card["provenance"], "reading")
        self.assertEqual((card["origin"], card["is_new"]), ("extracted", False))
        ref, = card["source_refs"]
        self.assertEqual(ref["excerpt"], item["excerpt"])
        self.assertEqual(ref["source_url"], item["source_url"])
        self.assertEqual(ref["document_id"], body["document_id"])
        self.assertEqual(parse_qs(urlsplit(ref["reader_url"]).fragment.partition("?")[2]),
                         {"paper": [paper_id], "page": [str(item["page"])],
                          "display": ["text"], "component": [card["id"]]})
        components.initialize(self.db)
        self.assertEqual(components.get(self.db, card["id"]), card)
        self.assertIn(card, components.search(self.db, query="residents"))
        with self.assertRaises(materials.Problem) as locked:
            components.update(self.db, card["id"], {"paper_id": "doi:10.1234/another"})
        self.assertEqual(locked.exception.code, "reading_source_locked")

    def test_pdf_claim_must_match_current_document_and_page(self):
        paper_id = self._attach_interviews()
        result = components.suggestions(self.db, paper_id, 2)
        item = result["candidates"][0]
        payload = dict(document_id=result["document_id"], page=item["page"], name="我的读法",
                       excerpt=item["excerpt"], procedure="用于后续比较。")
        for changes, expected in (({"page": 1}, "excerpt_not_found"),
                                  ({"excerpt": item["excerpt"].lower()}, "excerpt_not_found"),
                                  ({"document_id": "1" * 64}, "reading_document_changed"),
                                  ({"page": True}, "invalid_page")):
            with self.subTest(changes=changes), self.assertRaises(materials.Problem) as problem:
                components.collect_reading(self.db, paper_id, dict(payload, **changes))
            self.assertEqual(problem.exception.code, expected)
        self.assertEqual(len(components.search(self.db)), 0)

    def test_imported_pdf_candidates_skip_abstract_contents_and_references(self):
        method = "We collected sediment samples from the river sites using stratified sampling."
        manual = "This workflow preserves the original shape of the sample."
        chinese_method = "我们先采用访谈了解城市公园使用者的生活习惯。"
        with fitz.open() as document:
            document.new_page().insert_text((72, 120), "Abstract\n"
                "We used a questionnaire to evaluate activity in common areas.\n"
                "Contents\nMethods\nWe conducted fieldwork along the river for three months.")
            document.new_page().insert_text((72, 120), "Methods\n" + method + "\n" + manual)
            document.new_page().insert_text((72, 120), "References\n"
                "We collected sediment samples by stratified sampling.")
            document.new_page().insert_text((72, 120), "方法\n" + chinese_method, fontname="china-s")
            document.set_toc([[1, "Abstract", 1], [1, "Methods", 2], [1, "References", 3], [1, "方法", 4]])
            data = document.tobytes()
        paper_store.initialize(self.db)
        result = paper_store._attach(self.db, None, hashlib.sha256(data).hexdigest(), data,
                                     paper_store._source("upload", "test-paper.pdf"), lambda *_: None)
        paper_id, document_id = result["paper_id"], result["document_id"]
        candidates = components.suggestions(self.db, paper_id)["candidates"]
        self.assertEqual([(item["page"], item["excerpt"]) for item in candidates], [(2, method), (4, chinese_method)])
        self.assertEqual(candidates[1]["name"], "访谈")
        payload = dict(document_id=document_id, page=2, excerpt=manual, name="手动选段", procedure="保留输入形状。")
        status, card = components.collect_reading(self.db, paper_id, payload)
        self.assertEqual(status, 201)
        self.assertEqual(card["source_refs"][0]["excerpt"], manual)
        self.assertEqual(card["source_refs"][0]["source_url"], result["pdf_url"] + "#page=2")

        with fitz.open() as document:
            document.new_page().insert_text((72, 120), "A revised version with a different page count.")
            revision = document.tobytes()
        paper_store._attach(self.db, paper_id, hashlib.sha256(revision).hexdigest(), revision,
                            paper_store._source("upload", "revision.pdf"), lambda *_: None)
        with self.assertRaises(materials.Problem) as stale:
            components.collect_reading(self.db, paper_id, payload)
        self.assertEqual(stale.exception.code, "reading_document_changed")
        self.assertEqual(components.get(self.db, card["id"]), card)
        self.assertEqual(paper_store.document_file(self.db, document_id).read_bytes(), data)


if __name__ == "__main__":
    unittest.main()
