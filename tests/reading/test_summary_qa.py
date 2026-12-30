import json
import sys
from unittest.mock import Mock

import pytest

from backend.reading import components, qa, store, summary


PAPER = {"id": "arxiv:2310.06625", "short_name": "口述史"}
BLOCKS = [
    {"id": "p1-b1", "kind": "text", "en": "Variates are tokens. Each token embeds one series.",
     "zh": "译文中的数字 888", "notes": []},
    {"id": "p2-b1", "kind": "table", "en": "Lookback 96. MSE .386. Improvement 38.6. Gain 5%.",
     "zh": "", "notes": []},
    {"id": "p2-b2", "kind": "text", "en": "Other settings: 196, 0.3867, 12 epochs.",
     "zh": "", "notes": []},
]


def item(field, text, *sources):
    return {"field": field, "text": text, "sources": list(sources)}


def initial_items():
    return [
        item("problem", "研究多变量预测。", "p1-b1"),
        item("method", "将每个变量作为 token。", "p1-b1"),
        item("novelty", "对变量进行嵌入。", "p1-b1"),
        item("result", "回看窗口 96，MSE 为 0.386，提升 38.6%。", "p2-b1", "p9-b9"),
        item("cost", "论文未报告", "p9-b9"),
    ]


@pytest.fixture
def stores(monkeypatch, tmp_path):
    monkeypatch.setattr(summary, "ROOT", tmp_path)
    writes = {}
    monkeypatch.setattr(store, "set_summary",
                        lambda paper_id, summary: writes.update(summary=(paper_id, summary)))
    monkeypatch.setattr(store, "upsert_components", lambda cards: writes.update(components=cards))
    monkeypatch.setattr(store, "get_blocks", lambda paper_id: BLOCKS)
    return writes


def output(name):
    path = summary.paper_dir(PAPER["id"]) / name
    return json.loads(path.read_text(encoding="utf-8"))


def test_summary_cleans_sources_and_persists(stores, monkeypatch):
    model = Mock(return_value={"items": initial_items()})
    monkeypatch.setattr(summary, "call_json", model)
    result = summary.summarize(PAPER, BLOCKS)
    model.assert_called_once()
    prompt = model.call_args.args[0]
    assert all(b["en"] in prompt and b["kind"] in prompt and b["id"] in prompt for b in BLOCKS)
    assert "译文中的数字" not in prompt
    assert result["items"][3]["sources"] == ["p2-b1"]
    assert result["items"][4] == item("cost", "论文未报告")
    assert output("summary.json") == result == stores["summary"][1]
    assert stores["summary"][0] == PAPER["id"]


@pytest.mark.parametrize("fixed", [False, True])
def test_summary_repairs_only_failed_item(stores, monkeypatch, fixed):
    rows = initial_items()
    supported = rows[3]
    bad = item("result", "提升 5%，训练 12 轮，MSE 为 0.386。", "p2-b2")
    rows.insert(4, bad)
    repaired = item("result", "提升 5%。", "p2-b1")
    model = Mock(side_effect=[{"items": rows}, {"items": [repaired if fixed else bad]}])
    monkeypatch.setattr(summary, "call_json", model)
    result = summary.summarize(PAPER, BLOCKS)
    assert model.call_count == 2
    feedback = json.loads(model.call_args.args[0].split("校验问题（仅重写以下条目）\n")[1])
    assert len(feedback) == 1 and feedback[0]["original"] == bad
    assert "5%" in feedback[0]["problem"] and "0.386" in feedback[0]["problem"]
    assert result["items"][3] == {**supported, "sources": ["p2-b1"]}
    assert result["items"][4] == (repaired if fixed else item("result", "论文未报告"))
    assert output("summary.json") == result


def test_summary_missing_fields_and_no_source(stores, monkeypatch):
    rows = [item("method", "假引用", "p8-b9")]
    model = Mock(side_effect=[{"items": rows}, {"items": []}])
    monkeypatch.setattr(summary, "call_json", model)
    result = summary.summarize(PAPER, BLOCKS)
    assert result["items"] == [item(f, "论文未报告") for f in summary.FIELDS]


def test_summary_limit_keeps_block_ids():
    blocks = [{**b, "en": b["en"] * 2000} for b in BLOCKS]
    content = summary.block_text(blocks, 60000)
    assert len(content) <= 60000
    assert all(b["id"] in content and b["en"][:20] in content for b in blocks)


@pytest.mark.parametrize("from_disk", [False, True])
def test_qa_cleans_inline_and_list(stores, monkeypatch, from_disk):
    if from_disk:
        directory = summary.paper_dir(PAPER["id"])
        directory.mkdir(parents=True)
        (directory / "blocks.json").write_text(json.dumps(BLOCKS))
        monkeypatch.setattr(store, "get_blocks", lambda paper_id: [])
    model = Mock(return_value={
        "answer": "每个变量是一个 token[p1-b1, p9-b8]。[p9-b9]结果见表[p2-b1]。",
        "sources": ["p1-b1", "p9-b9", "p1-b1"],
    })
    monkeypatch.setattr(qa, "call_json", model)
    question = "变量如何嵌入？"
    assert qa.answer(PAPER["id"], question) == {
        "answer": "每个变量是一个 token[p1-b1]。结果见表[p2-b1]。",
        "sources": ["p1-b1", "p2-b1"],
    }
    model.assert_called_once()
    prompt = model.call_args.args[0]
    assert question in prompt and all(b["en"] in prompt for b in BLOCKS)


