"""Read-only result analysis with hand-computed fixtures, no training or model calls."""
import json

import pytest

from backend.library import experiments
from backend.library.materials import Problem


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "experiments.sqlite3"
    experiments.initialize(path)
    return path


def record(db, value=.30, *, model="Baseline", dataset="Power", seed=1, x=96, unit="kW²",
           name=None, previous=None, metrics=None, config=None):
    settings = {"seq_len":336, "pred_len":x, "batch_size":32, "split":"test"}
    if seed is not None:
        settings["seed"] = seed
    if unit:
        settings["unit"] = unit
    settings.update(config or {})
    row = dict(model=model, dataset=dataset, config=settings, metrics=metrics or {"MSE":value})
    data = {"files":[{"name":"scores.json","content":json.dumps(row)}],
            "name":name or f"{model} · {x} · {seed}"}
    if previous:
        data["version"] = previous["version"]
    return experiments._store(db, data, previous and previous["id"])


def compare(db, *cards, metric="MSE", axis="pred_len"):
    body = {"records":[{"id":c["id"],"version":c["version"]} for c in cards],
            "metric":metric, "axis":axis}
    status, result = experiments.route(db, "POST", ["compare"], {}, body)
    assert status == 200
    return result


def test_replicates_direction_ties_and_real_axis(db):
    cards = [record(db, .52, x=192), record(db, .30), record(db, .34, seed=2),
             record(db, .32, model="Model B"), record(db, .60, model="Model B", x=192)]
    original = experiments.list_experiments(db)
    result = compare(db, *cards, cards[0])
    assert len(result["rows"]) == 5
    assert result["axes"] == ["pred_len", "seq_len"]
    group, = result["groups"]
    assert group["dataset"] == "Power" and group["unit"] == "kW²"
    first, second, *_ = group["points"]
    assert first["x"] == second["x"] == 96 and first["value"] == second["value"] == .32
    assert first["model"] == "Baseline" and first["n"] == 2 and first["rows"] == [1,2]
    assert first["sd"] == pytest.approx(.02828427124746)
    assert second["n"] == 1 and second["sd"] is None
    assert result["rows"][0]["params"]["batch_size"] == 32
    assert len(compare(db, *cards, axis="")["groups"]) == 2
    assert experiments.list_experiments(db) == original


def test_incompatible_and_unknown_settings_remain_separate(db):
    cards = [record(db), record(db, seed=2, config={"seq_len":720}),
             record(db, seed=3, config={"batch_size":16}), record(db, seed=4, dataset="Wind"),
             record(db, seed=5, unit="MW²"), record(db, seed=6, unit=""),
             record(db, seed=7, unit=""), record(db, seed=8, config={"split":None}),
             record(db, seed=9, config={"split":None})]
    result = compare(db, *cards)
    assert len(result["groups"]) == len(cards)
    assert all(g["points"][0]["n"] == 1 for g in result["groups"])
    reasons = " ".join(g["reason"] for g in result["groups"])
    assert all(label in reasons for label in ["单位", "配置", "研究分组", "未知"])
    assert all(g["reason"] for g in result["groups"][5:])


def test_data_without_condition_or_unit_cannot_be_pooled(db):
    cards = [experiments._store(db, {"files":[{"name":"old.csv","content":
             f"model,dataset,MSE,seed\nM,D,{v},{s}"}]}) for s,v in [(1,.3),(2,.34)]]
    result = compare(db, *cards, axis="")
    assert not result["axes"] and len(result["groups"]) == 2
    assert all("配置" in g["reason"] and "单位" in g["reason"] for g in result["groups"])


@pytest.mark.parametrize("axis", ["id", "version", "created_at", "dataset", "seed", "split", "epochs", "hash", 1])
def test_forbid_fake_or_absent_axes(db, axis):
    with pytest.raises(Problem) as caught:
        compare(db, record(db), axis=axis)
    assert caught.value.status == 422


def test_missing_metric_and_real_zero(db):
    base = record(db, 0)
    missing = record(db, x=192, metrics={"MAE":.25})
    final = record(db, x=336)
    result = compare(db, base, missing, final)
    assert sorted(result["metrics"]) == ["MAE","MSE"]
    assert [r["value"] for r in result["rows"]] == [0,None,.3]
    points = result["groups"][0]["points"]
    assert [(p["x"],p["value"],p["n"]) for p in points] == [(96,0,1),(192,None,0),(336,.3,1)]
    with pytest.raises(Problem):
        compare(db, base, metric="UNSEEN")


def test_equal_seed_reimports_and_conflicting_runs_are_never_independent(db):
    first, duplicate = record(db), record(db)
    result = compare(db, first, duplicate, record(db, .34, seed=2))
    point, = result["groups"][0]["points"]
    assert point["n"] == 2 and point["value"] == .32 and point["rows"] == [0,2]
    assert "重复" in result["rows"][1]["note"]
    conflicting = compare(db, first, record(db,.42))
    point, = conflicting["groups"][0]["points"]
    assert point["n"] == 0 and point["value"] is None and "种子" in point["note"]
    absent = compare(db, record(db,.3,seed=None), record(db,.35,seed=None))
    assert all(p["n"] < 2 for g in absent["groups"] for p in g["points"])


def test_explicit_versions_are_separate_and_traceable(db):
    v1 = record(db)
    v2 = record(db,.34,seed=2,previous=v1)
    data = compare(db, v1, v2)
    assert [row["version"] for row in data["rows"]] == [1,2]
    assert len(data["groups"]) == 2 and all("版本" in g["reason"] for g in data["groups"])
    assert compare(db, v1)["rows"][0]["value"] == .30
    with pytest.raises(Problem):
        compare(db, dict(v1,version=3))


