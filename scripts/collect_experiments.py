"""Collect explicit experiment results. Standalone Python 3.9+, standard library only."""

import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
from pathlib import Path, PurePosixPath

MAX_FILES = 64
MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 1000
SUFFIXES = {".json", ".csv", ".txt", ".log"}
TYPES = ("main", "ablation", "sensitivity", "reproduction", "other")
CONFIG_KEYS = {
    "seed", "random_seed", "batch_size", "learning_rate", "lr", "optimizer", "epochs", "train_epochs",
    "seq_len", "pred_len", "prediction_length", "input_length", "horizon", "device", "dropout",
    "steps", "step", "global_step", "train_steps", "epoch", "metric_unit", "metric_units", "unit", "units",
    "split", "scale", "random_state", "context_length", "label_len", "weight_decay", "layers", "n_heads",
    "batch", "d_model", "patience", "max_epochs", "recipe", "graph", "model_sha256", "data_sha256",
    "d_ff", "e_layers", "d_layers", "enc_in", "dec_in", "c_out", "features", "target", "frequency",
}
META_KEYS = {"id", "run_id", "type", "name", "status", "file", "files", "source", "stage", "progress",
             "task_id", "summary", "paper_reported", "created_at", "updated_at", "version", "experiment_id",
             "replicate_key"}
UNSAFE_KEY = re.compile(r"password|passwd|private[ _-]?key|api[ _-]?key|secret|token\b|credential|authorization", re.I)
METRIC = re.compile(r"[\w][\w./@% +()-]{0,47}")
NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
LOG_PAIR = re.compile(
    r"""(?<![\w.])(?P<key>model|variant|dataset|status|unit|run_id|seed|pred_len|seq_len|batch_size|steps|"""
    r"""MSE|RMSE|MAE|MAPE|SMAPE|accuracy|acc|score|F1|R2|AUC|loss)"""
    r"""\s*[:=：]\s*(?P<value>"[^"\n]*"|'[^'\n]*'|[^\s,;|，；]+)""", re.I)


class InvalidResult(ValueError):
    """Result format the user can correct before retrying."""


def label(value, field, limit=120, optional=False):
    if not isinstance(value, str):
        raise InvalidResult(f"{field}应为文本。")
    value = value.strip()
    if not value and not optional:
        raise InvalidResult(f"缺少{field}。请补充后重试。")
    if len(value) > limit or not value.isprintable():
        raise InvalidResult(f"{field}不能包含控制字符或超过 {limit} 个字符。")
    return value


def file_name(value):
    value = label(value, "相对文件名", 512).replace("\\", "/")
    if ":" in value or any(part in ("", ".", "..") for part in value.split("/")):
        raise InvalidResult("请使用文件名或相对目录，不能包含本机绝对路径或上级目录。")
    return value


def _number(value, metric):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise InvalidResult(f"{metric} 应为有限数值。")
    raw = str(value).strip()
    if len(raw) > 80 or not NUMBER.fullmatch(raw) or not math.isfinite(float(raw)):
        raise InvalidResult(f"{metric} 应为有限数值。")
    number = float(raw)
    if number == 0 and re.search("[1-9]", raw.lower().split("e")[0]):
        raise InvalidResult(f"{metric} 数值过小，不能准确表示。")
    return number


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidResult(f"重复字段 {key[:48]}。")
        result[key] = value
    return result


def _keys(obj):
    if not isinstance(obj, dict):
        raise InvalidResult("每条结果应为对象。")
    return _unique((label(k, "字段名", 64).lower(), v) for k, v in obj.items())


def _validate_config(config, depth=0):
    if depth > 6:
        raise InvalidResult("配置层级过深。")
    if isinstance(config, dict):
        for key, value in config.items():
            if UNSAFE_KEY.search(key) or key.lower() in ("__proto__", "constructor", "prototype"):
                raise InvalidResult("配置包含敏感字段，请移除密钥、口令等字段后再导入。")
            _validate_config(value, depth + 1)
    elif isinstance(config, list):
        for item in config:
            _validate_config(item, depth + 1)
    elif isinstance(config, float) and not math.isfinite(config):
        raise InvalidResult("配置包含非有限数值。")


