"""模型调用：阅读工作台的所有模型请求都走 call_json()。

默认用本机 codex（ChatGPT 登录，不需要 API key）。每次请求约 15 秒，按 JSON Schema 返回。
model 以 deepseek 开头时改为直接请求 DeepSeek 接口（不起 codex 进程，不占 codex 并发名额）。
Key 取环境变量 DEEPSEEK_API_KEY，没有就读仓库根目录的 .env（已在 .gitignore 里，不进 Git）。
DeepSeek 只有 JSON 模式、没有严格 schema，返回后由 _schema_problem 检查；deepseek-v4-pro 不能看图。
effort 为 "none" 时关闭思考，否则按 low/high/max 思考。
测试里用 monkeypatch 替换 call_json，不要真的调。

schema 要求（codex 的结构化输出是严格模式）：每个 object 都写 "additionalProperties": false，
properties 里的每个键都要列进 required；可选值用 ["string", "null"] 这类联合类型。
"""
import json
import os
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
from functools import lru_cache
from pathlib import Path

from . import store

_SYSTEM = "你是论文阅读助手。不要运行命令，不要读写文件，只按给定的 JSON Schema 输出最终 JSON。\n"
DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
ROOT = Path(__file__).resolve().parents[2]


class LLMError(RuntimeError):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


@lru_cache(maxsize=1)
def _standalone_slots():
    return threading.Semaphore(int(os.environ.get("READING_LLM_CONCURRENCY", "4")))


def call_json(prompt: str, schema: dict, images=(), effort: str | None = None, timeout: int = 600,
              model: str | None = None) -> dict:
    """发一次请求，返回符合 schema 的 dict。images 是本地 PNG 路径，模型能看图。联合模式读取研析的阅读模型，独立模式使用本机配置。"""
    if store.team is not None:
        if store.team.models is None:
            raise LLMError("Codex 模型未就绪，请打开模型设置检查登录状态。", 503)
        from backend.shared.codex_models import ModelError
        try:
            return store.team.models.reading(prompt, schema, images=images, timeout=timeout)
        except ModelError as exc:
            raise LLMError(str(exc), exc.status) from exc

    model = model or os.environ.get("READING_LLM_MODEL", "gpt-6.2-astra")
    if model.startswith("deepseek"):
        return _deepseek_json(prompt, schema, images, effort, timeout, model)
    effort = effort or os.environ.get("READING_LLM_EFFORT", "low")
    last = ""
    for _ in range(2):  # 网络抖动重试一次
        with _standalone_slots(), tempfile.TemporaryDirectory(prefix="llm-") as tmp:
            tmp = Path(tmp)
            (tmp / "schema.json").write_text(json.dumps(schema, ensure_ascii=False))
            (tmp / "system.md").write_text(_SYSTEM)
            out = tmp / "out.json"
            cmd = ["codex", "exec", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config",
                   "-m", model, "-c", f"model_reasoning_effort={effort}",
                   "-c", f'model_instructions_file="{tmp / "system.md"}"',
                   "-s", "read-only", "-C", str(tmp)]
            for img in images:
                cmd += ["-i", str(Path(img).resolve())]
            cmd += ["--output-schema", str(tmp / "schema.json"), "-o", str(out), "-"]
            try:
                r = subprocess.run(cmd, input=prompt, text=True, capture_output=True, timeout=timeout)
            except subprocess.TimeoutExpired:
                last = f"超时（{timeout} 秒）"
                continue
            if r.returncode == 0 and out.exists():
                try:
                    return json.loads(out.read_text())
                except json.JSONDecodeError:
                    last = "返回的不是 JSON：" + out.read_text()[:300]
                    continue
            last = f"codex 退出码 {r.returncode}：{(r.stderr or r.stdout)[-500:]}"
    raise LLMError(last)


def deepseek_key() -> str | None:
    if os.environ.get("DEEPSEEK_API_KEY"):
        return os.environ["DEEPSEEK_API_KEY"]
    env = ROOT / ".env"
    if env.is_file():
        for line in env.read_text().splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "DEEPSEEK_API_KEY":
                return value.strip()
    return None


def _deepseek_json(prompt, schema, images, effort, timeout, model):
    key = deepseek_key()
    if not key:
        raise LLMError("没有 DEEPSEEK_API_KEY：设环境变量，或写进仓库根目录的 .env")
    if images:
        raise LLMError("DeepSeek 后端暂不传图片，看图的步骤仍走 codex")
    system = "你是论文阅读助手。只输出一个 JSON 对象，符合下面的 JSON Schema：\n" + json.dumps(schema, ensure_ascii=False)
    body = {"model": model, "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
    if effort == "none":
        body["thinking"] = {"type": "disabled"}
    else:
        body["reasoning_effort"] = effort or "high"
    request = urllib.request.Request(DEEPSEEK_URL, data=json.dumps(body).encode(), headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    last = ""
    for _ in range(2):  # 网络抖动、空内容（JSON 模式偶尔返回空白）重试一次
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                content = json.load(response)["choices"][0]["message"]["content"]
            result = json.loads(content)
            problem = _schema_problem(result, schema)
            if not problem:
                return result
            last = f"返回不符合 schema：{problem}"
        except urllib.error.HTTPError as error:
            last = f"DeepSeek HTTP {error.code}：{error.read().decode(errors='replace')[:300]}"
            if error.code in (400, 401, 402, 403):
                break
        except (urllib.error.URLError, TimeoutError) as error:
            last = f"DeepSeek 连接失败：{error}"
        except (json.JSONDecodeError, KeyError, IndexError, TypeError) as error:
            last = f"DeepSeek 返回的不是预期的 JSON：{error}"
    raise LLMError(last)


_TYPES = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float),
          "boolean": bool, "null": type(None)}


def _schema_problem(value, schema, path="$"):
    """只查类型、必填键和数组元素，够发现 JSON 模式下缺键、类型错的情况。"""
    kinds = schema.get("type")
    kinds = [kinds] if isinstance(kinds, str) else kinds or []
    if kinds and not any(isinstance(value, _TYPES[k]) for k in kinds):
        return f"{path} 应为 {'/'.join(kinds)}"
    if isinstance(value, dict):
        for name in schema.get("required", []):
            if name not in value:
                return f"{path} 缺少 {name}"
        for name, sub in schema.get("properties", {}).items():
            if name in value and (problem := _schema_problem(value[name], sub, f"{path}.{name}")):
                return problem
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            if problem := _schema_problem(item, schema["items"], f"{path}[{i}]"):
                return problem
    return None
