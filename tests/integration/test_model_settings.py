"""Read, save, switch and verify Codex without invoking an external model."""
import json
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.library import frontier
from backend.reading.llm import call_json
from backend.shared import codex_models
from backend.shared.codex_models import AREAS, DEFAULT_MODEL, ModelError, WorkbenchModels
from backend.workbench import create_app


SETTINGS = "/api/model-settings"
WRITER = "/api/library/experiments/writing"
FOLLOW = {key: "" for key in AREAS}


class ModelSettingsTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.db = root / "workbench.db"
        self.enterContext(patch.object(codex_models.shutil, "which", return_value="codex"))
        self.cli = self.enterContext(patch.object(codex_models, "_run", side_effect=self.run_cli))
        self.calls = []
        self.reply = {"result": "OK"}
        app = create_app(self.db)
        self.models = app.state.models
        self.client = self.enterContext(TestClient(app))

    def run_cli(self, args, **kwargs):
        if args[1:3] == ["login", "status"]:
            return CompletedProcess(args, 0, "Logged in", "private status")
        if args[1:3] == ["debug", "models"]:
            return CompletedProcess(args, 0, json.dumps({"models": [
                {"slug": "vision", "visibility": "list", "input_modalities": ["text", "image"]},
                {"slug": "internal", "visibility": "hide"}]}), "")
        self.assertEqual(args[1], "exec")
        self.assertIn("--ephemeral", args)
        self.assertIn("read-only", args)
        self.assertIn("--ignore-user-config", args)
        self.assertNotIn(kwargs["input"], args)
        out = Path(args[args.index("-o") + 1])
        self.assertEqual(out.parent, Path(kwargs["cwd"]))
        self.calls.append((args[args.index("-m") + 1], kwargs["input"], out))
        out.write_text(json.dumps(self.reply), encoding="utf-8")
        return CompletedProcess(args, 0, "", "")

    def save(self, model=DEFAULT_MODEL, revision=0, **overrides):
        return self.client.put(SETTINGS, json={"model": model, "revision": revision,
                                               "overrides": {**FOLLOW, **overrides}})

    def test_shared_default_overrides_persist_and_reset(self):
        current = self.client.get(SETTINGS).json()
        self.assertEqual(current["provider"], "codex")
        self.assertTrue(current["installed"] and current["logged_in"])
        self.assertEqual(current["effective"], dict.fromkeys(AREAS, DEFAULT_MODEL))
        self.assertIn("vision", current["models"])
        self.assertNotIn("internal", current["models"])
        self.assertEqual(self.client.get(WRITER).json()["model"], DEFAULT_MODEL)
        changed = self.save("shared", writing="author").json()
        self.assertEqual(changed["effective"], {"reading":"shared","writing":"author"})
        self.assertEqual(WorkbenchModels(self.db).settings()["effective"], changed["effective"])
        self.assertEqual(self.client.get(WRITER).json()["model"], "author")
        self.assertEqual(self.save("stale").status_code, 409)
        self.assertEqual(self.save("vision", revision=1).json()["effective"], dict.fromkeys(AREAS, "vision"))
        self.assertEqual(self.calls, [])

    def test_real_routes_use_their_effective_models(self):
        self.save("shared", reading="reader", writing="writer").raise_for_status()
        self.reply = {"answer": "one"}
        self.assertEqual(call_json("article", {"type":"object"}, model="deepseek-override"), self.reply)
        self.reply = {"text": "共测试 3 组数据。"}
        response = self.client.post(WRITER, json={"text":"测试 3 组。","kind":"polish",
                                                 "host":"Codex","model":"writer"})
        self.assertEqual(response.json()["text"], self.reply["text"])
        self.assertEqual([call[0] for call in self.calls], ["reader", "writer"])
        self.assertTrue(all(not call[2].parent.exists() for call in self.calls))
        self.reply = {"text": "共测试 4 组数据。"}
        response = self.client.post(WRITER, json={"text":"测试 3 组。","kind":"polish",
                                                 "host":"Codex","model":"writer"})
        self.assertEqual(response.json()["error"]["code"], "changed_numbers")

    def test_public_brief_uses_b_only_when_selected(self):
        self.save("shared", writing="writer").raise_for_status()
        row = dict(id="paper", title="Oral history of rural towns", short_name="Towns",
                   abstract="How did towns grow? We examine public archives.",
                   source_name=frontier.CROSSREF, signal="Crossref", note="private note")
        self.reply = {"items": [{"id": row["id"], **dict.fromkeys(frontier.BRIEF_FIELDS, "摘要")}]}
        frontier._brief([row], {}, models=self.models, generate=False)
        self.assertEqual(self.calls, [])
        frontier._brief([row], {}, models=self.models, generate=True)
        self.assertEqual(row["brief_source"], "模型导读")
        model, prompt, _ = self.calls[0]
        self.assertEqual(model, "writer")
        self.assertEqual(set(json.loads(prompt)[0]), {"id","title","abstract"})

    def test_test_button_has_a_fixed_prompt_and_no_side_effects(self):
        url = SETTINGS + "/test"
        response = self.client.post(url, json={"model":"vision"})
        self.assertTrue(response.json()["ok"])
        self.assertEqual(self.calls[0][0], "vision")
        self.assertIn("OK", self.calls[0][1])
        self.assertEqual(self.client.get(SETTINGS).json()["revision"], 0)
        self.assertEqual(self.client.post(url, json={"model":"vision","prompt":"x"}).status_code, 422)
        self.assertEqual(self.client.post(url, json={"model":"vision"},
                                          headers={"Origin":"https://other.example"}).status_code, 403)
        for invalid in ["", "--help", "../private", "sk-invalid", "https://other.example"]:
            self.assertEqual(self.save(invalid).status_code, 422)
        self.assertEqual(len(self.calls), 1)

    def test_missing_cli_and_safe_failures(self):
        with patch.object(codex_models.shutil, "which", return_value=None):
            self.assertFalse(self.client.get(SETTINGS).json()["installed"])
            self.assertFalse(self.client.get(WRITER).json()["available"])
            self.assertEqual(self.client.post(SETTINGS + "/test", json={"model":"vision"}).status_code, 503)
        self.client.get(SETTINGS).raise_for_status()
        self.cli.side_effect = TimeoutExpired("codex", 1)
        with self.assertRaises(ModelError) as problem:
            self.models.test("vision")
        self.assertEqual(problem.exception.status, 504)
        self.cli.side_effect = None
        self.cli.return_value = CompletedProcess([], 1, "", "private text and paths")
        failed = self.client.post(SETTINGS + "/test", json={"model":"vision"})
        self.assertEqual(failed.status_code, 502)
        self.assertNotIn("private", failed.text)