def _config(raw):
    if not isinstance(raw, dict):
        raise InvalidResult("config 应为 JSON 对象。")
    _validate_config(raw)
    if len(json.dumps(raw, ensure_ascii=False).encode()) > 4096:
        raise InvalidResult("单条实验配置不能超过 4 KiB，请仅保留关键参数。")
    return raw


def _json(raw):
    try:
        return json.loads(raw, object_pairs_hook=_unique)
    except (json.JSONDecodeError, RecursionError):
        raise InvalidResult("JSON 格式有误。请检查引号、逗号及括号。") from None


def _csv_records(text):
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        header = [label(s, "CSV 列名", 64).lower() for s in next(reader, [])]
        if not header or len(set(header)) != len(header):
            raise InvalidResult("CSV 表头为空或包含重复列名。")
        for cells in reader:
            if not any(s.strip() for s in cells):
                continue
            if len(cells) != len(header):
                raise InvalidResult(f"第 {reader.line_num} 行列数与表头不一致。")
            yield reader.line_num, dict(zip(header, cells))
    except csv.Error:
        raise InvalidResult(f"CSV 第 {reader.line_num} 行格式有误。") from None


def _log_records(text):
    labels = {}
    for n, line in enumerate(io.StringIO(text), 1):
        pairs = _unique((m["key"].lower(), m["value"].strip("\"'")) for m in LOG_PAIR.finditer(line))
        _require_final(pairs)
        for key in ("model", "variant", "dataset", "status", "unit", "run_id", "seed", "pred_len", "seq_len",
                    "batch_size", "steps"):
            if key in pairs:
                labels[key] = pairs.pop(key)
        if pairs:
            yield n, dict(labels, metrics=pairs)


def _require_final(record):
    if "status" in record and str(record["status"]).strip().lower() not in {
        "completed", "succeeded", "finished", "success", "done", "已完成", "成功",
    }:
        raise InvalidResult("结果未标记为已完成，请选择最终实验结果。")


def _entries(path, text):
    ext = PurePosixPath(path).suffix.lower()
    if ext == ".csv":
        yield from _csv_records(text)
    elif ext in (".txt", ".log"):
        yield from _log_records(text)
    elif ext == ".json":
        raw = _json(text)
        if isinstance(raw, dict):
            raw = _keys(raw)
        if isinstance(raw, dict) and "rows" in raw:
            _require_final(raw)
            common = {**_config(raw.get("config", {})), **{k:raw[k] for k in CONFIG_KEYS if k in raw}}
            if not isinstance(raw["rows"], list):
                raise InvalidResult("rows 应为结果数组。")
            for n, row in enumerate(raw["rows"], 1):
                row = _keys(row)
                row["config"] = {**common, **_config(row.get("config", {}))}
                for key in ("model", "dataset", "run_id"):
                    if key in raw:
                        row.setdefault(key, raw[key])
                yield n, row
        else:
            yield from enumerate(raw if isinstance(raw, list) else [raw], 1)
    else:
        raise InvalidResult("仅支持 CSV、JSON、TXT 或 LOG。")


