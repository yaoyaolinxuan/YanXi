"""从本地精读论文抽查数字论断与译文，生成 PPT 汇总和人工复核页。"""

import argparse
import hashlib
import json
import random
from collections import Counter
from datetime import datetime
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory

from . import llm, store
from .glossary import PROMPTS, object_schema
from .summary import ROOT, STRING, STRINGS, numeric_tokens


NUMBER_VERDICTS = ("correct", "partial", "wrong")
TRANSLATION_VERDICTS = ("accurate", "minor", "error")
SOURCE_LABELS = {"original": "原文数字", "derived": "推算数字", "unsupported": "无出处"}
NUMBER_SCHEMA = object_schema({
    "verdict": {"type": "string", "enum": list(NUMBER_VERDICTS)}, "reason": STRING,
    "derivations": {"type": "array", "items": object_schema({
        "index": {"type": "integer"}, "category": {"type": "string", "enum": ["derived", "unsupported"]},
        "reason": STRING,
    })},
})
TRANSLATION_SCHEMA = object_schema({
    "verdict": {"type": "string", "enum": list(TRANSLATION_VERDICTS)}, "reason": STRING,
    "issues": STRINGS,
})


def load_candidates(root, paper_id, include_numbers):
    directory = root / "data/papers" / store.paper_folder(paper_id)
    blocks = json.loads((directory / "blocks.json").read_text(encoding="utf-8"))
    blocks.sort(key=lambda b: (b["page"], int(b["id"].rsplit("-b", 1)[1])))
    evidence = {}
    for index, b in enumerate(blocks):
        evidence[b["id"]] = {
            **{k: b[k] for k in ("id", "kind", "en", "img")},
            "previous_en": blocks[index - 1]["en"] if index > 0 else "",
            "next_en": blocks[index + 1]["en"] if index + 1 < len(blocks) else "",
        }
    numbers, translations = [], []

    def add_claim(text, ids, origin):
        if next(numeric_tokens(text, claims=True), None) is not None:
            numbers.append({"paper_id": paper_id, "origin": origin, "text": text,
                            "sources": ids, "evidence": [evidence[i] for i in ids if i in evidence]})

    if include_numbers and (directory / "summary.json").is_file():
        summary = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
        for i, item in enumerate(summary["items"], 1):
            add_claim(item["text"], item["sources"], f"摘要 {item['field']} 第 {i} 项")
    for b in blocks:
        if include_numbers:
            for i, note in enumerate(b["notes"], 1):
                add_claim(note["body"], [b["id"]], f"解读第 {i} 条")
        if b["kind"] == "text" and b["zh"].strip() and len(b["en"].strip()) >= 200:
            translations.append({"paper_id": paper_id, "origin": "译文", "text": b["zh"],
                                 "sources": [b["id"]], "evidence": [evidence[b["id"]]]})
    return numbers, translations


def sample_papers(pools, count, rng, label):
    available = sum(map(len, pools))
    if count < 0 or count > available:
        raise ValueError(f"{label}请求 {count} 条，可用 {available} 条")
    # 每轮每篇最多取一条，篇内无放回；残缺轮也随机决定论文先后。
    groups = [rng.sample(pool, len(pool)) for pool in pools if pool]
    selected = []
    while len(selected) < count:
        rng.shuffle(groups)
        for group in groups[:count - len(selected)]:
            selected.append(group.pop())
        groups = [group for group in groups if group]
    return selected


def source_numbers(sample):
    evidence = sample["evidence"]
    values = {value for b in evidence for _, value in numeric_tokens(b["en"])}
    # 入池沿用原有论断筛选；入选后逐次核对所有数字，包括个位数和重复值。
    return [{"index": i, "number": raw, "category": "original" if value in values else "unsupported"}
            for i, (raw, value) in enumerate(numeric_tokens(sample["text"]), 1)]


def judge_number(sample, prompt, root):
    numbers = source_numbers(sample)
    pending = [{"index": n["index"], "number": n["number"]} for n in numbers
               if n["category"] != "original" and sample["evidence"]]
    images = {}
    for b in sample["evidence"]:
        if b["kind"] in ("figure", "table") and b["img"] and (root / b["img"]).is_file():
            images[b["id"]] = root / b["img"]
    payload = {"claim": sample["text"], "sources": sample["sources"],
               "blocks": [{k: b[k] for k in ("id", "kind", "en", "previous_en", "next_en")}
                          for b in sample["evidence"]],
               "image_ids": list(images), "pending_numbers": pending}
    judgment = llm.call_json(prompt + json.dumps(payload, ensure_ascii=False), NUMBER_SCHEMA,
                             images=list(images.values()), effort="medium")
    derivations = judgment["derivations"]
    if sorted(d["index"] for d in derivations) != [n["index"] for n in pending]:
        raise ValueError("模型返回的推算判断与待核数字序号不符")
    for d in derivations:
        numbers[d["index"] - 1].update(category=d["category"], reason=d["reason"])
    known = {b["id"] for b in sample["evidence"]}
    check = {
        "numbers": numbers, "missing_sources": [i for i in sample["sources"] if i not in known],
        "valid": bool(numbers) and all(n["category"] == "original" for n in numbers),
        "valid_including_derived": bool(numbers) and all(n["category"] in ("original", "derived")
                                                         for n in numbers),
    }
    return {**sample, "verdict": judgment["verdict"], "reason": judgment["reason"],
            "image_ids": list(images), "source_check": check}


