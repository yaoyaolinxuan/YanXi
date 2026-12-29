"""Descriptive comparisons of explicit, local measurements. Never runs an experiment."""
from collections import Counter, defaultdict
import json
import math
import re
from statistics import mean, stdev

from scripts.collect_experiments import CONFIG_KEYS

from .materials import Problem


# An epoch index and the requested number of training epochs need not be equal.
AXES = ("pred_len", "seq_len", "steps", "step", "epoch", "epochs")
ALIASES = {"prediction_length":"pred_len", "horizon":"pred_len", "input_length":"seq_len",
           "context_length":"seq_len", "global_step":"step", "train_steps":"steps", "train_epochs":"epochs",
           "random_seed":"seed", "random_state":"seed", "batch":"batch_size", "learning_rate":"lr"}
VISIBLE = set(AXES) | {"sample_size", "sample_count", "duration", "duration_days", "interval", "year",
                       "replicates", "n", "样本量", "重复次数", "年份", "观测时长",
                       "seed", "lr", "batch_size", "dropout", "split", "scale", "layers", "optimizer",
                       "label_len", "d_model", "n_heads", "weight_decay", "patience", "max_epochs", "recipe",
                       "d_ff", "e_layers", "d_layers", "enc_in", "dec_in", "c_out", "features", "frequency"}
UNITS = {"unit", "units", "metric_unit", "metric_units"}


def _unknown(value):
    if isinstance(value, dict):
        return not value or any(_unknown(x) for x in value.values())
    if isinstance(value, list):
        return not value or any(_unknown(x) for x in value)
    return value is None or (isinstance(value, str) and value.strip().casefold() in
                             {"", "?", "-", "—", "unknown", "null", "n/a", "na", "未知", "未标注"})


def _integer(value, minimum=1):
    if type(value) is float and math.isfinite(value) and value.is_integer():
        value = int(value)
    if re.fullmatch(r"\d{1,16}", str(value)) and minimum <= int(value) <= 2**53-1:
        return int(value)
    return None


def _legacy_settings(row):
    # Older CSV snapshots stored fields such as STEPS or BATCH as scores.
    # Reclassify only named configuration keys in the read-only projection.
    metrics, config = {}, dict(row["config"])
    for k, v in row["metrics"].items():
        if k.lower() in CONFIG_KEYS:
            name = k.lower()
            if name in config and config[name] != v:
                config[name] = None
            else:
                config[name] = v
        else:
            metrics[k] = v
    return {**row, "config":config, "metrics":metrics}


def _settings(row):
    config, problems = row["config"], []
    result = {}
    for key, value in config.items():
        key = key.casefold() if key.casefold() in CONFIG_KEYS else key
        name = ALIASES.get(key, key)
        if name in ("model","dataset") and value == row[name]:
            continue
        if name in AXES or name == "seed":
            n = _integer(value, 0 if name in ("step", "epoch", "seed") else 1)
            if n is None:
                problems.append("数值参数未知")
                value = None
            else:
                value = n
        if name in result and result[name] != value:
            problems.append("配置中同义参数冲突")
        result[name] = value
    return result, problems


def _unit(config, metric):
    explicit = set()
    for field in UNITS.intersection(config):
        raw = config[field]
        units = [v for k,v in raw.items() if k.upper() == metric] if isinstance(raw,dict) else [raw]
        for unit in units:
            if not isinstance(unit, str) or _unknown(unit) or not re.fullmatch(r"[\w%‰°²³·/ .^()-]{1,32}", unit):
                return ""
            explicit.add(unit.strip())
    if "%" in metric:
        explicit.add("%")
    if len(explicit) == 1:
        return explicit.pop()
    if not explicit and not UNITS.intersection(config) and config.get("scale") == "train z-score" and metric in ("MSE","MAE","RMSE"):
        return "标准化误差平方" if metric == "MSE" else "标准化误差"
    return ""


def _public(config):
    return {k:v for k,v in config.items() if k in VISIBLE and (
            type(v) is int and abs(v) <= 2**53-1 or type(v) is float and math.isfinite(v) or
            isinstance(v, str) and re.fullmatch(r"[\w. +%-]{1,48}", v))}


