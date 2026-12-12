"""User-defined read-only alert thresholds.  Alerts never perform an action."""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .config import DB_PATH
from .models import MetricSnapshot
from .sensors_monitor import SensorSample

RULES_PATH = Path(DB_PATH).parent / "alert_rules.json"


@dataclass(slots=True)
class AlertRules:
    enabled: bool = True
    cpu_percent: float = 90.0
    memory_percent: float = 90.0
    disk_free_percent: float = 10.0
    gpu_temp_c: float = 90.0
    cooldown_seconds: int = 300

    def validate(self) -> None:
        self.cpu_percent = min(100.0, max(1.0, float(self.cpu_percent)))
        self.memory_percent = min(100.0, max(1.0, float(self.memory_percent)))
        self.disk_free_percent = min(50.0, max(1.0, float(self.disk_free_percent)))
        self.gpu_temp_c = min(120.0, max(30.0, float(self.gpu_temp_c)))
        self.cooldown_seconds = int(min(3600, max(30, self.cooldown_seconds)))


@dataclass(slots=True)
class AlertEvent:
    key: str
    message: str
    severity: str = "yellow"


class AlertEngine:
    def __init__(self, path: Path | str = RULES_PATH) -> None:
        self.path = Path(path)
        self.rules = self._load()
        self._last_fired: dict[str, float] = {}
        self._dismissed_until: dict[str, float] = {}

    def _load(self) -> AlertRules:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                rules = AlertRules(**{k: v for k, v in data.items() if k in AlertRules.__dataclass_fields__})
                rules.validate()
                return rules
        except (OSError, ValueError, TypeError):
            pass
        return AlertRules()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(asdict(self.rules), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def evaluate(
        self,
        snapshot: MetricSnapshot | None,
        sensor: SensorSample | None,
    ) -> list[AlertEvent]:
        if not self.rules.enabled:
            return []
        now = time.monotonic()
        candidates: list[AlertEvent] = []
        if snapshot is not None:
            if snapshot.cpu_percent >= self.rules.cpu_percent:
                candidates.append(AlertEvent("cpu", f"CPU 使用率较高：{snapshot.cpu_percent:.0f}%"))
            if snapshot.memory_percent >= self.rules.memory_percent:
                candidates.append(AlertEvent("memory", f"内存使用率较高：{snapshot.memory_percent:.0f}%"))
            for disk in snapshot.disks:
                if disk.percent >= 100.0 - self.rules.disk_free_percent:
                    candidates.append(
                        AlertEvent("disk", f"{disk.mountpoint} 剩余空间不足：{100 - disk.percent:.1f}%")
                    )
                    break
        if sensor is not None and sensor.gpu_temp_c is not None and sensor.gpu_temp_c >= self.rules.gpu_temp_c:
            candidates.append(AlertEvent("gpu_temp", f"GPU 温度较高：{sensor.gpu_temp_c:.0f}°C", "red"))
        result = []
        for event in candidates:
            dismissed = self._dismissed_until.get(event.key, 0.0)
            if now < dismissed:
                continue
            if now - self._last_fired.get(event.key, -1e9) < self.rules.cooldown_seconds:
                continue
            self._last_fired[event.key] = now
            result.append(event)
        return result

    def dismiss(self, seconds: int | None = None) -> None:
        until = time.monotonic() + (seconds or self.rules.cooldown_seconds)
        for key in ("cpu", "memory", "disk", "gpu_temp"):
            self._dismissed_until[key] = until


__all__ = ["AlertEngine", "AlertEvent", "AlertRules", "RULES_PATH"]