def judge_translation(sample, prompt):
    block = sample["evidence"][0]
    payload = {k: block[k] for k in ("previous_en", "en", "next_en")}
    payload["zh"] = sample["text"]
    judgment = llm.call_json(prompt + json.dumps(payload, ensure_ascii=False), TRANSLATION_SCHEMA,
                             effort="medium")
    return {**sample, **judgment}


def metrics(numbers, translations):
    n = Counter(row["verdict"] for row in numbers)
    t = Counter(row["verdict"] for row in translations)
    valid = sum(row["source_check"]["valid"] for row in numbers)
    inclusive = sum(row["source_check"]["valid_including_derived"] for row in numbers)
    categories = Counter(numeric["category"] for row in numbers for numeric in row["source_check"]["numbers"])
    return {
        "numbers": len(numbers), "translations": len(translations),
        "number_counts": {v: n[v] for v in NUMBER_VERDICTS},
        "translation_counts": {v: t[v] for v in TRANSLATION_VERDICTS},
        "valid_sources": valid, "valid_sources_including_derived": inclusive,
        "unsupported_claims": len(numbers) - inclusive,
        "source_number_counts": {category: categories[category] for category in SOURCE_LABELS},
        "number_accuracy": n["correct"] / len(numbers) if numbers else None,
        "source_validity": valid / len(numbers) if numbers else None,
        "source_validity_including_derived": inclusive / len(numbers) if numbers else None,
        "translation_accuracy": (t["accurate"] + t["minor"]) / len(translations) if translations else None,
    }


def rate(value):
    return "无样本" if value is None else f"{value:.1%}"


def source_summary(m):
    return [
        f"出处有效率（严格） {rate(m['source_validity'])}（{m['valid_sources']}/{m['numbers']}）。"
        "论断中每个数字均出现在所引块英文中。",
        f"出处有效率（含正确推算） {rate(m['source_validity_including_derived'])}"
        f"（{m['valid_sources_including_derived']}/{m['numbers']}）。每个数字均有原文或正确推算支持。",
        f"无出处的论断 {m['unsupported_claims']} 条。任一数字缺少出处即计一条。",
    ]


def render_report(result):
    m = result["metrics"]
    n, t = m["number_counts"], m["translation_counts"]
    lines = [
        "# 论文阅读工作台 · 准确性抽查", "",
        f"抽查时间 {result['time']}　随机种子 {result['seed']}。由模型初判，需人工复核。", "",
        f"- 数字正确率 **{rate(m['number_accuracy'])}**（correct {n['correct']}/{m['numbers']}，"
        f"partial {n['partial']}，wrong {n['wrong']}）。",
        *["- " + line for line in source_summary(m)],
        f"- 译文准确率 **{rate(m['translation_accuracy'])}**（accurate {t['accurate']} + minor {t['minor']}，"
        f"共 {t['accurate'] + t['minor']}/{m['translations']}，error {t['error']}）。", "",
        "| 论文 | 数字论断 | 译文 |", "| --- | ---: | ---: |",
    ]
    for paper in result["papers"]:
        lines.append(f"| {paper['name']} | {paper['numbers']} | {paper['translations']} |")
    return "\n".join(lines) + "\n"


def review_row(row, name, output):
    images, english = [], []
    for b in row["evidence"]:
        label = escape(b["id"])
        english.append(f"<p><b>本块 {label}</b><br>{escape(b['en'])}</p>")
        english.append("<details><summary>前后文</summary>")
        for key, title in (("previous_en", "上一块"), ("next_en", "下一块")):
            english.append(f"<p><b>{title}</b><br>{escape(b[key]) or '无'}</p>")
        english.append("</details>")
        if b["img"]:
            path = output.parent.parent / b["img"]
            if path.is_file():
                url = escape(path.relative_to(output, walk_up=True).as_posix())
                images.append(f'<a href="{url}"><img loading="lazy" src="{url}" alt="{label}"></a>')
                continue
        images.append(f"<p>{label} 缺少截图</p>")
    detail = [escape(row["reason"]), *map(escape, row.get("issues", []))]
    if "source_check" in row:
        check = row["source_check"]
        if not row["sources"]:
            detail.append("未标注出处")
        if check["missing_sources"]:
            detail.append("缺失块 " + escape("、".join(check["missing_sources"])))
        for n in check["numbers"]:
            detail.append(f"{escape(n['number'])} · {SOURCE_LABELS[n['category']]} {escape(n.get('reason', ''))}")
    # 证据、论断或模型意见变化后，需要重新复核。
    key = hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return (
        f"<tr><td>{escape(name)}<br>{escape(row['paper_id'])}</td>"
        f"<td>{escape('、'.join(row['sources'])) or '无'}</td><td>{''.join(images) or '无'}</td>"
        f"<td lang=\"en\">{''.join(english) or '无'}</td>"
        f"<td><b>{escape(row['origin'])}</b><p>{escape(row['text'])}</p></td>"
        f"<td><b>{escape(row['verdict'])}</b><p>{'<br>'.join(detail)}</p></td>"
        f'<td><select aria-label="人工结论" data-key="reading-audit-{key}">'
        '<option value="">待复核</option><option>同意</option><option>不同意</option></select></td></tr>'
    )


