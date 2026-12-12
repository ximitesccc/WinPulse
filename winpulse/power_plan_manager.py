"""Enumerate and switch existing Windows power plans.

The module never creates, deletes or edits a power plan.  It only calls
``powercfg /setactive`` with a GUID that was enumerated at runtime.
"""

from __future__ import annotations

import locale
import re
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any

from .logger import Database
from .models import ActionResult

_GUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b"
)
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_PERMISSION_MARKERS = (
    "access is denied",
    "access denied",
    "拒绝访问",
    "管理员",
    "administrator",
    "0x5",
)


@dataclass(slots=True)
class PowerPlan:
    guid: str
    name: str
    active: bool = False


@dataclass(slots=True)
class PowerPlanScan:
    plans: list[PowerPlan] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    scanned_at: float = 0.0

    @property
    def available(self) -> bool:
        return not self.warnings and bool(self.plans)

    @property
    def active_plan(self) -> PowerPlan | None:
        for plan in self.plans:
            if plan.active:
                return plan
        return None


def parse_power_plan_list(output: str) -> list[PowerPlan]:
    """Parse GUIDs without assuming localized headings or plan names."""

    plans: list[PowerPlan] = []
    seen: set[str] = set()
    for line in output.splitlines():
        match = _GUID_RE.search(line)
        if not match:
            continue
        guid = match.group(0).lower()
        if guid in seen:
            continue
        tail = line[match.end() :].strip()
        active = "*" in tail or "*" in line[: match.start()]
        tail = tail.replace("*", "").strip()
        name = tail.strip().strip("()（）").strip()
        if not name:
            name = guid
        plans.append(PowerPlan(guid=guid, name=name, active=active))
        seen.add(guid)
    return plans


def is_high_performance(plan: PowerPlan) -> bool:
    folded = plan.name.casefold()
    return "性能" in plan.name or "performance" in folded


class PowerPlanManager:
    def __init__(self, database: Database) -> None:
        self.database = database

    def list_plans(self) -> PowerPlanScan:
        result = PowerPlanScan(scanned_at=time.time())
        code, out, err, timed_out = self._run_powercfg(["/list"], timeout=10)
        if timed_out:
            result.warnings.append("读取电源计划列表超时。")
            return result
        if code != 0:
            result.warnings.append(err or out or "无法读取电源计划列表。")
            return result
        if not out:
            result.warnings.append("无法读取电源计划列表：输出为空。")
            return result
        result.plans = parse_power_plan_list(out)
        if not result.plans:
            result.warnings.append("无法解析电源计划列表。")
        elif not result.active_plan:
            result.warnings.append("未找到当前活动电源计划的标记。")
        return result

    def set_active(self, target: PowerPlan) -> ActionResult:
        scan = self.list_plans()
        if not scan.available:
            return ActionResult(False, "无法读取电源计划列表，未执行切换。")
        current = scan.active_plan
        actual = next(
            (plan for plan in scan.plans if plan.guid.casefold() == target.guid.casefold()),
            None,
        )
        if actual is None:
            return ActionResult(False, "目标电源计划已不存在，未执行切换。")
        if current is not None and current.guid == actual.guid:
            return ActionResult(True, f"当前已经使用“{actual.name}”，无需切换。")
        old_guid = current.guid if current else "unknown"
        old_name = current.name if current else "未知"
        code, out, err, timed_out = self._run_powercfg(
            ["/setactive", actual.guid], timeout=15
        )
        combined = f"{out}\n{err}".strip()
        permission = self._permission_denied(combined)
        success = code == 0 and not timed_out
        details = {
            "result": "success" if success else ("permission_denied" if permission else "failed"),
            "old_guid": old_guid,
            "old_name": old_name,
            "target_guid": actual.guid,
            "target_name": actual.name,
            "timed_out": timed_out,
            "exit_code": code,
        }
        if success:
            operation_id = self.database.log_operation(
                "power.set_active",
                actual.name,
                details=details,
                backup={
                    "kind": "power_plan",
                    "old_guid": old_guid,
                    "old_name": old_name,
                    "new_guid": actual.guid,
                    "new_name": actual.name,
                },
                recoverable=True,
            )
            return ActionResult(
                True,
                f"已切换到“{actual.name}”。未修改任何计划内部设置。",
                operation_id,
                {"guid": actual.guid, "name": actual.name},
            )
        if timed_out:
            message = "切换电源计划超时。"
        elif permission:
            message = "切换电源计划需要管理员权限，请以管理员身份运行本工具后重试。"
        else:
            message = f"切换电源计划失败：{combined or '未知错误'}"
        operation_id = self.database.log_operation(
            "power.set_active",
            actual.name,
            details=details,
            backup=None,
            recoverable=False,
            status="failed",
            error=message,
        )
        return ActionResult(
            False,
            message,
            operation_id,
            {"permission": permission, "exit_code": code},
        )

    def restore(self, backup: dict[str, Any] | None) -> ActionResult:
        if not isinstance(backup, dict) or backup.get("kind") != "power_plan":
            return ActionResult(False, "不是可还原的电源计划记录。")
        old_guid = str(backup.get("old_guid") or "").casefold()
        if not _GUID_RE.fullmatch(old_guid):
            return ActionResult(False, "电源计划回滚数据不完整。")
        scan = self.list_plans()
        if not scan.available:
            return ActionResult(False, "无法读取电源计划列表，未执行回滚。")
        target = next(
            (plan for plan in scan.plans if plan.guid.casefold() == old_guid),
            None,
        )
        if target is None:
            return ActionResult(False, "不可用，原始电源计划已不存在。")
        current = scan.active_plan
        if current is not None and current.guid == target.guid:
            return ActionResult(True, f"当前已经恢复到“{target.name}”。")
        code, out, err, timed_out = self._run_powercfg(
            ["/setactive", target.guid], timeout=15
        )
        combined = f"{out}\n{err}".strip()
        if code == 0 and not timed_out:
            return ActionResult(True, f"已恢复到“{target.name}”。")
        if self._permission_denied(combined):
            return ActionResult(
                False,
                "切换电源计划需要管理员权限，请以管理员身份运行本工具后重试。",
            )
        return ActionResult(False, f"回滚电源计划失败：{combined or '未知错误'}")

    @staticmethod
    def _permission_denied(output: str) -> bool:
        folded = output.casefold()
        return any(marker.casefold() in folded for marker in _PERMISSION_MARKERS)

    @staticmethod
    def _run_powercfg(
        arguments: list[str], timeout: float = 15.0
    ) -> tuple[int | None, str, str, bool]:
        try:
            completed = subprocess.run(
                ["powercfg", *arguments],
                capture_output=True,
                text=True,
                encoding=locale.getpreferredencoding(False) or "utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=_CREATE_NO_WINDOW,
            )
            return completed.returncode, completed.stdout, completed.stderr, False
        except subprocess.TimeoutExpired as exc:
            output = exc.stdout or ""
            if isinstance(output, bytes):
                output = output.decode(locale.getpreferredencoding(False), errors="replace")
            return None, str(output), "timeout", True
        except (OSError, ValueError) as exc:
            return None, "", str(exc), False


__all__ = [
    "PowerPlan",
    "PowerPlanManager",
    "PowerPlanScan",
    "is_high_performance",
    "parse_power_plan_list",
]
