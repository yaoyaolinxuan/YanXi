import io
import json
from importlib import reload
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.reading import llm, qa, store

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["answer", "sources"],
          "properties": {"answer": {"type": "string"},
                         "sources": {"type": "array", "items": {"type": "string"}}}}


@pytest.fixture
def deepseek(monkeypatch):
    """假的 DeepSeek 接口：按顺序返回 replies 里的 content，记下每次请求。"""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    calls, replies = [], []

    def urlopen(request, timeout):
        calls.append({"headers": dict(request.header_items()), "body": json.loads(request.data)})
        content = replies.pop(0)
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": content}}]}).encode())

    monkeypatch.setattr(llm.urllib.request, "urlopen", urlopen)
    return calls, replies


def test_deepseek_request_and_schema_retry(deepseek):
    calls, replies = deepseek
    replies += [json.dumps({"answer": "x"}), json.dumps({"answer": "MSE 0.428[p6-b6]", "sources": ["p6-b6"]})]
    result = llm.call_json("问题", SCHEMA, model="deepseek-v4-pro", effort="none")
    assert result == {"answer": "MSE 0.428[p6-b6]", "sources": ["p6-b6"]}
    assert len(calls) == 2  # 第一次缺 sources，重试一次
    body = calls[0]["body"]
    assert body["model"] == "deepseek-v4-pro" and body["thinking"] == {"type": "disabled"}
    assert body["response_format"] == {"type": "json_object"}
    assert "JSON" in body["messages"][0]["content"] and body["messages"][1]["content"] == "问题"
    assert calls[0]["headers"]["Authorization"] == "Bearer test-key"


def test_deepseek_thinking_effort_and_failures(deepseek):
    calls, replies = deepseek
    replies += [json.dumps({"answer": "a", "sources": []})]
    llm.call_json("问题", SCHEMA, model="deepseek-flash", effort="high")
    assert calls[0]["body"]["reasoning_effort"] == "high" and "thinking" not in calls[0]["body"]
    replies += [" ", json.dumps({"answer": 1, "sources": []})]  # JSON 模式偶尔返回空白
    with pytest.raises(llm.LLMError, match=r"\$\.answer 应为 string"):
        llm.call_json("问题", SCHEMA, model="deepseek-flash")
    with pytest.raises(llm.LLMError, match="图片"):
        llm.call_json("问题", SCHEMA, images=["p1.png"], model="deepseek-v4-pro")


def test_deepseek_key_from_env_file(monkeypatch, tmp_path):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr(llm, "ROOT", tmp_path)
    assert llm.deepseek_key() is None
    (tmp_path / ".env").write_text("OTHER=1\nDEEPSEEK_API_KEY = sk-test\n")
    assert llm.deepseek_key() == "sk-test"


def test_joint_reading_preserves_images_schema_and_ignores_standalone_provider(monkeypatch, tmp_path):
    models = Mock()
    models.reading.return_value = {"answer": "原文[p1-b1]", "sources": ["p1-b1"]}
    monkeypatch.setattr(store, "team", SimpleNamespace(models=models))
    monkeypatch.setenv("READING_QA_MODEL", "deepseek-v4-pro")
    monkeypatch.setattr(llm, "deepseek_key", lambda: pytest.fail("团队模式读取了独立凭据"))
    monkeypatch.setattr(llm, "_deepseek_json", lambda *args: pytest.fail("调用了独立服务"))
    monkeypatch.setattr(llm, "_standalone_slots", lambda: pytest.fail("调用了独立 Codex"))
    reload(qa)
    images = [tmp_path / "figure.png"]
    assert llm.call_json("切块", SCHEMA, images, timeout=123, model="deepseek-v4-pro") == models.reading.return_value
    models.reading.assert_called_once_with("切块", SCHEMA, images=images, timeout=123)
    assert qa._answer([{"id": "p1-b1", "kind": "text", "en": "Evidence."}], "出处？") == models.reading.return_value
    assert models.reading.call_args.args[1] == qa.SCHEMA


