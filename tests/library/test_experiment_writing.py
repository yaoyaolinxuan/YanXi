import json
import os
import unittest
from io import BytesIO
from unittest.mock import Mock, patch

from backend.library import experiment_writing as writing
from backend.library.materials import Problem


class ExperimentWritingTests(unittest.TestCase):
    payload = {"text": "Ours 在 SiteA 的 MSE 为 0.351，比 Base 低 8.12%。", "kind": "analysis"}
    settings = {"RESEARCH_WRITER_URL": "https://model.example/v1/chat/completions",
                "RESEARCH_WRITER_MODEL": "test", "RESEARCH_WRITER_KEY": "sensitive"}

    def test_offline_by_default(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(writing, "_complete") as call:
            self.assertFalse(writing.status()["available"])
            with self.assertRaises(Problem) as error:
                writing.rewrite(self.payload)
            self.assertEqual(error.exception.status, 503)
            call.assert_not_called()

    def test_only_selected_text_and_host_visible(self):
        text = "在 SiteA 上，Ours 的 MSE 为 0.351，较 Base 降低了 8.12%。"
        reply = {"choices":[{"message":{"content":text}}]}
        with patch.dict(os.environ, self.settings), patch.object(writing, "build_opener") as opener:
            opener.return_value.open.return_value = BytesIO(json.dumps(reply).encode())
            self.assertEqual(writing.status(), {"available":True, "host":"model.example","model":"test"})
            result = writing.rewrite({**self.payload, "raw_log":"DO NOT INCLUDE"})
            self.assertEqual(result["text"], text)
            request = opener.return_value.open.call_args[0][0]
            self.assertNotIn(b"DO NOT INCLUDE",request.data)
            self.assertEqual(request.get_header("Authorization"), "Bearer sensitive")

    def test_changed_numbers_are_blocked(self):
        for value in ("0.352","-0.351","0.351%","0.351 和 1.23"):
            with self.subTest(value=value), patch.dict(os.environ,self.settings), \
                    patch.object(writing,"_complete",return_value=self.payload["text"].replace("0.351",value)):
                with self.assertRaises(Problem) as error:
                    writing.rewrite(self.payload)
                self.assertEqual(error.exception.status,422)

    def test_invalid_config_and_oversize_input(self):
        for url in ["http://model.example/chat", "https://a:b@example.com/chat", "file:///data"]:
            with patch.dict(os.environ,{**self.settings,"RESEARCH_WRITER_URL":url}):
                self.assertFalse(writing.status()["available"])
        with patch.dict(os.environ,self.settings), patch.object(writing,"_complete") as call:
            with self.assertRaises(Problem):
                writing.rewrite({"kind":"setup","text":"a"*16000})
            call.assert_not_called()
    def test_selection_modes_subject_swaps_and_unconfirmed_endpoint(self):
        s = "SiteA MSE Base 0.382 Ours 0.351"
        swapped = "SiteA MSE Base 0.351 Ours 0.382"
        with patch.dict(os.environ, self.settings), patch.object(writing, "_complete", return_value=swapped) as call:
            for data in [{"kind": "invent"}, {"kind": "shorten", "model": "other"}]:
                with self.assertRaises(Problem):
                    writing.rewrite({"text": s, **data})
            call.assert_not_called()
            for kind in ["shorten", "polish", "analysis", "setup"]:
                self.assertIn("对应关系可能", writing.rewrite({"text": s, "kind": kind})["warning"])


    def test_shared_model_uses_confirmed_selection_and_checks_its_numbers(self):
        models = Mock(available=True)
        models.effective.return_value = "shared"
        text = self.payload["text"]
        models.writing.return_value = text
        with patch.object(writing, "_settings", side_effect=AssertionError("访问了独立配置")):
            info = writing.status(models)
            self.assertEqual((info["host"], info["model"], info["settings_url"]), ("Codex", "shared", "/#settings"))
            models.effective.assert_called_with("writing")
            for confirmation in ({}, {"host": "Codex", "model": "old"}, {"host": "other", "model": "shared"}):
                with self.assertRaises(Problem) as stale:
                    writing.rewrite({**self.payload, **confirmation}, models)
                self.assertEqual(stale.exception.status, 409)
            models.writing.assert_not_called()
            request = {**self.payload, "host": "Codex", "model": "shared", "full_draft": "全文不发送"}
            self.assertEqual(writing.rewrite(request, models)["text"], text)
            (instructions, selection), kwargs = models.writing.call_args
            self.assertIn("结果分析", instructions)
            self.assertNotIn("全文不发送", instructions)
            self.assertEqual((selection, kwargs), (text, {"model": "shared"}))
            models.writing.return_value = text.replace("0.351", "0.371")
            with self.assertRaises(Problem) as changed:
                writing.rewrite(request, models)
            self.assertEqual(changed.exception.code, "changed_numbers")

    def test_shared_model_unavailable_and_mid_request_change(self):
        from backend.shared.codex_models import ModelError

        models = Mock(available=False)
        models.effective.return_value = "current"
        request = {**self.payload, "host": "Codex", "model": "current"}
        with patch.object(writing, "_complete", side_effect=AssertionError("访问了独立服务")):
            self.assertFalse(writing.status(models)["available"])
            with self.assertRaisesRegex(Problem, "模型设置") as offline:
                writing.rewrite(request, models)
            self.assertEqual(offline.exception.status, 503)
            models.writing.assert_not_called()
            models.available = True
            models.writing.side_effect = ModelError("写作模型已更改，请重新确认选段。", 409)
            with self.assertRaisesRegex(Problem, "重新确认") as changed:
                writing.rewrite(request, models)
            self.assertEqual(changed.exception.status, 409)
