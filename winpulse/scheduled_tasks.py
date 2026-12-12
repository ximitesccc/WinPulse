"""Read-only scheduled-task inventory.

The underlying PowerShell query is shared with the startup manager
(``query_scheduled_logon_tasks`` filters the same structured task list), so
there is no second parser for localized ``schtasks`` output.
"""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass, field
from .formatting import format_timestamp
from .startup_manager import extract_executable
from .windows_ops import get_file_company_name, query_scheduled_tasks_all

TASK_TRIGGER_LABELS = {
    "logon": "登录时",
    "boot": "系统启动时",
    "idle": "空闲时",
}
TASK_STATE_LABELS = {
    "Ready": "就绪",
    "Running": "运行中",
    "Disabled": "已禁用",
    "Queued": "排队中",
    "Unknown": "未知",
}
_TASK_NEVER_RUN = 0x41303
_TASK_RUNNING = 0x41301
_TASK_TERMINATED = 0x41306


@dataclass(slots=True)
class ScheduledTaskItem:
    name: str
    path: str
    publisher: str
    triggers: tuple[str, ...]
    last_run_time: str
    last_result: int | None
    state: str
    execute: str

    @property
    def trigger_label(self) -> str:
        return " / ".join(
            TASK_TRIGGER_LABELS.get(trigger, trigger) for trigger in self.triggers
        )

    @property
    def state_label(self) -> str:
        return TASK_STATE_LABELS.get(self.state, self.state or "未知")

    @property
    def last_run_label(self) -> str:
        if not self.last_run_time:
            return "从未运行"
        try:
            display = format_timestamp(self.last_run_time)
        except Exception:
            return self.last_run_time
        if self.last_result == _TASK_NEVER_RUN:
            return "从未运行"
        return display

    @property
    def result_label(self) -> str:
        if self.last_result is None or self.last_result == _TASK_NEVER_RUN:
            return "从未运行"
        if self.last_result == 0:
            return "成功"
        if self.last_result == _TASK_RUNNING:
            return "运行中"
        if self.last_result == _TASK_TERMINATED:
            return "已终止"
        if self.last_result > 0x80000000:
            return f"失败（0x{self.last_result:08X}）"
        return f"失败（0x{self.last_result:X}）"

    @property
    def is_microsoft(self) -> bool:
        return (
            self.publisher.casefold().startswith("microsoft")
            or self.path.casefold().startswith("\\microsoft\\")
        )


@dataclass(slots=True)
class ScheduledTaskScan:
    items: list[ScheduledTaskItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    scanned_at: float = field(default_factory=time.time)


class ScheduledTaskManager:
    def __init__(self) -> None:
        self._publisher_cache: dict[str, str | None] = {}

    def _publisher(self, execute: str) -> str:
        target = extract_executable(execute)
        if not target:
            return ""
        if target in self._publisher_cache:
            return self._publisher_cache[target] or ""
        value = get_file_company_name(target)
        self._publisher_cache[target] = value
        return value or ""

    def scan(self) -> ScheduledTaskScan:
        result = ScheduledTaskScan()
        tasks, error = query_scheduled_tasks_all()
        if error:
            result.warnings.append(error)
            return result
        for task in tasks:
            triggers = task.get("trigger_types") or []
            relevant = tuple(
                trigger
                for trigger in ("logon", "boot", "idle")
                if trigger in triggers
            )
            if not relevant:
                continue
            execute = str(task.get("execute") or "")
            author = str(task.get("author") or "").strip()
            publisher = author or self._publisher(execute) or "未知"
            name = str(task.get("task_name") or "")
            if not name:
                continue
            last_result_raw = task.get("last_task_result")
            try:
                last_result = int(last_result_raw) if last_result_raw is not None else None
            except (TypeError, ValueError):
                last_result = None
            result.items.append(
                ScheduledTaskItem(
                    name=name,
                    path=str(task.get("task_path") or "\\"),
                    publisher=publisher,
                    triggers=relevant,
                    last_run_time=str(task.get("last_run_time") or ""),
                    last_result=last_result,
                    state=str(task.get("state") or ""),
                    execute=execute,
                )
            )
        result.items.sort(
            key=lambda item: (
                0 if not item.is_microsoft else 1,
                item.path.casefold(),
                item.name.casefold(),
            )
        )
        return result


def open_task_scheduler() -> tuple[bool, str]:
    """Open the Task Scheduler console; read-only convenience only."""

    try:
        subprocess.Popen(["mmc.exe", "taskschd.msc"], close_fds=True)
        return True, "已打开任务计划程序。"
    except OSError as exc:
        return False, f"无法打开任务计划程序：{exc}"


__all__ = [
    "ScheduledTaskItem",
    "ScheduledTaskManager",
    "ScheduledTaskScan",
    "open_task_scheduler",
]
