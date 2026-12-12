"""Read-only service inventory and single-item start-type changes."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import time
from dataclasses import dataclass, field
from typing import Any

import psutil

from .logger import Database
from .models import ActionResult
from .startup_manager import extract_executable
from .windows_ops import get_file_company_name, is_admin, is_system_path

SC_MANAGER_CONNECT = 0x0001
SERVICE_CHANGE_CONFIG = 0x0002
SERVICE_NO_CHANGE = 0xFFFFFFFF
SERVICE_AUTO_START = 0x00000002
SERVICE_DEMAND_START = 0x00000003
SERVICE_DISABLED = 0x00000004
SERVICE_RUNNING = 0x00000004

PROTECT = "不建议禁用"
MANUAL = "通常可改为手动"
UNKNOWN = "未知，请自行判断"

_CRITICAL_NAMES = {
    "audiosrv",
    "audioendpointbuilder",
    "bfe",
    "cryptsvc",
    "dcomlaunch",
    "dhcp",
    "dnscache",
    "eventlog",
    "lanmanserver",
    "lanmanworkstation",
    "mpssvc",
    "nsi",
    "nvcontainerlocalsystem",
    "plugplay",
    "power",
    "profsvc",
    "rpcss",
    "rtkauduservice",
    "schedule",
    "securityhealthservice",
    "themes",
    "userManager".casefold(),
    "w32time",
    "wcmsvc",
    "windefend",
    "winmgmt",
    "wlansvc",
}
_MANUAL_WHITELIST = {
    "gupdate",
    "gupdatem",
    "googleupdateservice",
    "googleupdaterservice",
    "microsoftedgeupdate",
    "microsoftedgeupdatem",
    "edgeupdate",
    "edgeupdatem",
    "adobearmservice",
    "adobeupdateservice",
    "nvtelemetrycontainer",
}
_START_LABELS = {
    "automatic": "自动",
    "manual": "手动",
    "disabled": "禁用",
    "unknown": "未知",
}
_START_VALUES = {
    "automatic": SERVICE_AUTO_START,
    "manual": SERVICE_DEMAND_START,
    "disabled": SERVICE_DISABLED,
}


@dataclass(slots=True)
class ServiceItem:
    name: str
    display_name: str
    publisher: str
    start_type: str
    status: str
    suggestion: str
    binpath: str
    reason: str = ""


@dataclass(slots=True)
class ServiceScanResult:
    items: list[ServiceItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    scanned_at: float = field(default_factory=time.time)


class ServiceManager:
    def __init__(self, database: Database) -> None:
        self.database = database
        self._company_cache: dict[str, str | None] = {}
        self._advapi32: Any | None = None

    # ---------------------------------------------------------------- scan
    def scan(self) -> ServiceScanResult:
        result = ServiceScanResult()
        self._company_cache.clear()
        try:
            services = list(psutil.win_service_iter())
        except Exception as exc:
            result.warnings.append(f"无法枚举 Windows 服务：{exc}")
            return result
        seen = 0
        for service in services:
            seen += 1
            try:
                info = service.as_dict()
            except (psutil.Error, OSError):
                continue
            name = str(info.get("name") or "")
            display_name = str(info.get("display_name") or name)
            status = str(info.get("status") or "")
            start_type = str(info.get("start_type") or "")
            if status != "running" or start_type not in ("automatic", "manual"):
                continue
            binpath = str(info.get("binpath") or "")
            target = extract_executable(binpath)
            publisher = self._publisher(target)
            if publisher.casefold().startswith("microsoft"):
                continue
            if not publisher and target and is_system_path(target):
                # Cannot prove it is third-party; do not put a system service
                # in an editable list.
                continue
            suggestion, reason = self._suggest(name, target, publisher, start_type)
            result.items.append(
                ServiceItem(
                    name=name,
                    display_name=display_name,
                    publisher=publisher or "未知",
                    start_type=start_type,
                    status=status,
                    suggestion=suggestion,
                    binpath=binpath,
                    reason=reason,
                )
            )
        result.items.sort(
            key=lambda item: (
                0 if item.suggestion == MANUAL else 1,
                0 if item.suggestion == UNKNOWN else 1,
                item.display_name.casefold(),
            )
        )
        return result

    def _publisher(self, target: str) -> str:
        if not target:
            return ""
        if target in self._company_cache:
            return self._company_cache[target] or ""
        company = get_file_company_name(target)
        self._company_cache[target] = company
        return company or ""

    @staticmethod
    def _suggest(
        name: str,
        target: str,
        publisher: str,
        start_type: str,
    ) -> tuple[str, str]:
        lowered = name.casefold()
        path = target.casefold()
        if publisher.casefold().startswith("microsoft"):
            return PROTECT, "发布者为 Microsoft"
        if lowered in _CRITICAL_NAMES:
            return PROTECT, "服务名命中关键服务保护列表"
        critical_path_parts = (
            "\\windows\\system32\\",
            "\\windows\\syswow64\\",
            "\\windows\\system32\\drivers\\",
        )
        if any(part in path for part in critical_path_parts):
            return PROTECT, "程序位于 Windows 系统目录"
        if start_type == "automatic" and lowered in _MANUAL_WHITELIST:
            return MANUAL, "保守白名单中的第三方更新器/辅助服务"
        return UNKNOWN, ""

    # -------------------------------------------------------------- modify
    def set_to_manual(self, item: ServiceItem) -> ActionResult:
        if item.start_type != "automatic":
            return ActionResult(False, "只有当前为“自动”的服务才需要改为手动。")
        if not is_admin():
            return ActionResult(False, "修改服务启动类型需要管理员权限，请提权重试。")
        ok, error = self._change_start_type(item.name, SERVICE_DEMAND_START)
        if not ok:
            return ActionResult(False, f"修改服务启动类型失败：{error}")
        operation_id = self.database.log_operation(
            "service.set_start_type",
            f"{item.display_name}（{item.name}）",
            details={
                "service_name": item.name,
                "display_name": item.display_name,
                "publisher": item.publisher,
                "binpath": item.binpath,
                "suggestion": item.suggestion,
                "old_start_type": item.start_type,
                "new_start_type": "manual",
            },
            backup={
                "kind": "service_start_type",
                "name": item.name,
                "old_start_type": item.start_type,
                "display_name": item.display_name,
            },
            recoverable=True,
        )
        return ActionResult(
            True,
            f"服务“{item.display_name}”已改为手动启动。没有停止或重启该服务。",
            operation_id,
            {"start_type": "manual"},
        )

    def restore(self, backup: dict[str, Any] | None) -> ActionResult:
        if not isinstance(backup, dict) or backup.get("kind") != "service_start_type":
            return ActionResult(False, "不是可还原的服务启动类型记录。")
        try:
            name = str(backup["name"])
            old_start_type = str(backup["old_start_type"])
            value = _START_VALUES[old_start_type]
        except (KeyError, TypeError, ValueError):
            return ActionResult(False, "服务回滚数据不完整。")
        if not is_admin():
            return ActionResult(False, "恢复服务启动类型需要管理员权限，请提权重试。")
        ok, error = self._change_start_type(name, value)
        if not ok:
            return ActionResult(False, f"恢复服务启动类型失败：{error}")
        return ActionResult(True, f"服务“{name}”的启动类型已恢复为{_START_LABELS.get(old_start_type, old_start_type)}。")

    def _change_start_type(self, name: str, start_type: int) -> tuple[bool, str]:
        try:
            advapi32 = self._get_advapi32()
            scm = advapi32.OpenSCManagerW(None, None, SC_MANAGER_CONNECT)
            if not scm:
                return False, ctypes.FormatError(ctypes.get_last_error())
            try:
                service = advapi32.OpenServiceW(scm, name, SERVICE_CHANGE_CONFIG)
                if not service:
                    return False, ctypes.FormatError(ctypes.get_last_error())
                try:
                    result = advapi32.ChangeServiceConfigW(
                        service,
                        SERVICE_NO_CHANGE,
                        int(start_type),
                        SERVICE_NO_CHANGE,
                        None,
                        None,
                        None,
                        None,
                        None,
                        None,
                        None,
                    )
                    if not result:
                        return False, ctypes.FormatError(ctypes.get_last_error())
                    return True, ""
                finally:
                    advapi32.CloseServiceHandle(service)
            finally:
                advapi32.CloseServiceHandle(scm)
        except Exception as exc:
            return False, str(exc)

    def _get_advapi32(self) -> Any:
        if self._advapi32 is not None:
            return self._advapi32
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi32.OpenSCManagerW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
        ]
        advapi32.OpenSCManagerW.restype = wintypes.HANDLE
        advapi32.OpenServiceW.argtypes = [
            wintypes.HANDLE,
            wintypes.LPCWSTR,
            wintypes.DWORD,
        ]
        advapi32.OpenServiceW.restype = wintypes.HANDLE
        advapi32.ChangeServiceConfigW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
        ]
        advapi32.ChangeServiceConfigW.restype = wintypes.BOOL
        advapi32.CloseServiceHandle.argtypes = [wintypes.HANDLE]
        advapi32.CloseServiceHandle.restype = wintypes.BOOL
        self._advapi32 = advapi32
        return advapi32


__all__ = [
    "MANUAL",
    "PROTECT",
    "UNKNOWN",
    "ServiceItem",
    "ServiceManager",
    "ServiceScanResult",
]
