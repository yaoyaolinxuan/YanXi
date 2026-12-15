"""Persist local background jobs and stream their ordered progress events."""

import json
import logging
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from threading import Event, Thread
from time import monotonic, sleep, time
from uuid import uuid4


LEASE_SECONDS = 60
WORKER_HEARTBEAT_SECONDS = 10
STREAM_HEARTBEAT_SECONDS = 10
POLL_SECONDS = 0.25
TERMINAL = {"succeeded", "failed"}
BEIJING = timezone(timedelta(hours=8))
INTERRUPTED = "工作进程中断，请重新发起任务。"
LOGGER = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS job_tasks (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
    progress REAL NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    message TEXT NOT NULL DEFAULT '',
    result TEXT,
    error TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    lease_until REAL
);
CREATE INDEX IF NOT EXISTS job_tasks_status ON job_tasks(status, kind);
CREATE TABLE IF NOT EXISTS job_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES job_tasks(id),
    event TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS job_events_replay ON job_events(task_id, id);
"""


def _connect(db):
    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


@contextmanager
def _write(db):
    with closing(_connect(db)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        yield connection


def initialize(db):
    """Create the queue tables alongside the other workbench tables."""
    with closing(_connect(db)) as connection:
        connection.executescript(SCHEMA)


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _timestamp(value):
    return datetime.fromtimestamp(value, BEIJING).isoformat(timespec="milliseconds")


def _row(connection, task_id):
    return connection.execute("SELECT * FROM job_tasks WHERE id = ?", (task_id,)).fetchone()


def _task(row):
    task = dict(row)
    del task["lease_until"]
    task["payload"] = json.loads(task["payload"])
    if task["result"] is not None:
        task["result"] = json.loads(task["result"])
    for key in ("created_at", "updated_at"):
        task[key] = _timestamp(task[key])
    return task


def _record(connection, task_id, event):
    row = _row(connection, task_id)
    data = {
        "task_id": task_id,
        "status": row["status"],
        "progress": row["progress"],
        "message": row["message"],
        "updated_at": _timestamp(row["updated_at"]),
    }
    if event == "succeeded":
        data["result"] = json.loads(row["result"])
    elif event == "failed":
        data["error"] = row["error"]
    connection.execute(
        "INSERT INTO job_events(task_id, event, data) VALUES (?, ?, ?)",
        (task_id, event, _json(data)),
    )
    return _task(row)


def enqueue(db, kind, payload):
    """Queue one job for an internally registered kind, and return its persisted state."""
    if not isinstance(kind, str) or not kind.strip():
        raise ValueError("A task kind is required.")
    task_id = uuid4().hex
    encoded = _json(payload)
    with _write(db) as connection:
        now = time()
        connection.execute(
            """INSERT INTO job_tasks(id, kind, payload, status, created_at, updated_at)
               VALUES (?, ?, ?, 'queued', ?, ?)""",
            (task_id, kind, encoded, now, now),
        )
        return _record(connection, task_id, "queued")


def _mark_interrupted(connection, task_id, now):
    connection.execute(
        """UPDATE job_tasks SET status = 'failed', error = ?, updated_at = ?, lease_until = NULL
           WHERE id = ?""",
        (INTERRUPTED, now, task_id),
    )
    return _record(connection, task_id, "failed")


def get_task(db, task_id):
    """Read a task, reconciling an expired worker lease if necessary."""
    with closing(_connect(db)) as connection:
        row = _row(connection, task_id)
    if row is None:
        return None
    if row["status"] == "running" and row["lease_until"] <= time():
        with _write(db) as connection:
            row = _row(connection, task_id)
            now = time()
            if row["status"] == "running" and row["lease_until"] <= now:
                return _mark_interrupted(connection, task_id, now)
    return _task(row)


def _claim(db, kinds):
    with _write(db) as connection:
        now = time()
        expired = connection.execute(
            "SELECT id FROM job_tasks WHERE status = 'running' AND lease_until <= ?", (now,)
        ).fetchall()
        for row in expired:
            _mark_interrupted(connection, row["id"], now)
        placeholders = ",".join("?" for _ in kinds)
        row = connection.execute(
            f"""SELECT id FROM job_tasks WHERE status = 'queued' AND kind IN ({placeholders})
                ORDER BY rowid LIMIT 1""",
            kinds,
        ).fetchone()
        if row is None:
            return None
        task_id = row["id"]
        connection.execute(
            "UPDATE job_tasks SET status = 'running', updated_at = ?, lease_until = ? WHERE id = ?",
            (now, now + LEASE_SECONDS, task_id),
        )
        return _record(connection, task_id, "running")


def _heartbeat(db, task_id, stop):
    while not stop.wait(WORKER_HEARTBEAT_SECONDS):
        try:
            with _write(db) as connection:
                now = time()
                updated = connection.execute(
                    """UPDATE job_tasks SET lease_until = ?
                       WHERE id = ? AND status = 'running' AND lease_until > ?""",
                    (now + LEASE_SECONDS, task_id, now),
                ).rowcount
            if not updated:
                return
        except sqlite3.OperationalError:
            LOGGER.warning("Could not renew job %s worker lease", task_id, exc_info=True)


def _record_progress(db, task_id, progress, message):
    if progress is not None and (type(progress) not in (int, float) or not 0 <= progress <= 100):
        raise ValueError("Progress must be between 0 and 100.")
    if not isinstance(message, str):
        raise ValueError("A progress message must be text.")
    with _write(db) as connection:
        now = time()
        updated = connection.execute(
            """UPDATE job_tasks SET progress = MAX(progress, COALESCE(?, progress)),
                      message = ?, updated_at = ?, lease_until = ?
               WHERE id = ? AND status = 'running' AND lease_until > ?""",
            (progress, message, now, now + LEASE_SECONDS, task_id, now),
        ).rowcount
        if not updated:
            raise RuntimeError(INTERRUPTED)
        _record(connection, task_id, "progress")


def _finish(db, task_id, status, result=None, error=None):
    with _write(db) as connection:
        row = _row(connection, task_id)
        if row["status"] != "running":
            return _task(row)
        now = time()
        if row["lease_until"] <= now:
            return _mark_interrupted(connection, task_id, now)
        progress = 100 if status == "succeeded" else row["progress"]
        connection.execute(
            """UPDATE job_tasks SET status = ?, progress = ?, result = ?, error = ?,
                      updated_at = ?, lease_until = NULL WHERE id = ?""",
            (status, progress, result, error, now, task_id),
        )
        return _record(connection, task_id, status)


def work_one(db, handlers):
    """Run the oldest queued job for this handler mapping, if any.

    A handler receives its decoded payload and report_progress(progress=None, message="").
    It returns a JSON-compatible result. Jobs interrupted mid-execution become failed
    after the worker lease expires, so a new worker does not repeat their side effects.
    """
    if not handlers:
        return None
    task = _claim(db, tuple(handlers))
    if task is None:
        return None
    task_id = task["id"]

    def report_progress(progress=None, message=""):
        _record_progress(db, task_id, progress, message)

    stop = Event()
    heartbeat = Thread(target=_heartbeat, args=(db, task_id, stop), daemon=True)
    heartbeat.start()
    try:
        try:
            result = _json(handlers[task["kind"]](task["payload"], report_progress))
        except Exception as error:
            return _finish(db, task_id, "failed", error=str(error) or type(error).__name__)
        return _finish(db, task_id, "succeeded", result=result)
    finally:
        stop.set()
        heartbeat.join()


def stream_events(db, task_id, after=0):
    """Yield UTF-8 SSE frames newer than after, until the task becomes terminal."""
    if type(after) is not int or after < 0:
        raise ValueError("A replay cursor must be a non-negative integer.")
    next_heartbeat = monotonic() + STREAM_HEARTBEAT_SECONDS
    while True:
        task = get_task(db, task_id)
        if task is None:
            raise KeyError(task_id)
        # Each batch is read and closed before yielding, freeing SQLite during a slow connection.
        with closing(_connect(db)) as connection:
            rows = connection.execute(
                """SELECT id, event, data FROM job_events WHERE task_id = ? AND id > ?
                   ORDER BY id LIMIT 100""",
                (task_id, after),
            ).fetchall()
        if rows:
            for row in rows:
                after = row["id"]
                yield f"id: {after}\nevent: {row['event']}\ndata: {row['data']}\n\n".encode("utf-8")
            next_heartbeat = monotonic() + STREAM_HEARTBEAT_SECONDS
            continue
        if task["status"] in TERMINAL:
            return
        if monotonic() >= next_heartbeat:
            yield b": keep-alive\n\n"
            next_heartbeat = monotonic() + STREAM_HEARTBEAT_SECONDS
        sleep(POLL_SECONDS)
