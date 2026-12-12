"""SQLite persistence for metric history and operation logs.

This module has no GUI imports and may be used from tests or a future CLI.
Every operation that changes system state should be written here before the
user is told it succeeded.  Reversible operations store a JSON backup payload
that the rollback centre can consume.
"""

from __future__ import annotations

import csv
import json
import queue
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import DB_PATH, ensure_data_dirs


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return json.dumps({"repr": repr(value)}, ensure_ascii=False)


def _json_load(value: Any, default: Any = None) -> Any:
    if value in (None, ""):
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


class DatabaseOpenError(RuntimeError):
    """Raised when the local SQLite store cannot be opened."""


class Database:
    """Thread-safe wrapper around one SQLite connection.

    The GUI, the history writer and operation runners may log from different
    threads.  All access is serialised with a re-entrant lock; WAL mode keeps
    readers from blocking the single writer when it is available.

    Opening is retried because antivirus/indexers and a second app instance can
    briefly lock the database.  If WAL cannot be enabled, SQLite falls back to
    the standard DELETE journal instead of failing the whole application.
    """

    def __init__(
        self,
        path: Path | str | None = None,
        *,
        retention_days: int = 7,
    ) -> None:
        ensure_data_dirs()
        self.path = Path(path) if path is not None else DB_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self._conn = None  # type: ignore[assignment]
        self.journal_mode = "unknown"
        last_error: sqlite3.OperationalError | None = None
        for attempt in range(4):
            try:
                self._conn = sqlite3.connect(
                    str(self.path),
                    timeout=30.0,
                    check_same_thread=False,
                )
                self._conn.row_factory = sqlite3.Row
                with self._lock:
                    self._conn.execute("PRAGMA busy_timeout=30000")
                    try:
                        mode_row = self._conn.execute(
                            "PRAGMA journal_mode=WAL"
                        ).fetchone()
                        self.journal_mode = str(mode_row[0]) if mode_row else "wal"
                    except sqlite3.OperationalError:
                        # Some antivirus / redirected-folder setups deny the
                        # -wal sidecar.  The standard journal still works.
                        try:
                            mode_row = self._conn.execute(
                                "PRAGMA journal_mode=DELETE"
                            ).fetchone()
                            self.journal_mode = str(mode_row[0]) if mode_row else "delete"
                        except sqlite3.OperationalError:
                            self.journal_mode = "default"
                    self._conn.execute("PRAGMA synchronous=NORMAL")
                    self._conn.execute("PRAGMA foreign_keys=ON")
                    self._create_schema()
                    self._prune_metrics(retention_days)
                return
            except sqlite3.OperationalError as exc:
                last_error = exc
                if self._conn is not None:
                    try:
                        self._conn.close()
                    except sqlite3.Error:
                        pass
                    self._conn = None  # type: ignore[assignment]
                if attempt < 3:
                    time.sleep(0.25 * (attempt + 1))
        raise DatabaseOpenError(
            f"无法打开本地数据库：{self.path}\n"
            f"最后一次错误：{last_error}\n"
            "请确认该目录可写，并检查是否有另一个 WinPulse 实例正在使用数据库。"
        )

    def _create_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS operations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                action TEXT NOT NULL,
                target TEXT NOT NULL DEFAULT '',
                details TEXT,
                backup_json TEXT,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                freed_bytes INTEGER NOT NULL DEFAULT 0,
                recoverable INTEGER NOT NULL DEFAULT 0,
                rolled_back INTEGER NOT NULL DEFAULT 0,
                rolled_back_at TEXT,
                rollback_note TEXT,
                status TEXT NOT NULL DEFAULT 'completed',
                error TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_operations_created
                ON operations(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_operations_rollback
                ON operations(recoverable, rolled_back);

            CREATE TABLE IF NOT EXISTS metric_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sampled_at TEXT NOT NULL,
                cpu_percent REAL NOT NULL,
                memory_percent REAL NOT NULL,
                commit_percent REAL,
                disk_read_bps REAL NOT NULL DEFAULT 0,
                disk_write_bps REAL NOT NULL DEFAULT 0
            );

            CREATE INDEX IF NOT EXISTS idx_metrics_sampled
                ON metric_samples(sampled_at DESC);
            """
        )
        self._conn.commit()

    def _prune_metrics(self, retention_days: int) -> None:
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=max(1, retention_days))
        ).isoformat(timespec="seconds")
        try:
            self._conn.execute(
                "DELETE FROM metric_samples WHERE sampled_at < ?", (cutoff,)
            )
            self._conn.commit()
        except sqlite3.Error:
            self._conn.rollback()

    # ------------------------------------------------------------------ logs
    def log_operation(
        self,
        action: str,
        target: str,
        *,
        details: Any = None,
        backup: Any = None,
        size_bytes: int = 0,
        freed_bytes: int = 0,
        recoverable: bool = False,
        status: str = "completed",
        error: str | None = None,
        created_at: str | None = None,
    ) -> int:
        """Insert one operation and return its id.

        ``size_bytes`` is the amount the operation acted on.  For a
        quarantined cleanup this may be larger than ``freed_bytes`` because the
        files still occupy disk space until the quarantine is purged.
        """

        created_at = created_at or utc_now_iso()
        with self._lock:
            self._assert_open()
            with self._conn:
                cursor = self._conn.execute(
                    """
                    INSERT INTO operations (
                        created_at, action, target, details, backup_json,
                        size_bytes, freed_bytes, recoverable, status, error
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        created_at,
                        action,
                        target,
                        _json_text(details),
                        _json_text(backup),
                        int(max(0, size_bytes)),
                        int(max(0, freed_bytes)),
                        1 if recoverable else 0,
                        status,
                        error,
                    ),
                )
            return int(cursor.lastrowid or 0)

    def list_operations(
        self,
        limit: int = 500,
        *,
        reversible_only: bool = False,
        include_rolled_back: bool = True,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if reversible_only:
            clauses.append("recoverable = 1")
        if not include_rolled_back:
            clauses.append("rolled_back = 0")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = f"""
            SELECT * FROM operations
            {where}
            ORDER BY id DESC
            LIMIT ?
        """
        params.append(max(1, int(limit)))
        with self._lock:
            self._assert_open()
            rows = self._conn.execute(query, params).fetchall()
        return [self._row_to_operation(row) for row in rows]

    def get_operation(self, operation_id: int) -> dict[str, Any] | None:
        with self._lock:
            self._assert_open()
            row = self._conn.execute(
                "SELECT * FROM operations WHERE id = ?", (int(operation_id),)
            ).fetchone()
        return self._row_to_operation(row) if row else None

    def mark_rolled_back(self, operation_id: int, note: str = "") -> bool:
        with self._lock:
            self._assert_open()
            with self._conn:
                cursor = self._conn.execute(
                    """
                    UPDATE operations
                    SET rolled_back = 1,
                        rolled_back_at = ?,
                        rollback_note = ?,
                        status = 'rolled_back'
                    WHERE id = ? AND rolled_back = 0
                    """,
                    (utc_now_iso(), note[:2000], int(operation_id)),
                )
            return cursor.rowcount > 0

    def mark_status(self, operation_id: int, status: str, error: str | None = None) -> None:
        with self._lock:
            self._assert_open()
            with self._conn:
                self._conn.execute(
                    "UPDATE operations SET status = ?, error = ? WHERE id = ?",
                    (status, error, int(operation_id)),
                )

    @staticmethod
    def _row_to_operation(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["recoverable"] = bool(item.get("recoverable"))
        item["rolled_back"] = bool(item.get("rolled_back"))
        item["details"] = _json_load(item.get("details"), {})
        item["backup"] = _json_load(item.get("backup_json"), None)
        return item

    # --------------------------------------------------------------- metrics
    def record_metric(
        self,
        *,
        sampled_at: str | None = None,
        cpu_percent: float,
        memory_percent: float,
        commit_percent: float | None,
        disk_read_bps: float,
        disk_write_bps: float,
    ) -> int:
        with self._lock:
            self._assert_open()
            with self._conn:
                cursor = self._conn.execute(
                    """
                    INSERT INTO metric_samples (
                        sampled_at, cpu_percent, memory_percent,
                        commit_percent, disk_read_bps, disk_write_bps
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sampled_at or utc_now_iso(),
                        float(cpu_percent),
                        float(memory_percent),
                        None if commit_percent is None else float(commit_percent),
                        float(disk_read_bps),
                        float(disk_write_bps),
                    ),
                )
            return int(cursor.lastrowid or 0)

    def record_snapshot(self, snapshot: Any) -> int:
        return self.record_metric(
            cpu_percent=snapshot.cpu_percent,
            memory_percent=snapshot.memory_percent,
            commit_percent=snapshot.commit_percent,
            disk_read_bps=snapshot.disk_read_bps,
            disk_write_bps=snapshot.disk_write_bps,
        )

    def metric_count(self) -> int:
        with self._lock:
            self._assert_open()
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM metric_samples"
            ).fetchone()
        return int(row["n"]) if row else 0

    def recent_metrics(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            self._assert_open()
            rows = self._conn.execute(
                """
                SELECT * FROM metric_samples
                ORDER BY id DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        return [dict(row) for row in rows]

    # ---------------------------------------------------------------- export
    def export_operations(
        self,
        destination: Path | str,
        fmt: str = "csv",
        *,
        limit: int = 100_000,
    ) -> int:
        """Export the operation log.  Returns the number of exported rows."""

        operations = self.list_operations(limit=limit)
        path = Path(destination)
        path.parent.mkdir(parents=True, exist_ok=True)
        fmt = fmt.lower().lstrip(".")
        if fmt == "json":
            payload = []
            for item in operations:
                payload.append(
                    {
                        "id": item["id"],
                        "created_at": item["created_at"],
                        "action": item["action"],
                        "target": item["target"],
                        "status": item["status"],
                        "size_bytes": item["size_bytes"],
                        "freed_bytes": item["freed_bytes"],
                        "recoverable": item["recoverable"],
                        "rolled_back": item["rolled_back"],
                        "rolled_back_at": item["rolled_back_at"],
                        "rollback_note": item["rollback_note"],
                        "details": item["details"],
                        "backup": item["backup"],
                        "error": item["error"],
                    }
                )
            path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8",
            )
            return len(payload)
        if fmt != "csv":
            raise ValueError("仅支持 csv 或 json 格式")

        fieldnames = [
            "id",
            "created_at",
            "action",
            "target",
            "status",
            "size_bytes",
            "freed_bytes",
            "recoverable",
            "rolled_back",
            "rolled_back_at",
            "rollback_note",
            "details",
            "error",
        ]
        with path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            for item in operations:
                row = dict(item)
                row["details"] = json.dumps(
                    row.get("details") or {}, ensure_ascii=False, default=str
                )
                writer.writerow(row)
        return len(operations)

    # ----------------------------------------------------------------- close
    def _assert_open(self) -> None:
        if self._closed:
            raise sqlite3.ProgrammingError("数据库已关闭")

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._conn.close()
            except sqlite3.Error:
                pass


class HistoryRecorder:
    """Writes snapshots to SQLite from a small daemon worker.

    ``offer`` is called by the GUI on every snapshot but only enqueues at the
    configured cadence.  That keeps the Tk event loop free of database work.
    """

    def __init__(
        self,
        database: Database,
        interval_seconds: int = 10,
    ) -> None:
        self.database = database
        self.interval_seconds = max(5, int(interval_seconds))
        self._queue: queue.Queue[Any] = queue.Queue(maxsize=8)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._last_offer = 0.0
        self.last_error: str | None = None
        self.last_written_at: float | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="WinPulse-HistoryWriter",
            daemon=True,
        )
        self._thread.start()

    def offer(self, snapshot: Any) -> bool:
        now = time.monotonic()
        with self._lock:
            if now - self._last_offer < self.interval_seconds:
                return False
            self._last_offer = now
        try:
            self._queue.put_nowait(snapshot)
            return True
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(snapshot)
            except queue.Full:
                pass
            return False

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                snapshot = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self.database.record_snapshot(snapshot)
                self.last_written_at = time.time()
                self.last_error = None
            except Exception as exc:  # pragma: no cover - depends on disk/db
                self.last_error = str(exc)
            finally:
                self._queue.task_done()

    def stop(self, timeout: float = 3.0) -> bool:
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout)
            return not thread.is_alive()
        return True

    def drain(self) -> None:
        """Write any queued snapshots (used during a clean shutdown)."""

        while True:
            try:
                snapshot = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                self.database.record_snapshot(snapshot)
            except Exception:
                pass
            finally:
                self._queue.task_done()
