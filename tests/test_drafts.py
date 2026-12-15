import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Barrier, Thread
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from backend.library import drafts, materials
from backend.library.flower import render_flower


def paragraph(text=""):
    return {"kind": "text", "text": text}


class DraftTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "workspace.sqlite3"
        drafts.initialize(self.db)

    def call(self, method="GET", rest=(), params=None, **data):
        return drafts.route(self.db, method, list(rest), params or {}, data)

    def assert_problem(self, status, *args, **kwargs):
        with self.assertRaises(materials.Problem) as caught:
            self.call(*args, **kwargs)
        self.assertEqual(caught.exception.status, status)
        return caught.exception.code

    def test_structured_text_roundtrip_and_atomic_validation(self):
        heading = {"kind": "heading", "level": 2, "title": "实验", "hint": "提示不导出",
                   "source": {"paper_id": "a", "page": 8, "block_id": "b", "sources": [{"page": 2}]}}
        citation = {"kind": "citation", "paper_id": "a", "citekey": "ref_a",
                    "entry": {"type": "misc", "title": "文章"}}
        math = {"kind": "formula", "display": False, "latex": "x_i^2"}
        blocks = [paragraph(), heading, paragraph("我们"), citation, paragraph("使用"), math, paragraph("。")]
        _, doc = self.call("POST", blocks=blocks)
        self.assertEqual(doc["word_count"], 6)
        self.assertNotIn("提示", doc["preview"])
        self.assertEqual(self.call("POST", [doc["id"], "duplicate"])[1]["blocks"], blocks)
        for item in [dict(heading, level=True), dict(heading, level=4), dict(heading, source={"page": -1}),
                     dict(heading, title=None), dict(citation, citekey="a}"), dict(citation, entry={}),
                     dict(math, display=0), dict(math, latex=r"\input{file}"), dict(math, latex="{x")]:
            with self.subTest(item=item):
                self.assert_problem(422, "PATCH", [doc["id"]], revision=1, blocks=[paragraph(), item, paragraph()])
                self.assertEqual(self.call("GET", [doc["id"]])[1], doc)

    def test_library_metadata_search_and_partial_updates(self):
        self.assertEqual(self.call(), (200, []))
        code, empty = self.call("POST")
        self.assertEqual(code, 201)
        self.assertEqual(empty["blocks"], [paragraph()])
        self.assertEqual((empty["title"], empty["venue"], empty["experiment_ids"]), ("", "", []))
        self.assertEqual(empty["paper_ids"], [])
        self.assertEqual((empty["word_count"], empty["revision"]), (0, 1))
        _, other = self.call("POST", title="另一篇")
        _, saved = self.call("PATCH", [empty["id"]], title="访谈", venue="Forum", revision=1,
                             blocks=[paragraph("口述历史\noral history")],
                             experiment_ids=["exp-2", "exp-1", "exp-2"])
        self.assertEqual(saved["experiment_ids"], ["exp-2", "exp-1"])
        self.assertEqual(saved["word_count"], 6)
        self.assertEqual(saved["created_at"], empty["created_at"])
        self.assertIsNotNone(datetime.fromisoformat(saved["updated_at"]).tzinfo)
        self.assertEqual(saved["revision"], 2)
        drafts.initialize(self.db)
        self.assertEqual(self.call("GET", [saved["id"]]), (200, saved))
        _, summaries = self.call()
        self.assertEqual([item["id"] for item in summaries], [saved["id"], other["id"]])
        self.assertNotIn("blocks", summaries[0])
        self.assertIn("口述历史", summaries[0]["preview"])
        self.assertEqual(self.call(params={"q": "forum"}), (200, [summaries[0]]))
        _, renamed = self.call("PATCH", [saved["id"]], title="新标题", revision=2)
        for field in ["blocks", "experiment_ids", "venue", "word_count"]:
            self.assertEqual(saved[field], renamed[field])

    def test_copy_and_delete_never_modify_the_original(self):
        _, original = self.call("POST", title="我的论文", venue="Forum", blocks=[paragraph("原文")],
                                experiment_ids=["exp-abc"], paper_ids=["local:sample", "arxiv:hep-th/9711200"])
        code, copy = self.call("POST", [original["id"], "duplicate"])
        self.assertEqual(code, 201)
        self.assertNotEqual(copy["id"], original["id"])
        self.assertIn("副本", copy["title"])
        for field in ["blocks", "experiment_ids", "paper_ids", "venue"]:
            self.assertEqual(copy[field], original[field])
        self.call("PATCH", [copy["id"]], revision=1, blocks=[paragraph("副本")], experiment_ids=[])
        self.assert_problem(422, "DELETE", [copy["id"]])
        self.assert_problem(409, "DELETE", [copy["id"]], {"revision": "1"})
        code, deletion = self.call("DELETE", [copy["id"]], {"revision": "2"})
        self.assertEqual((code, deletion), (200, {"id": copy["id"], "deleted": True}))
        self.assert_problem(404, "GET", [copy["id"]])
        self.assertEqual(self.call("GET", [original["id"]]), (200, original))

    def test_reference_links_round_trip_without_a_catalog_or_foreign_keys(self):
        papers = ["arxiv:2301.00001", "arxiv:hep-th/9711200", "local:论文"]
        _, saved = self.call("POST", title="参考文献", paper_ids=papers)
        self.assertEqual(saved["paper_ids"], papers)
        self.assertEqual(self.call()[1][0]["paper_ids"], papers)
        _, changed = self.call("PATCH", [saved["id"]], revision=1, paper_ids=papers[::-1])
        self.assertEqual(changed["paper_ids"], papers[::-1])
        self.assert_problem(422, "PATCH", [saved["id"]], revision=2, paper_ids=[None])
        self.assertEqual(self.call("GET", [saved["id"]]), (200, changed))

    def test_concurrent_editors_one_commit_two_conflicts(self):
        _, draft = self.call("POST", title="并发测试")
        wait = Barrier(3)

        def edit(name):
            wait.wait(timeout=5)
            try:
                return self.call("PATCH", [draft["id"]], revision=1, title=name)
            except materials.Problem as error:
                return error.status, error.code

        with ThreadPoolExecutor(max_workers=3) as executor:
            results = list(executor.map(edit, ["A", "B", "C"]))
        self.assertEqual(results.count((409, "draft_conflict")), 2)
        winner, = [value for status, value in results if status == 200]
        self.assertEqual(winner["revision"], 2)
        self.assertEqual(self.call("GET", [draft["id"]]), (200, winner))

    def test_migration_is_idempotent_after_edit_and_deletion(self):
        data = {"legacy_key": "browser-v1:983", "title": "旧文稿", "blocks": [paragraph("旧正文")]}
        with ThreadPoolExecutor(max_workers=3) as executor:
            results = list(executor.map(lambda _: self.call("POST", **data), range(3)))
        self.assertEqual(sorted(status for status, draft in results), [200, 200, 201])
        self.assertEqual(len({draft["id"] for status, draft in results}), 1)
        identifier = results[0][1]["id"]
        _, saved = self.call("PATCH", [identifier], title="新版", revision=1)
        self.assertEqual(self.call("POST", **data), (200, saved))
        self.call("DELETE", [identifier], {"revision": "2"})
        drafts.initialize(self.db)
        self.assertEqual(self.assert_problem(410, "POST", **data), "legacy_draft_deleted")
        self.assertEqual(self.call(), (200, []))

    def test_migrate_real_materials_and_versioned_experiment_snapshots(self):
        outline = {"template":{"steps":[{"heading":"Findings","prompt":"Report observations."}]}}
        chart = {"type":"chart_style","title":"分组比较"}
        spec = {"title":"分组比较", "csv":"dataset,variant,score\nA,B,1", "direction":"lower"}
        exp = {"name": "分组对照", "experiment_id": "exp-123", "version": 1}
        blocks = [paragraph(), {"kind": "paper_outline", "card": outline, "content": outline["template"]},
                  paragraph(), {"kind": "chart", "card": chart, "svg": render_flower(spec), "spec": spec,
                                "experiment": dict(exp, metric="MSE"), "edits": {"title": {"x": 12}}},
                  paragraph(), {"kind": "figure_layout", "spec": {"title": "编辑图"},
                                "card": {"template": {"svg_url": "/api/library/figure-assets/1/a.svg"}}},
                  paragraph(), {"kind": "reference", "content": {"text": "摘录"}, "card": {"title": "图"}},
                  paragraph(), {"kind": "experiment_idea", "card": {"title": "旧版实验"},
                                "content": {"comparisons": [], "controls": [], "metrics": []}},
                  paragraph(), dict(exp, kind="experiment_table", columns=["模型", "MSE"], cells=[["A", "0.17"]]),
                  paragraph(), dict(exp, kind="experiment_note", text="两组使用不同的调查方法。"), paragraph()]
        self.assertEqual(self.call("POST", blocks=blocks)[1]["blocks"], blocks)

    def test_bad_inputs_cannot_replace_an_existing_draft(self):
        _, saved = self.call("POST", title="保护正文", blocks=[paragraph("不要覆盖")])
        for change in [
                {"title": 5}, {"title": "x" * 181}, {"venue": "x" * 101}, {"revision": True},
                {"revision": 1.0}, {"revision": "1"}, {"blocks": []}, {"blocks": [paragraph(), paragraph()]},
                {"blocks": [paragraph(), {"kind": "chart", "card": {}}, paragraph()]},
                {"blocks": [paragraph(), {"kind": "experiment_table"}, paragraph()]},
                {"blocks": [dict(paragraph(), extra=float("nan"))]}, {"blocks": [paragraph("\ud800")]},
                {"experiment_ids": "exp-123"}, {"experiment_ids": ["  "]}, {"experiment_ids": [None]},
                {"created_at": "fake"}]:
            with self.subTest(field=next(iter(change))):
                self.assert_problem(422, "PATCH", [saved["id"]], **{"revision": 1, **change})
        self.assert_problem(422, "PATCH", [saved["id"]], title="缺版本")
        self.assertEqual(self.call("GET", [saved["id"]]), (200, saved))

    def test_results_stay_at_inserted_version_until_the_user_updates_the_draft(self):
        from backend.library import experiments

        experiments.initialize(self.db)

        def upload(value, prior=None):
            content = f"dataset,model,MSE\nSiteA,Ours,{value}"
            data = {"name": "主实验", "files": [{"name": "main.csv", "content": content}]}
            if prior:
                data["version"] = prior["version"]
            path = [prior["id"], "versions"] if prior else []
            return experiments.route(self.db, "POST", path, {}, data)[1]

        first = upload("0.34")
        block = {"kind": "experiment_table", "experiment_id": first["id"], "version": first["version"],
                 "name": first["name"], "rows": first["rows"], "columns": ["数据集", "模型", "MSE"],
                 "cells": [["SiteA", "Ours", "0.34"]]}
        _, doc = self.call("POST", experiment_ids=[first["id"]], blocks=[paragraph(), block, paragraph()])
        latest = upload("0.32", first)
        self.assertEqual(latest["version"], 2)
        self.assertEqual(self.call("GET", [doc["id"]]), (200, doc))
        self.call("DELETE", [doc["id"]], {"revision": "1"})
        self.assertEqual(experiments.get(self.db, first["id"], version=1), first)
        self.assertEqual(experiments.get(self.db, first["id"]), latest)

    def test_migration_and_conflict_through_http_above_default_payload_limit(self):
        from backend.library.server import make_server

        server = make_server(0, self.db)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        Thread(target=server.serve_forever, daemon=True).start()
        origin = f"http://127.0.0.1:{server.server_port}/api/library/drafts"
        opener = build_opener(ProxyHandler({}))

        def send(method, path="", data=None):
            body = json.dumps(data, ensure_ascii=False).encode() if data is not None else None
            req = Request(origin + path, data=body, method=method, headers={"Content-Type": "application/json"})
            try:
                response = opener.open(req, timeout=5)
            except HTTPError as exc:
                response = exc
            with response:
                return response.status, json.load(response)

        payload = {"blocks": [paragraph("论文" * 100_000)], "legacy_key": "e" * 64}
        status, item = send("POST", data=payload)
        self.assertEqual(status, 201)
        self.assertEqual(item["blocks"], payload["blocks"])
        self.assertEqual(send("POST", data=payload), (200, item))
        path = "/" + item["id"]
        status, saved = send("PATCH", path, {"revision": 1, "title": "实验稿"})
        self.assertEqual((status, saved["revision"]), (200, 2))
        self.assertEqual(send("DELETE", path + "?revision=1")[0], 409)
        self.assertEqual(send("GET", path), (200, saved))
        self.assertEqual(send("DELETE", path + "?revision=2")[0], 200)
        self.assertEqual(send("POST", data=payload)[0], 410)