def normalize_record(raw, file, config, model="", dataset="", live=False):
    """Convert one result to measured scores; paper_reported is never used."""
    fields = _keys(raw)
    if not live:
        _require_final(fields)
    row_config = {**config, **_config(fields.pop("config", {}))}
    for key in list(fields):
        if key in CONFIG_KEYS or key.startswith("config."):
            row_config[key.removeprefix("config.")] = fields.pop(key)
    _config(row_config)
    explicit = label(fields.pop("model", ""), "比较对象名", optional=True)
    variant = label(fields.pop("variant", ""), "比较对象名", optional=True)
    named_dataset = label(fields.pop("dataset", ""), "分组", optional=True)
    if explicit and variant and explicit != variant:
        raise InvalidResult("model 和 variant 不一致，请保留其中一列。")
    model = label(explicit or variant or row_config.get("model") or model, "比较对象名 model", optional=live)
    dataset = label(named_dataset or row_config.get("dataset") or dataset,
                    "分组 dataset", optional=live)
    file = file_name(fields.get("file") or file)
    if "metrics" in fields:
        values = _keys(fields["metrics"])
    elif "metric" in fields and "value" in fields:
        values = {label(fields["metric"], "指标名"): fields["value"]}
    else:
        values = {k: v for k, v in fields.items() if k not in META_KEYS}
    if not values or len(values) > 32:
        raise InvalidResult("每条结果须包含 1 至 32 项实测指标。")
    metrics = {}
    for key, value in values.items():
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        metric = key.upper()
        if (not METRIC.fullmatch(metric) or metric.startswith("_") or metric in metrics
                or metric == "PAPER_REPORTED" or UNSAFE_KEY.search(metric)):
            raise InvalidResult("指标名称无效或重复。")
        metrics[metric] = _number(value, metric)
    if not metrics:
        raise InvalidResult("每条结果至少要有一项实测指标。")
    row = {"model": model, "dataset": dataset, "metrics": metrics, "config": row_config, "file": file}
    if not live and fields.get("run_id") not in (None, ""):
        row["replicate_key"] = hashlib.sha256(str(fields["run_id"]).strip().encode()).hexdigest()
    elif not live and re.fullmatch(r"[0-9a-f]{64}", str(fields.get("replicate_key", ""))):
        row["replicate_key"] = fields["replicate_key"]
    return row


def common_config(rows):
    if not rows:
        return {}
    return {k: v for k, v in rows[0]["config"].items()
            if all(k in r["config"] and r["config"][k] == v for r in rows[1:])}


def _merge(records, row):
    key = row["model"], row["dataset"]
    existing = records.get(key)
    if existing is None:
        records[key] = row
        return
    overlap = existing["metrics"].keys() & row["metrics"].keys()
    if overlap or existing["config"] != row["config"] or existing.get("replicate_key") != row.get("replicate_key"):
        raise InvalidResult(f"{key[0]} / {key[1]} 指标重复或配置冲突。请区分比较对象名或只保留最终结果。")
    if len(existing["metrics"]) + len(row["metrics"]) > 32:
        raise InvalidResult("每组最多支持 32 个指标。")
    existing["metrics"].update(row["metrics"])
    if row["file"] != existing["file"]:
        existing["file"] = file_name(existing["file"] + "、" + row["file"])