def card(canonical, proposed_id, tags, sources):
    return {
        **dict.fromkeys(components.CARD_FIELDS, "论文未报告"),
        "id": proposed_id, "name": canonical, "canonical": canonical,
        "tags": tags, "sources": sources,
    }


def test_qa_without_evidence(stores, monkeypatch):
    monkeypatch.setattr(qa, "call_json", Mock(return_value={
        "answer": "训练需要 40 小时[p9-b9]。", "sources": ["p9-b9"],
    }))
    assert qa.answer(PAPER["id"], "训练耗时多久？") == {"answer": "论文未报告", "sources": []}


def test_components_enforce_contract(stores, monkeypatch):
    rows = [
        card("历史访谈", "oral-history", ["资料采集", "cats", "研究设计", "资料采集"], ["p1-b1", "p4-b5"]),
        card("资料编码", "coding", ["分析方法"], ["p1-b1"]),
        card("归纳", "induction", ["分析方法"], ["p1-b1"]),
    ]
    model = Mock(return_value={"components": rows})
    monkeypatch.setattr(components, "call_json", model)
    result = components.extract(PAPER, BLOCKS)
    model.assert_called_once()
    prefix = result[0]["id"].removesuffix("-oral-history")
    assert prefix.startswith("paper-")
    assert [c["id"] for c in result] == [f"{prefix}-{r['id']}" for r in rows]
    assert result[0]["tags"] == ["资料采集", "研究设计"]
    assert result[0]["sources"] == ["p1-b1"]
    for c in result:
        assert c["origin"] == "extracted" and c["is_new"] is False and c["run_id"] is None
        assert c["paper_id"] == PAPER["id"]
        assert set(c) == set(rows[0]) | {"origin", "is_new", "run_id", "paper_id"}
    assert result == stores["components"] == output("components.json")


def test_method_tags_distinguish_evaluation_and_mechanisms(stores, monkeypatch):
    rows = [card("Gaussian Error Linear Unit (GELU)", "gelu", ["评价与验证"], ["p1-b1"]),
            card("Stochastic Regularizer", "mask", ["评价与验证"], ["p1-b1"]),
            card("GELU robustness evaluation", "test", ["评价与验证"], ["p1-b1"])]
    model = Mock(return_value={"components": rows})
    monkeypatch.setattr(components, "call_json", model)
    result = components.extract(PAPER, BLOCKS)
    assert [c["tags"] for c in result] == [["激活函数"], ["正则化"], ["评价与验证"]]
    schema = model.call_args.args[1]["properties"]["components"]["items"]
    assert schema["properties"]["tags"]["items"]["enum"] == list(components.library_components.tags())
    assert "激活函数" in model.call_args.args[0] and "正则化" in model.call_args.args[0]


@pytest.mark.parametrize("recover", [True, False])
def test_component_retry_without_partial_write(stores, monkeypatch, recover):
    good = card("资料编码", "coding", ["分析方法"], ["p1-b1"])
    bad_tag = card("局部分组", "group", ["bad"], ["p1-b1"])
    bad_source = card("历史访谈", "oral-history", ["资料采集"], ["p0-b0"])
    retry = [good] if recover else [bad_tag]
    model = Mock(side_effect=[{"components": [bad_tag, bad_source]}, {"components": retry}])
    monkeypatch.setattr(components, "call_json", model)
    if recover:
        assert len(components.extract(PAPER, BLOCKS)) == 1
    else:
        with pytest.raises(ValueError, match="未找到"):
            components.extract(PAPER, BLOCKS)
        assert stores == {}
        assert not (summary.paper_dir(PAPER["id"]) / "components.json").exists()
    assert model.call_count == 2


@pytest.mark.parametrize("module", [summary, qa, components])
def test_cli_reads_files_and_seed(stores, monkeypatch, capsys, module):
    directory = summary.paper_dir(PAPER["id"])
    directory.mkdir(parents=True)
    (directory / "blocks.json").write_text(json.dumps(BLOCKS))
    docs = summary.ROOT / "docs"
    docs.mkdir()
    monkeypatch.setattr(store, "SEED", docs / "seed-papers.csv")
    (docs / "seed-papers.csv").write_text("paper_id,short_name\narxiv:2310.06625,Fieldwork\n")
    args = [module.__name__, PAPER["id"]]
    if module is qa:
        args.append("输入是什么？")
        response = {"answer": "原始序列[p1-b1]。", "sources": ["p1-b1"]}
    elif module is summary:
        response = {"items": initial_items()}
    else:
        response = {"components": [
            card("资料编码", "coding", ["分析方法"], ["p1-b1"]),
            card("历史访谈", "oral-history", ["资料采集"], ["p1-b1"]),
        ]}
    model = Mock(return_value=response)
    monkeypatch.setattr(module, "call_json", model)
    monkeypatch.setattr(sys, "argv", args)
    module.main()
    assert json.loads(capsys.readouterr().out)
    assert BLOCKS[0]["en"] in model.call_args.args[0]
