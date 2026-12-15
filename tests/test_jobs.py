import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch


def read_frame(frame):
    lines = dict(line.split(": ", 1) for line in frame.decode().strip().splitlines())
    return int(lines["id"]), lines["event"], json.loads(lines["data"])


class JobTest(unittest.TestCase):
    def setUp(self):
        from backend.shared import jobs

        self.jobs = jobs
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.db = Path(temporary.name) / "shared.db"
        jobs.initialize(self.db)

    def test_claim_delivers_the_next_registered_job(self):
        other = self.jobs.enqueue(self.db, "test.background", {"run": "run1"})
        queued = self.jobs.enqueue(self.db, "reading.extract", {"pages": [1, 2]})
        self.jobs.initialize(self.db)
        final = self.jobs.work_one(self.db, {"reading.extract": lambda payload, report: payload["pages"]})
        self.assertEqual(final["id"], queued["id"])
        self.assertEqual(final["status"], "succeeded")
        self.assertEqual(final["result"], [1, 2])
        self.assertEqual(self.jobs.get_task(self.db, other["id"])["status"], "queued")

    def test_concurrent_workers_claim_each_task_once(self):
        entered = threading.Barrier(4, timeout=3)
        calls = []
        task = self.jobs.enqueue(self.db, "reading.extract", {})

        def handle(payload, report):
            calls.append(payload)
            return {"blocks": 2}

        def worker():
            entered.wait()
            return self.jobs.work_one(self.db, {"reading.extract": handle})

        with ThreadPoolExecutor(max_workers=4) as executor:
            claims = list(executor.map(lambda unused: worker(), range(4)))
        self.assertEqual(calls, [{}])
        self.assertEqual([result["id"] for result in claims if result], [task["id"]])
        self.assertEqual(self.jobs.get_task(self.db, task["id"])["result"], {"blocks": 2})

    def test_stream_replays_after_last_seen_id_and_disconnect_leaves_worker_running(self):
        task = self.jobs.enqueue(self.db, "test.background", {})
        finish = threading.Event()

        def handle(payload, report):
            report(30, "环境已准备\n开始验证")
            if not finish.wait(5):
                raise RuntimeError("Test did not release the worker")
            return {"metric": 0.386}

        with ThreadPoolExecutor(max_workers=1) as executor:
            work = executor.submit(self.jobs.work_one, self.db, {"test.background": handle})
            try:
                stream = self.jobs.stream_events(self.db, task["id"])
                queued, running, progress = [read_frame(next(stream)) for _ in range(3)]
                stream.close()
                self.assertEqual([item[1] for item in (queued, running, progress)], ["queued", "running", "progress"])
                self.assertEqual(progress[2]["message"], "环境已准备\n开始验证")
                self.assertEqual(progress[2]["progress"], 30)
                self.assertEqual(self.jobs.get_task(self.db, task["id"])["status"], "running")
            finally:
                finish.set()
            self.assertEqual(work.result(timeout=3)["status"], "succeeded")
        frames = list(self.jobs.stream_events(self.db, task["id"], after=progress[0]))
        self.assertEqual(len(frames), 1)
        last_id, event, detail = read_frame(frames[0])
        self.assertEqual(event, "succeeded")
        self.assertEqual(detail["result"], {"metric": 0.386})
        self.assertEqual(list(self.jobs.stream_events(self.db, task["id"], after=last_id)), [])

    def test_failed_handler_persists_a_terminal_event(self):
        task = self.jobs.enqueue(self.db, "reading.extract", {})

        def handle(payload, report):
            raise ValueError("输入 PDF 缺失")

        final = self.jobs.work_one(self.db, {"reading.extract": handle})
        self.assertEqual(final["status"], "failed")
        self.assertEqual(final["error"], "输入 PDF 缺失")
        frames = [read_frame(frame) for frame in self.jobs.stream_events(self.db, task["id"])]
        self.assertEqual(frames[-1][1], "failed")
        self.assertEqual(frames[-1][2]["error"], "输入 PDF 缺失")

    def test_expired_worker_is_failed_without_rerunning_its_handler(self):
        task = self.jobs.enqueue(self.db, "test.background", {})

        def interrupted(payload, report):
            raise SystemExit("Worker stopped")

        with patch.object(self.jobs, "time", return_value=100):
            with self.assertRaises(SystemExit):
                self.jobs.work_one(self.db, {"test.background": interrupted})
            self.assertEqual(self.jobs.get_task(self.db, task["id"])["status"], "running")
        with patch.object(self.jobs, "time", return_value=500):
            final = self.jobs.get_task(self.db, task["id"])
            self.assertEqual(final["status"], "failed")
            self.assertIsNotNone(final["error"])
            self.assertIsNone(self.jobs.work_one(self.db, {"test.background": interrupted}))
            frames = [read_frame(frame) for frame in self.jobs.stream_events(self.db, task["id"])]
            self.assertEqual(frames[-1][1], "failed")


if __name__ == "__main__":
    unittest.main()