def render_review(result, output):
    names = {p["paper_id"]: p["name"] for p in result["papers"]}
    parts = ['''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>准确性抽查复核</title>
<style>body{font:15px/1.55 system-ui,sans-serif;margin:1.5rem;color:#182532}table{width:100%;
border-collapse:collapse}th,td{padding:.55rem;text-align:left;vertical-align:top;border:1px solid #bcc6cc}
th{background:#edf2f5}td{overflow-wrap:anywhere}td p{white-space:pre-wrap}img{width:128px;max-width:100%}
td:nth-child(4),td:nth-child(5){width:23%}</style><body><h1>准确性抽查复核</h1>''',
             f"<p>{escape(result['time'])}　由模型初判，需人工复核。点击截图可查看原图。</p>"]
    parts.extend(f"<p>{line}</p>" for line in source_summary(result["metrics"]))
    for field, title in (("numbers", "数字论断"), ("translations", "译文")):
        parts.append(f"<h2>{title}（{len(result[field])}）</h2><table><thead><tr>")
        parts.extend(f"<th>{h}</th>" for h in ("论文", "块 ID", "原文截图", "英文原文", title, "判断及理由", "人工结论"))
        parts.append("</tr></thead><tbody>")
        parts.extend(review_row(r, names[r["paper_id"]], output) for r in result[field])
        parts.append("</tbody></table>")
    parts.append('''<p id="status" role="status"></p><script>
for (const field of document.querySelectorAll('select[data-key]')) {
  const key = field.dataset.key;
  function unavailable() { document.getElementById('status').textContent = '浏览器无法保存人工结论。'; }
  try { field.value = localStorage.getItem(key) || ''; } catch { unavailable(); }
  field.addEventListener('change', () => {
    try { localStorage.setItem(key, field.value); } catch { unavailable(); }
  });
}
</script></body></html>''')
    return "\n".join(parts)


def run_audit(root, seed=2026, numbers=30, translations=30):
    rng = random.Random(seed)
    ids = []
    for file in sorted((root / "data/papers").glob("*/blocks.json")):
        blocks = json.loads(file.read_text(encoding="utf-8"))
        pid = blocks[0].get("paper_id") if blocks else None
        if pid and store.paper_folder(pid) == file.parent.name:
            ids.append(pid)
    pools = [load_candidates(root, paper_id, numbers > 0) for paper_id in ids]
    claims = sample_papers([p[0] for p in pools], numbers, rng, "数字论断")
    passages = sample_papers([p[1] for p in pools], translations, rng, "译文")
    papers = [{"paper_id": pid, "name": pid,
               "numbers": sum(r["paper_id"] == pid for r in claims),
               "translations": sum(r["paper_id"] == pid for r in passages)} for pid in ids]
    number_prompt = (PROMPTS / "audit_number.md").read_text(encoding="utf-8") + "\n"
    translation_prompt = (PROMPTS / "audit_translation.md").read_text(encoding="utf-8") + "\n"
    judged = [judge_number(s, number_prompt, root) for s in claims]
    translated = [judge_translation(s, translation_prompt) for s in passages]
    result = {"time": datetime.now().astimezone().isoformat(timespec="seconds"), "seed": seed,
              "papers": papers, "numbers": judged, "translations": translated,
              "metrics": metrics(judged, translated)}
    output = root / "data/audit"
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output) as temp:
        for name, content in (("report.md", render_report(result)),
                              ("review.html", render_review(result, output)),
                              ("results.json", json.dumps(result, ensure_ascii=False, indent=2))):
            (Path(temp) / name).write_text(content, encoding="utf-8")
        for path in Path(temp).iterdir():
            path.replace(output / path.name)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=2026, help="抽样种子")
    parser.add_argument("--numbers", type=int, default=30, help="数字论断数")
    parser.add_argument("--translations", type=int, default=30, help="译文段数")
    args = parser.parse_args()
    try:
        run_audit(ROOT, args.seed, args.numbers, args.translations)
    except (FileNotFoundError, ValueError) as exc:
        parser.exit(1, f"抽查未完成：{exc}\n")
    print("抽查结果已写入 data/audit/。由模型初判，需人工复核。")


if __name__ == "__main__":
    main()