def collect(files, model="", dataset=""):
    """Read only supplied text. No path provided by an HTTP client is opened here."""
    model = label(model, "比较对象名", optional=True)
    dataset = label(dataset, "分组", optional=True)
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
        raise InvalidResult(f"请选择 1 至 {MAX_FILES} 个实验文件。")
    texts, configs = {}, {}
    total = 0
    for item in files:
        if not isinstance(item, dict) or not isinstance(item.get("content"), str):
            raise InvalidResult("每个文件需提供文件名和 UTF-8 文本。")
        path = file_name(item.get("name"))
        if path in texts:
            raise InvalidResult(f"文件名 {path} 重复，请保留相对目录。")
        raw = item["content"]
        total += len(raw.encode())
        if total > MAX_BYTES:
            raise InvalidResult("文件总大小不能超过 8 MiB。")
        if "\x00" in raw or "\ufffd" in raw:
            raise InvalidResult(f"{path} 请使用 UTF-8 编码的文本文件。")
        texts[path] = raw.lstrip("\ufeff")
        source = PurePosixPath(path)
        if source.name.lower() in {"args.json", "config.json"}:
            try:
                obj = _json(texts[path])
                if not isinstance(obj, dict) or "metrics" in obj or "rows" in obj:
                    continue
                if source.parent in configs:
                    raise InvalidResult("同一目录只能有一份 config.json 或 args.json。")
                configs[source.parent] = _config(obj)
                texts[path] = None
            except InvalidResult as exc:
                raise InvalidResult(f"{path} · {exc}") from exc

    records = {}
    count = 0
    for path, raw in texts.items():
        if raw is None:
            continue
        config = configs.get(PurePosixPath(path).parent, {})
        line = 0
        try:
            for line, entry in _entries(path, raw):
                count += 1
                if count > MAX_ROWS:
                    raise InvalidResult(f"每批最多 {MAX_ROWS} 条结果。")
                row = normalize_record(entry, path, config, model, dataset)
                _merge(records, row)
            if not line:
                raise InvalidResult("没有可读取的实验结果，请检查指标名和数值。")
        except InvalidResult as exc:
            location = f"第 {line} 条 · " if line else ""
            raise InvalidResult(f"{path} · {location}{exc}") from exc
    if not records:
        raise InvalidResult("只有配置文件，请一并选择包含实测指标的文件。")
    rows = list(records.values())
    return {"files": list(texts), "rows": rows, "config": common_config(rows)}


def _candidates(source):
    if source.is_file():
        yield source
        return
    for folder, dirs, files in os.walk(source, followlinks=False):
        dirs[:] = sorted(name for name in dirs if not name.startswith("."))
        for name in sorted(files):
            if not name.startswith("."):
                yield Path(folder) / name


def _local_files(source, target):
    if source.is_symlink() or not source.exists():
        raise InvalidResult("请选择确实存在的常规文件或目录。")
    root = source.resolve() if source.is_dir() else source.parent.resolve()
    files = []
    size = 0
    for path in _candidates(source):
        if path.is_symlink() or not path.is_file() or path.suffix.lower() not in SUFFIXES:
            continue
        full = path.resolve()
        if not full.is_relative_to(root) or full == target:
            continue
        rel = full.relative_to(root)
        if any(part.startswith(".") for part in rel.parts):
            continue
        if size + full.stat().st_size > MAX_BYTES or len(files) >= MAX_FILES:
            raise InvalidResult("请缩小目录范围，最多支持 64 份文件、合计 8 MiB。")
        with full.open("rb") as stream:
            content = stream.read(MAX_BYTES - size + 1)
        size += len(content)
        if size > MAX_BYTES:
            raise InvalidResult("文件总大小不能超过 8 MiB。")
        files.append({"name": rel.as_posix(), "content": content.decode("utf-8-sig")})
    return files


def main():
    parser = argparse.ArgumentParser(description="采集明确指定的实验文件或目录并导出通用 JSON。")
    parser.add_argument("source", type=Path, help="结果文件或目录")
    parser.add_argument("--output", "-o", type=Path, help="输出 JSON 文件，默认写到标准输出")
    parser.add_argument("--model", default="", help="文件未标注比较对象时补填")
    parser.add_argument("--dataset", default="", help="文件未标注分组时补填")
    parser.add_argument("--name", help="实验名称")
    parser.add_argument("--type", choices=TYPES, default="main")
    args = parser.parse_args()
    try:
        files = _local_files(args.source, args.output.resolve() if args.output else None)
        data = collect(files, args.model, args.dataset)
        data.update(name=label(args.name or args.source.resolve().stem, "实验名称"), type=args.type)
        encoded = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
        if len(encoded.encode()) > MAX_BYTES:
            raise InvalidResult("结果包超过 8 MiB，请拆分后重试。")
        if args.output:
            with args.output.open("x", encoding="utf-8") as stream:
                stream.write(encoded + "\n")
        else:
            sys.stdout.write(encoded + "\n")
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
