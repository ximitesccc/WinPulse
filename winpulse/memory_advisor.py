"""Memory advice and explicit process operations.

Nothing in this module runs automatically.  The advisor is a pure state machine
fed by snapshots; the optimizer only acts after the user presses a button and
confirms the side effects.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import psutil

from .logger import Database
from .models import ActionResult
from .windows_ops import (
    is_system_process,
    lower_process_priority,
    restore_process_priority,
    trim_process_working_set,
)

_CRITICAL_PROCESS_NAMES = {
    "system",
    "system idle process",
    "registry",
    "memory compression",
    "secure system",
    "csrss.exe",
    "wininit.exe",
    "services.exe",
    "lsass.exe",
    "smss.exe",
    "winlogon.exe",
    "fontdrvhost.exe",
    "dwm.exe",
    "sihost.exe",
    "taskhostw.exe",
    "explorer.exe",
}


class MemoryAdvisor:
    """Sustained-high-memory detector with a dismissible suggestion banner."""

    def __init__(
        self,
        threshold_percent: float = 60.0,
        sustain_seconds: float = 30.0,
    ) -> None:
        self.threshold_percent = max(1.0, min(100.0, float(threshold_percent)))
        self.sustain_seconds = max(1.0, float(sustain_seconds))
        self._high_since: float | None = None
        self._dismissed = False
        self._active = False

    def observe(self, memory_percent: float, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else float(now)
        if memory_percent < self.threshold_percent:
            self._high_since = None
            self._dismissed = False
            self._active = False
            return False
        if self._high_since is None:
            self._high_since = now
        elapsed = now - self._high_since
        self._active = elapsed >= self.sustain_seconds and not self._dismissed
        return self._active

    def dismiss(self) -> None:
        self._dismissed = True
        self._active = False

    def reset(self) -> None:
        self._high_since = None
        self._dismissed = False
        self._active = False

    def set_threshold(self, threshold_percent: float, sustain_seconds: float | None = None) -> None:
        self.threshold_percent = max(1.0, min(100.0, float(threshold_percent)))
        if sustain_seconds is not None:
            self.sustain_seconds = max(1.0, float(sustain_seconds))
        self.reset()

    @property
    def active(self) -> bool:
        return self._active

    @property
    def high_since(self) -> float | None:
        return self._high_since

    @property
    def suggestion_text(self) -> str:
        return (
            f"内存持续偏高（≥ {self.threshold_percent:.0f}% 已超过 "
            f"{self.sustain_seconds:.0f} 秒）。可尝试压缩后台进程工作集或降低后台进程优先级。"
            "本工具不会自动执行任何优化。"
        )


@dataclass(slots=True)
class MemoryTrimReport:
    ok: bool
    message: str
    trimmed: int = 0
    failed: int = 0
    available_before: int = 0
    available_after: int | None = None
    operation_id: int | None = None
    errors: list[str] = field(default_factory=list)
    cancelled: bool = False


class MemoryOptimizer:
    """Trim working sets of eligible background processes with EmptyWorkingSet."""

    def __init__(self, database: Database, min_working_set_mb: int = 100) -> None:
        self.database = database
        self.min_working_set_mb = max(16, int(min_working_set_mb))

    def trim_working_sets(
        self,
        progress: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> MemoryTrimReport:
        def notify(message: str) -> None:
            if progress is not None:
                try:
                    progress(message)
                except Exception:
                    pass

        try:
            before = psutil.virtual_memory().available
        except Exception:
            before = 0
        candidates: list[tuple[int, str, int]] = []
        skipped = 0
        own_pid = os.getpid()
        for process in psutil.process_iter(["pid", "name"]):
            try:
                pid = int(process.info["pid"])
                name = str(process.info.get("name") or "")
                if pid <= 4 or pid == own_pid:
                    continue
                if name.casefold() in _CRITICAL_PROCESS_NAMES:
                    skipped += 1
                    continue
                if is_system_process(process):
                    skipped += 1
                    continue
                rss = int(process.memory_info().rss)
                if rss < self.min_working_set_mb * 1024 * 1024:
                    continue
                candidates.append((pid, name, rss))
            except (psutil.Error, OSError, ValueError):
                continue
        candidates.sort(key=lambda item: item[2], reverse=True)
        trimmed = 0
        failed = 0
        errors: list[str] = []
        affected_bytes = 0
        total = len(candidates)
        for index, (pid, name, rss) in enumerate(candidates, start=1):
            if cancel_event is not None and cancel_event.is_set():
                break
            ok, message = trim_process_working_set(pid)
            if ok:
                trimmed += 1
                affected_bytes += rss
            else:
                failed += 1
                if len(errors) < 20:
                    errors.append(f"{name} (PID {pid}): {message}")
            if index % 5 == 0 or index == total:
                notify(f"正在压缩工作集：{index}/{total}")
        after: int | None
        try:
            after = int(psutil.virtual_memory().available)
        except Exception:
            after = None
        if trimmed == 0 and failed == 0:
            return MemoryTrimReport(
                True,
                "没有找到占用超过阈值的可压缩后台进程。",
                available_before=before,
                available_after=after,
            )
        change = 0 if after is None else after - before
        details = {
            "trimmed": trimmed,
            "failed": failed,
            "candidate_count": total,
            "skipped_critical": skipped,
            "available_before": before,
            "available_after": after,
            "available_change": change,
            "min_working_set_mb": self.min_working_set_mb,
            "mechanism": "EmptyWorkingSet (fallback SetProcessWorkingSetSize)",
            "note": "不会清理系统备用列表；效果因机器状态而异。",
        }
        operation_id = self.database.log_operation(
            "memory.trim_working_sets",
            "后台进程工作集",
            details=details,
            size_bytes=affected_bytes,
            freed_bytes=0,
            recoverable=False,
            status="completed",
        )
        text = (
            f"已请求压缩 {trimmed} 个进程的工作集"
            + (f"，{failed} 个失败" if failed else "")
            + f"。可用内存变化 {change / 1024 / 1024:+.1f} MB；效果因机器状态而异。"
        )
        if cancel_event is not None and cancel_event.is_set():
            text = "操作已取消；已完成的部分已写入日志。"
        return MemoryTrimReport(
            True,
            text,
            trimmed=trimmed,
            failed=failed,
            available_before=before,
            available_after=after,
            operation_id=operation_id,
            errors=errors,
            cancelled=bool(cancel_event and cancel_event.is_set()),
        )


class ProcessPriorityManager:
    """Lower a non-system process to Below Normal, with an undo record."""

    def __init__(self, database: Database) -> None:
        self.database = database

    def lower(self, pid: int, name: str = "") -> ActionResult:
        try:
            process = psutil.Process(int(pid))
        except psutil.NoSuchProcess:
            return ActionResult(False, "进程已退出。")
        except psutil.Error as exc:
            return ActionResult(False, f"无法访问进程：{exc}")
        if is_system_process(process):
            return ActionResult(False, "系统进程不允许调整优先级。")
        try:
            create_time = float(process.create_time())
            display_name = name or process.name()
        except psutil.Error as exc:
            return ActionResult(False, f"无法读取进程信息：{exc}")
        ok, message, old_nice = lower_process_priority(int(pid))
        if not ok or old_nice is None:
            return ActionResult(False, message)
        target_nice = int(getattr(psutil, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000))
        if old_nice == target_nice:
            return ActionResult(True, "进程已经是“低于正常”优先级，无需修改。", details={"changed": False})
        backup = {
            "kind": "process_priority",
            "pid": int(pid),
            "old_nice": int(old_nice),
            "create_time": create_time,
            "name": display_name,
        }
        operation_id = self.database.log_operation(
            "process.lower_priority",
            f"{display_name} (PID {pid})",
            details={
                "pid": int(pid),
                "name": display_name,
                "old_priority": old_nice,
                "new_priority": target_nice,
                "impact": "系统繁忙时该进程会更晚获得 CPU，可能变慢；不会终止进程。",
            },
            backup=backup,
            recoverable=True,
        )
        return ActionResult(
            True,
            "进程优先级已降为“低于正常”。可在回滚中心恢复。",
            operation_id,
            {"changed": True},
        )

    def restore(self, backup: dict | None) -> ActionResult:
        if not isinstance(backup, dict) or backup.get("kind") != "process_priority":
            return ActionResult(False, "不是可还原的进程优先级记录。")
        try:
            pid = int(backup["pid"])
            old_nice = int(backup["old_nice"])
            stored_create = float(backup.get("create_time", 0.0))
        except (KeyError, TypeError, ValueError):
            return ActionResult(False, "进程优先级回滚数据不完整。")
        try:
            current = psutil.Process(pid)
            if stored_create and abs(current.create_time() - stored_create) > 1.0:
                return ActionResult(False, "PID 已被其他进程复用，拒绝修改。")
        except psutil.NoSuchProcess:
            return ActionResult(False, "原进程已退出，无法恢复优先级。")
        except psutil.Error as exc:
            return ActionResult(False, f"无法访问原进程：{exc}")
        ok, message = restore_process_priority(pid, old_nice)
        return ActionResult(ok, message)


__all__ = [
    "MemoryAdvisor",
    "MemoryOptimizer",
    "MemoryTrimReport",
    "ProcessPriorityManager",
]