def _point(rows, model, x, indices, origins):
    point = {"model":model, "x":x, "value":None, "sd":None, "n":0, "rows":[], "note":""}
    seeds, sources = {}, {}
    for i in indices:
        row = rows[i]
        if row["value"] is None:
            row["note"] = "缺少该指标"
            continue
        seed = row["params"].get("seed")
        source = origins[i]
        if source and source in sources:
            if rows[sources[source]]["value"] == row["value"]:
                row["note"] = f"与第 {sources[source]+1} 行来自同一运行，已排除"
                continue
            point["note"] = "同一运行结果冲突，无法确认独立重复"
        if source:
            sources[source] = i
        if seed in seeds:
            if rows[seeds[seed]]["value"] == row["value"]:
                row["note"] = f"与第 {seeds[seed]+1} 行重复，已排除"
                continue
            point["note"] = "同一种子结果冲突" if seed is not None else "未记录种子，无法确认独立重复"
        seeds[seed] = i
        point["rows"].append(i)
    if len(point["rows"]) > 1 and None in seeds:
        point["note"] = "缺少随机种子，无法确认独立重复"
    if point["note"]:
        for i in point["rows"]:
            rows[i]["note"] = point["note"]
    elif point["rows"]:
        values = [rows[i]["value"] for i in point["rows"]]
        point.update(value=mean(values), n=len(values))
        if len(values) > 1:
            try:
                point["sd"] = stdev(values)
            except OverflowError:
                point["note"] = "样本标准差超出范围"
    else:
        point["note"] = "缺少该指标"
    return point


def analyze(cards, metric, axis):
    selected, excluded = [], []
    for card in cards:
        if card["source"] != "import" or not card["rows"] or card["status"] != "completed":
            excluded.append({"id":card["id"], "reason":"未完成或缺少实测指标"})
            continue
        for row_num, original in enumerate(card["rows"], 1):
            row = _legacy_settings(original)
            config, issues = _settings(row)
            selected.append((card, row_num, row, config, issues))
    metrics = list(dict.fromkeys(m for _,_,row,_,_ in selected for m in row["metrics"]))
    axes = [k for k in AXES if any(type(cfg.get(k)) is int and cfg[k] >= 0 for _,_,_,cfg,_ in selected)]
    if not metrics:
        raise Problem(422, "empty_selection", "所选记录中没有成功的实测结果。")
    if metric == "":
        metric = metrics[0]
    if metric not in metrics or (axis != "" and axis not in axes):
        raise Problem(422, "invalid_comparison", "请选择所选结果中实际记录的指标与有序参数。")
    versions = Counter(c["id"] for c in cards)
    rows, origins, groups, buckets = [], [], {}, defaultdict(lambda: defaultdict(list))
    for card, row_num, row, cfg, issues in selected:
        unit = _unit(cfg, metric)
        if _unknown(row["dataset"]) or _unknown(row["model"]):
            issues.append("分组或比较对象未知")
        if not unit:
            issues.append("单位未知或有冲突")
        if versions[card["id"]] > 1:
            issues.append("同一实验的不同版本分开显示")
        x = cfg.get(axis) if axis else None
        if axis and (type(x) is not int or x < 0):
            x = None
            issues.append("缺少有效横轴值")
        settings = {k:v for k,v in cfg.items() if k not in UNITS and k not in {axis, "seed"}}
        if not settings or _unknown(settings):
            issues.append("关键配置未知")
        signature = json.dumps(settings, sort_keys=True, ensure_ascii=False)
        key = (row["dataset"], unit, signature, len(rows) if issues else None)
        if key not in groups:
            groups[key] = {"number":len(groups)+1, "dataset":row["dataset"], "unit":unit,
                           "params":_public(settings), "reason":"、".join(dict.fromkeys(issues)),
                           "comparable":not issues}
        group = groups[key]
        buckets[key][x,row["model"]].append(len(rows))
        origins.append(row.get("replicate_key"))
        rows.append({"id":card["id"], "version":card["version"], "name":card["name"],
                     "source":card["source"], "file":row["file"],
                     "row":row_num, "dataset":row["dataset"], "model":row["model"],
                     "group":group["number"], "unit":unit, "x":x, "params":_public(cfg),
                     "value":row["metrics"].get(metric), "note":""})
    varying = sorted(k for k in VISIBLE if len({g["params"].get(k) for g in groups.values()}) > 1)
    for key, group in groups.items():
        group["points"] = [_point(rows, model, x, indices, origins) for (x,model),indices in sorted(
            buckets[key].items(), key=lambda entry: (entry[0][0] is None, *entry[0]))]
        if len(groups)>1 and not group["reason"]:
            group["reason"] = "按研究分组、单位和固定配置分别展示，组间不合并"
            if varying:
                group["reason"] += "。有差异的参数包括 " + "、".join(varying)
    return {"metric":metric, "metrics":metrics, "axis":axis, "axes":axes,
            "rows":rows, "groups":list(groups.values()), "excluded":excluded}
