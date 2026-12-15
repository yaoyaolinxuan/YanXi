import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from backend.library import experiments
from backend.library.materials import Problem
from backend.shared import jobs


ROOT = Path(__file__).resolve().parents[1]


def upload(*files, **meta):
    return {"name": "分组对照", "type": "ablation",
            "files": [{"name": path, "content": content} for path, content in files], **meta}


class ExperimentTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "test.db"
        with closing(sqlite3.connect(self.db)) as con:
            con.executescript((ROOT / "backend/shared/schema.sql").read_text(encoding="utf-8"))
        experiments.initialize(self.db)
        self.data = upload(("table.csv", "\ufeffdataset,model,mse,MAE\nEt1,Base,.3,0.25\nEt1,Ours,2e-1,.20"))

    def call(self, method="GET", rest=(), data=None, **params):
        return experiments.route(self.db, method, list(rest), params, data if data is not None else {})

    def test_preview_and_persistent_snapshot_versions(self):
        code, preview = self.call("POST", ["preview"], self.data)
        self.assertEqual(code, 200)
        self.assertEqual(preview["rows"][1]["metrics"], {"MSE": .2, "MAE": .2})
        self.assertEqual(self.call(), (200, []))
        code, first = self.call("POST", [], self.data)
        self.assertEqual((code, first["version"], first["source"]), (201, 1, "import"))
        self.assertEqual(first["rows"], preview["rows"])
        self.assertEqual(first["files"], ["table.csv"])
        next_data = upload(("new.csv", 'dataset,variant,score\n"Set, 1",Ours,0.14'), version=1)
        code, second = self.call("POST", [first["id"], "versions"], next_data)
        self.assertEqual((code, second["version"]), (201, 2))
        self.assertEqual(second["rows"][0]["metrics"], {"SCORE": .14})
        self.assertEqual(first["created_at"], second["created_at"])
        experiments.initialize(self.db)
        self.assertEqual(self.call(), (200, [second]))
        self.assertEqual(self.call("GET", [first["id"]], version="1"), (200, first))
        self.assertEqual(experiments.get(self.db, first["id"]), second)
        for ver, status in [("-1", 422), ("2.5", 422), ("3", 404), ("9" * 100, 422)]:
            with self.assertRaises(Problem) as error:
                self.call("GET", [first["id"]], version=ver)
            self.assertEqual(error.exception.status, status)

    def test_parallel_updates_never_overwrite(self):
        _, first = self.call("POST", [], self.data)
        def save(value):
            payload = upload(("new.json", json.dumps({"metrics": {"MSE": value}})),
                             model="M", dataset="E", version=1)
            try:
                return self.call("POST", [first["id"], "versions"], payload)[0]
            except Problem as problem:
                return problem.status
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(list(pool.map(save, [.1, .2])), [201, 409])
        self.assertEqual(experiments.get(self.db, first["id"])["version"], 2)

    def test_json_config_and_directory_sidecar(self):
        data = upload(("Ours/args.json", '{"model":"Ours","dataset":"Et1","learning_rate":0.001}'),
                      ("Ours/metrics.json", '{"metrics":{"MSE":0.1},"config":{"batch_size":32}}'),
                      ("Base/table.json", '[{"model":"Base","dataset":"Et1","MSE":0.3}]'))
        _, result = self.call("POST", [], data)
        row = result["rows"][0]
        self.assertEqual((row["model"], row["dataset"], row["file"]), ("Ours", "Et1", "Ours/metrics.json"))
        self.assertEqual(row["config"]["learning_rate"], .001)
        self.assertEqual(row["config"]["batch_size"], 32)
        self.assertNotIn("learning_rate", result["rows"][1]["config"])
        self.assertNotIn("learning_rate", result["config"])

    def test_metric_lines_and_defaults(self):
        data = upload(("summary.log", "epoch 5\nmodel=GroupB dataset=SiteA\nMSE: 3e-1, MAE=0.23"),
                      ("result.txt", "RMSE=0.15"), model="Other", dataset="SiteB")
        rows = self.call("POST", ["preview"], data)[1]["rows"]
        self.assertEqual(rows[0]["metrics"], {"MSE": .3, "MAE": .23})
        self.assertEqual((rows[0]["model"], rows[0]["dataset"]), ("GroupB", "SiteA"))
        self.assertEqual((rows[1]["model"], rows[1]["dataset"]), ("Other", "SiteB"))

    def test_strict_validation_no_partial_import(self):
        valid = ("ok.csv", "dataset,variant,score\nA,D,1")
        cases = [
            ("bad.log", "status=failed model=A dataset=B MSE=0.001"), ("../bad.csv", valid[1]), ("D:/logs/x.csv", valid[1]), ("test.json", "[]"),
            ("no.csv", "dataset,MSE\nEt1,0.14"), ("no.csv", "model,dataset,MSE,mse\nM,E,0.1,0.2"),
            ("no.json", '{"model":"a","dataset":"D","metrics":{"MSE":true}}'),
            ("partial.json", '{"status":"running","model":"a","dataset":"D","metrics":{"MSE":0.2}}'),
            ("partial.json", '{"status":"failed","rows":[{"model":"a","dataset":"D","MSE":0.2}]}'),
            ("partial.json", '{"model":"a","dataset":"D","metrics":{"paper_reported":0.2}}'),
            ("no.json", '{"model":"a","dataset":"D","metrics":{"MSE":1,"MSE":0}}'),
            ("no.csv", "model,dataset,MSE\nM,E,NaN"), ("no.csv", "model,dataset,MSE\nM,E,1e3000"),
            ("no.csv", "model,dataset,MSE\nM,E,"), ("no.json", '{"rows":[null]}'),
            ("again.csv", valid[1]), ("file.txt", "Time 12:00:00\n epoch=1"),
            ("results.log", "model=a dataset=b MAE=0.12\nMAE=0.11"),
            ("x.pkl", "N/A"), ("a.csv", "dataset,variant,score\nA,D,1,3"), ("a.json", "not json"),
            ("a.json", '{"model":"a","dataset":"b","metrics":{"MSE":1},"config":{"api_key":"private"}}'),
        ]
        for path, content in cases:
            with self.subTest(path=path, content=content):
                with self.assertRaises(Problem) as error:
                    self.call("POST", [], upload(valid, (path, content)))
                self.assertEqual(error.exception.status, 422)
        self.assertEqual(self.call(), (200, []))

    def test_limits_and_missing_ids(self):
        for data in [upload(), {"files": [None]}, dict(self.data, type=["main"]),
                     upload(*[(f"{i}.txt", "") for i in range(65)]),
                     upload(("file.log", "x" * (8 * 1024 * 1024 + 1)))]:
            with self.assertRaises(Problem) as error:
                self.call("POST", [], data)
            self.assertIn(error.exception.status, (413, 422))
        with self.assertRaises(Problem) as missing:
            self.call("GET", ["unknown"])
        self.assertEqual(missing.exception.status, 404)

    def test_more_than_one_input_shape_merged_without_mixing_settings(self):
        data = upload(("result.csv", "dataset,model,metric,value,config.hidden\n"
                                      "D,M,MSE,.23,96\nD,M,MAE,.41,96"))
        row, = self.call("POST", ["preview"], data)[1]["rows"]
        self.assertEqual(row["metrics"], {"MSE": .23, "MAE": .41})
        self.assertEqual(row["config"], {"hidden": "96"})
        data["files"][0]["content"] += "\nD,M,R2,.81,512"
        with self.assertRaises(Problem):
            self.call("POST", [], data)
        for broken in ('{"model":[],"dataset":"D","MSE":1}',
                       '{"model":"M","dataset":false,"MSE":1}',
                       '{"model":"M","dataset":"D","config":{"apiToken":"private"},"MSE":1}'):
            with self.subTest(broken=broken), self.assertRaises(Problem):
                self.call("POST", [], upload(("invalid.json", broken), model="Fallback", dataset="Fallback"))

    def test_http_example_files_and_history(self):
        from backend.library.server import make_server

        server = make_server(0, self.root / "new.db")
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}/api/library/experiments"
        client = build_opener(ProxyHandler({}))

        def call(path="", payload=None, status=200):
            request = Request(base + path, None if payload is None else json.dumps(payload).encode(),
                              headers={"Content-Type": "application/json"})
            try:
                response = client.open(request, timeout=5)
            except HTTPError as exc:
                response = exc
            with response:
                self.assertEqual(response.status, status)
                return json.load(response)

        def example(n):
            score = ".351" if n == 1 else ".342"
            csv = "dataset,variant,MSE\n" + "\n".join(f"Sample,{i},{score}" for i in range(6))
            return upload(("observations.csv", csv))

        self.assertEqual(len(call("/preview", example(1))["rows"]), 6)
        self.assertFalse(call())
        first = call("", example(1), 201)
        url = "/" + first["id"]
        data = dict(example(2), version=1)
        latest = call(url + "/versions", data, 201)
        self.assertEqual(call(url + "/versions", data, 409)["error"]["code"], "experiment_changed")
        self.assertEqual(call(url + "?version=1"), first)
        self.assertEqual(call(url), latest)
        self.assertEqual([item["rows"][1]["metrics"]["MSE"] for item in (first, latest)], [.351, .342])

    def test_standalone_cli_round_trip(self):
        folder = self.root / "results"
        folder.mkdir()
        (folder / "table.csv").write_text(self.data["files"][0]["content"], encoding="utf-8")
        (folder / "weights.pth").write_bytes(b"not an input")
        output = self.root / "normalized.json"
        command = [sys.executable, "-I", "-S", str(ROOT / "scripts/collect_experiments.py"),
                   str(folder), "--output", str(output), "--name", "消融试验"]
        result = subprocess.run(command, cwd=self.root, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        package = output.read_text(encoding="utf-8")
        _, card = self.call("POST", [], upload(("normalized.json", package)))
        self.assertEqual(card["rows"], self.call("POST", ["preview"], self.data)[1]["rows"])