def test_csv_units_and_training_steps_are_not_scores(db):
    cards = [experiments._store(db, {"files":[{"name":"scores.csv","content":
             f"model,dataset,seed,steps,lr,unit,ACC\nNet,D,1,{step},0.01,%,{value}"}]})
             for step,value in [(100,81),(200,83)]]
    result = compare(db, *cards, metric="ACC", axis="steps")
    assert result["metrics"] == ["ACC"] and result["axes"] == ["steps"]
    assert [p["x"] for p in result["groups"][0]["points"]] == [100,200]
    assert result["groups"][0]["unit"] == "%"


@pytest.mark.parametrize("payload", [{}, {"records":[]}, {"records":[{}]}, {"records":[None]},
    {"records":[{"id":"exp-invalid","version":1}]}, {"records":[{"id":"run-1","version":0}]}])
def test_bad_inputs_and_omitted_version_never_result_in_implicit_selection(db,payload):
    with pytest.raises(Problem) as caught:
        experiments.route(db, "POST", ["compare"], {}, payload)
    assert caught.value.status in (404,422)


def test_csv_unknown_values_and_shared_source_are_not_independent(db):
    def csv_card(batch, value, seed, rid=""):
        return experiments._store(db, {"files":[{"name":"scores.csv","content":
            f"model,dataset,MSE,MAE,seed,batch,unit,seq_len,pred_len,run_id\nM,D,{value},,{seed},{batch},kW²,336,96,{rid}"}]})
    first = csv_card(32,.30,1,"one-source")
    other = csv_card(64,.34,2)
    result = compare(db, first, other)
    assert len(result["groups"]) == 2 and result["metrics"] == ["MSE"]
    repeat = compare(db, first, csv_card(32,.34,2,"one-source"))
    assert repeat["groups"][0]["points"][0]["n"] < 2
    assert "one-source" not in json.dumps(repeat)
    for field in ({"model":"未知"},{"dataset":"unknown"},{"config":{"units":{"MSE":"kW²","mse":"MW²"}}}):
        result = compare(db, record(db, seed=1, **field), record(db,.34,seed=2,**field))
        assert len(result["groups"]) == 2


@pytest.mark.parametrize("file,content", [
    ("scores.log","status=failed model=M dataset=D MSE=0.34"),
    ("scores.log","model=M dataset=D MSE=0.34\nstatus=cancelled"),
    ("scores.log","status=failed\nstatus=completed model=M dataset=D MSE=0.34"),
    ("scores.json",'{"Status":"failed","rows":[{"model":"M","dataset":"D","MSE":0.3}]}'),
    ("scores.json",'{"model":"M","dataset":"D","metrics":{"MSE":0.3,"status":"failed"}}'),
])
def test_unfinished_import_is_not_final(db,file,content):
    with pytest.raises(Problem):
        experiments._store(db, {"files":[{"name":file,"content":content}]})


def test_legacy_axis_is_recovered_without_mutating_old_score_table(db):
    old = record(db, metrics={"MSE":.31,"STEPS":100,"BATCH":16})
    current = record(db, metrics={"MSE":.32,"STEPS":200,"BATCH":32}, seed=2)
    result = compare(db, old,current,axis="steps")
    assert result["metrics"] == ["MSE"] and len(result["groups"]) == 2
    assert "STEPS" in experiments.get(db, old["id"])["rows"][0]["metrics"]


def test_nested_json_preserves_shared_parameters_and_per_row_override(db):
    cards = []
    for n in [96,192]:
        data = {"model":"M","dataset":"D","unit":"kW²","pred_len":n,
                "rows":[{"seed":n,"seq_len":336,"MSE":.35}]}
        cards.append(experiments._store(db, {"files":[{"name":"scores.json","content":json.dumps(data)}]}))
    assert len(compare(db,*cards,axis="")["groups"]) == 2
    result = compare(db,*cards)
    assert [p["x"] for p in result["groups"][0]["points"]] == [96,192]
    large = record(db,config={"batch_size":10**350})
    assert "batch_size" not in compare(db,large)["rows"][0]["params"]


def test_compare_only_resolves_imported_versions_and_ignores_client_measurements(db):
    card = record(db, .42, config={"sample_size": 75, "directory": "/private/local-work"})
    spec = {"id":card["id"], "version":card["version"], "rows":[{"metrics":{"MSE":-999}}]}
    result = experiments._compare(db, {"records":[spec, spec]})
    row, = result["rows"]
    assert row["value"] == .42 and row["params"]["sample_size"] == 75
    assert row["source"] == "import" and row["file"] == "scores.json" and row["row"] == 1
    assert "/private/local-work" not in json.dumps(result)
    with pytest.raises(Problem) as caught:
        experiments._compare(db, {"records":[{"id":"external", "version":1}]})
    assert caught.value.status == 404


def test_metric_specific_units_and_unknown_conditions(db):
    pairs = [record(db, model=name, unit=None, metrics={"MSE":.2, "MAE":.3},
                    config={"units":{"MSE":"kW²", "MAE":"kW"}}) for name in ("A","B")]
    for metric, unit in (("MSE","kW²"), ("MAE","kW")):
        result = compare(db, *pairs, metric=metric, axis="")
        group, = result["groups"]
        assert group["unit"] == unit and group["comparable"]
        assert [row["model"] for row in result["rows"]] == ["A","B"]
    for config in ({"units":{"MSE":"?"}}, {"split":{}}, {"scale":[]}, {"prediction_length":192}):
        group, = compare(db, record(db,config=config))["groups"]
        assert not group["comparable"] and group["reason"]