def test_joint_model_failure_keeps_status_and_never_falls_back(monkeypatch):
    from backend.shared.codex_models import ModelError

    models = Mock()
    models.reading.side_effect = ModelError("请打开模型设置检查登录。", 503)
    team = SimpleNamespace(models=models)
    monkeypatch.setattr(store, "team", team)
    monkeypatch.setattr(llm.subprocess, "run", lambda *a, **k: pytest.fail("调用了独立 Codex"))
    with pytest.raises(llm.LLMError, match="模型设置") as failure:
        llm.call_json("摘要", SCHEMA)
    assert failure.value.status == 503
    team.models = None
    with pytest.raises(llm.LLMError, match="模型设置"):
        llm.call_json("摘要", SCHEMA)


def test_answer_cache_tracks_reading_model_and_keeps_standalone_answers(monkeypatch, tmp_path):
    from backend.shared.codex_models import WorkbenchModels

    model_calls = []
    cli = Mock()
    def reply(model, *args, **kwargs):
        model_calls.append(model)
        return {"answer": model + " [p1-b1]", "sources": ["p1-b1"]}
    cli.complete.side_effect = reply
    service = WorkbenchModels(tmp_path / "settings.db", cli=cli)
    monkeypatch.setattr(store, "team", SimpleNamespace(models=service))
    monkeypatch.setattr(store, "get_blocks", lambda paper: [{"id": "p1-b1", "kind": "text", "en": "Evidence."}])
    monkeypatch.setattr(qa, "paper_dir", lambda paper: tmp_path)
    question = "原文依据？"
    legacy = {"answer": "独立版原有回答", "sources": ["p1-b1"]}
    (tmp_path / "qa_cache.json").write_text(json.dumps({question: legacy}), encoding="utf-8")
    initial = service.effective("reading")
    first = qa.answer("paper", question)
    service.save(initial, {"reading": "different", "writing": "", "lab": ""}, 0)
    second = qa.answer("paper", question)
    assert first != second
    assert qa.answer("paper", question) == second
    service.save(initial, {"reading": "", "writing": "", "lab": ""}, 1)
    assert qa.answer("paper", question) == first
    assert model_calls == [initial, "different"]
    monkeypatch.setattr(store, "team", None)
    monkeypatch.setenv("READING_QA_MODEL", "standalone")
    standalone = Mock(return_value={"answer": "独立版新回答[p1-b1]", "sources": ["p1-b1"]})
    monkeypatch.setattr(qa, "call_json", standalone)
    assert qa.answer("paper", question) == standalone.return_value
    assert qa.answer("paper", question) == standalone.return_value
    standalone.assert_called_once()


@pytest.mark.parametrize("joint", [False, True])
@pytest.mark.parametrize("change", ["next_page", "late_reply"])
def test_answer_cache_tracks_source_blocks(tmp_path, monkeypatch, joint, change):
    models = Mock()
    models.settings.return_value = {"effective": {"reading": "reader"}, "revision": 0}
    monkeypatch.setattr(store, "team", SimpleNamespace(models=models) if joint else None)
    monkeypatch.setenv("READING_QA_MODEL", "reader")
    monkeypatch.setattr(qa, "paper_dir", lambda paper: tmp_path)
    first = {"id": "p1-b1", "kind": "text", "en": "First page."}
    second = {"id": "p2-b1", "kind": "text", "en": "Second page."}
    updated = {**first, "en": "Revised page."}
    blocks = [first]
    read = Mock(side_effect=lambda paper: blocks.copy())
    monkeypatch.setattr(store, "get_blocks", read)
    question = "原文依据？"

    def reply(prompt, *args, **kwargs):
        if updated["en"] in prompt:
            evidence = updated
        elif second["en"] in prompt:
            evidence = second
        else:
            assert first["en"] in prompt
            if change == "late_reply":
                # Replace the PDF after the prompt was sent, before the old reply arrives.
                blocks[:] = [updated]
            evidence = first
        return {"answer": evidence["en"], "sources": [evidence["id"]]}

    model = Mock(side_effect=reply)
    monkeypatch.setattr(qa, "call_json", model)
    assert qa.answer("paper", question)["answer"] == "First page.[p1-b1]"
    if change == "next_page":
        blocks.append(second)
    current = qa.answer("paper", question)
    assert current["answer"] == ("Second page.[p2-b1]" if change == "next_page" else "Revised page.[p1-b1]")
    assert qa.answer("paper", question) == current
    assert model.call_count == 2
    assert read.call_count == 3
