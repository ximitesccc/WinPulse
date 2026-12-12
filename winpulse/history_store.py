"""Supplemental history storage for GPU, temperature, battery and power plan.

Kept separate from the existing metric writer so the established logger module
is not changed.  Both tables live in the same SQLite file.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import DB_PATH
from .sensors_monitor import SensorSample
from .vram_monitor import VRAMSample


class HistoryStore:
    def __init__(self, path: Path | str = DB_PATH) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), timeout=5.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS extended_metrics (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sampled_at TEXT NOT NULL,
                    gpu_used_mb REAL,
                    gpu_total_mb REAL,
                    gpu_temp_c REAL,
                    cpu_temp_c REAL,
                    battery_percent REAL,
                    battery_health REAL,
                    battery_cycles INTEGER,
                    power_plan TEXT
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_extended_sampled "
                "ON extended_metrics(sampled_at DESC)"
            )

    def record(
        self,
        vram: VRAMSample | None,
        sensors: SensorSample | None,
        power_plan: str | None,
    ) -> None:
        battery = sensors.battery if sensors is not None else None
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO extended_metrics (
                    sampled_at, gpu_used_mb, gpu_total_mb, gpu_temp_c, cpu_temp_c,
                    battery_percent, battery_health, battery_cycles, power_plan
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    vram.dedicated_used_mb if vram is not None else None,
                    vram.dedicated_total_mb if vram is not None else None,
                    sensors.gpu_temp_c if sensors is not None else None,
                    sensors.cpu_temp_c if sensors is not None else None,
                    battery.percent if battery is not None else None,
                    battery.health_percent if battery is not None else None,
                    battery.cycle_count if battery is not None else None,
                    power_plan,
                ),
            )

    def query(self, hours: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        cutoff = (
            datetime.now(timezone.utc) - timedelta(hours=max(1, int(hours)))
        ).isoformat(timespec="seconds")
        with self._lock:
            metrics = self._conn.execute(
                """
                SELECT sampled_at, cpu_percent, memory_percent, commit_percent,
                       disk_read_bps, disk_write_bps
                FROM metric_samples
                WHERE sampled_at >= ?
                ORDER BY sampled_at ASC
                """,
                (cutoff,),
            ).fetchall()
            extended = self._conn.execute(
                """
                SELECT sampled_at, gpu_used_mb, gpu_total_mb, gpu_temp_c,
                       battery_percent, battery_health, battery_cycles, power_plan
                FROM extended_metrics
                WHERE sampled_at >= ?
                ORDER BY sampled_at ASC
                """,
                (cutoff,),
            ).fetchall()
        return [dict(row) for row in metrics], [dict(row) for row in extended]

    def prune(self, days: int = 90) -> None:
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=max(1, int(days)))
        ).isoformat(timespec="seconds")
        with self._lock, self._conn:
            self._conn.execute(
                "DELETE FROM extended_metrics WHERE sampled_at < ?", (cutoff,)
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()


__all__ = ["HistoryStore"]
