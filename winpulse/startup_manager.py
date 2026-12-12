"""Enumerate and toggle Windows startup entries.

Design notes
------------
* Run / Run32 / StartupFolder state is controlled by the undocumented-but-
  stable ``StartupApproved`` binary values.  We never delete the original
  registry value or shortcut.
* Logon-triggered scheduled tasks have no StartupApproved equivalent.  They are
  enumerated via PowerShell ``Get-ScheduledTask`` and toggled with
  ``Disable-ScheduledTask`` / ``Enable-ScheduledTask``.  Using structured
  objects avoids parsing localised ``schtasks`` text.
* Entries in system directories or published by Microsoft are protected.
  Protected entries are displayed but cannot be changed.
"""

from __future__ import annotations

import base64
import os
import time
import winreg
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .logger import Database
from .models import ActionResult, StartupItem
from .windows_ops import (
    IS_WINDOWS,
    get_file_company_name,
    get_scheduled_task_enabled,
    is_admin,
    is_system_path,
    query_scheduled_logon_tasks,
    resolve_shortcut_target,
    set_scheduled_task_enabled,
)

KEY_READ = winreg.KEY_READ if winreg else 0
KEY_WRITE = winreg.KEY_SET_VALUE if winreg else 0
KEY_WOW64_64 = getattr(winreg, "KEY_WOW64_64KEY", 0) if winreg else 0
KEY_WOW64_32 = getattr(winreg, "KEY_WOW64_32KEY", 0) if winreg else 0

RUN_SPECS: list[dict[str, Any]] = [
    {
        "hive": "HKCU",
        "subkey": r"Software\Microsoft\Windows\CurrentVersion\Run",
        "view": 0,
        "source": r"注册表 HKCU Run",
        "approval_hive": "HKCU",
        "approval_key": r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run",
        "approval_view": 0,
        "requires_admin": False,
    },
    {
        "hive": "HKLM",
        "subkey": r"Software\Microsoft\Windows\CurrentVersion\Run",
        "view": KEY_WOW64_64,
        "source": r"注册表 HKLM Run（64 位）",
        "approval_hive": "HKLM",
        "approval_key": r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run",
        "approval_view": KEY_WOW64_64,
        "requires_admin": True,
    },
    {
        "hive": "HKLM",
        "subkey": r"Software\Microsoft\Windows\CurrentVersion\Run",
        "view": KEY_WOW64_32,
        "source": r"注册表 HKLM Run（32 位）",
        "approval_hive": "HKLM",
        "approval_key": r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run32",
        "approval_view": KEY_WOW64_64,
        "requires_admin": True,
    },
]

STARTUP_FOLDER_SPECS: list[dict[str, Any]] = [
    {
        "folder": Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming"))
        / "Microsoft/Windows/Start Menu/Programs/Startup",
        "source": "启动文件夹（当前用户）",
        "approval_hive": "HKCU",
        "approval_key": r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder",
        "requires_admin": False,
    },
    {
        "folder": Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
        / "Microsoft/Windows/Start Menu/Programs/Startup",
        "source": "启动文件夹（所有用户）",
        "approval_hive": "HKLM",
        "approval_key": r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder",
        "requires_admin": True,
    },
]


@dataclass(slots=True)
class StartupScanResult:
    items: list[StartupItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    scanned_at: float = field(default_factory=time.time)


def extract_executable(command: str) -> str:
    """Best-effort extraction of the image path from a Run-style command."""

    text = os.path.expandvars((command or "").strip())
    if not text:
        return ""
    if text.startswith('"'):
        end = text.find('"', 1)
        if end > 1:
            return text[1:end].strip()
    lower = text.lower()
    for extension in (".exe", ".com", ".bat", ".cmd", ".lnk", ".url"):
        start = 0
        while True:
            index = lower.find(extension, start)
            if index < 0:
                break
            after_index = index + len(extension)
            after = lower[after_index : after_index + 1]
            if after in ("", " ", "\t", ",", ";"):
                return text[:after_index].strip().strip(",")
            start = after_index
    return text.split(" ", 1)[0].strip().strip(",")


def _hive_constant(name: str) -> Any:
    if winreg is None:
        raise RuntimeError("winreg 不可用")
    if name == "HKCU":
        return winreg.HKEY_CURRENT_USER
    if name == "HKLM":
        return winreg.HKEY_LOCAL_MACHINE
    raise ValueError(f"未知注册表根键：{name}")


def _open_key(hive: str, subkey: str, view: int, access: int) -> Any:
    if winreg is None:
        raise RuntimeError("winreg 不可用")
    try:
        return winreg.OpenKey(
            _hive_constant(hive), subkey, 0, access | view
        )
    except OSError:
        # A 64-bit view flag can be rejected on a 32-bit OS.  Retrying without
        # it is better than hiding all Run entries.
        if view:
            return winreg.OpenKey(_hive_constant(hive), subkey, 0, access)
        raise


def _read_approval(
    hive: str,
    key_path: str,
    value_name: str,
    view: int,
) -> tuple[bool, bytes | None]:
    try:
        key = _open_key(hive, key_path, view, KEY_READ)
    except FileNotFoundError:
        return False, None
    except OSError:
        return False, None
    try:
        value, value_type = winreg.QueryValueEx(key, value_name)
        if value_type == winreg.REG_BINARY and isinstance(value, (bytes, bytearray)):
            return True, bytes(value)
        return True, None
    except FileNotFoundError:
        return False, None
    except OSError:
        return False, None
    finally:
        winreg.CloseKey(key)


def _approval_enabled(existed: bool, raw: bytes | None) -> bool:
    if not existed or not raw:
        return True
    first = raw[0]
    if first == 0x02:
        return True
    if first in (0x03, 0x06):
        return False
    return True


def _write_approval(
    hive: str,
    key_path: str,
    value_name: str,
    view: int,
    *,
    enabled: bool,
) -> None:
    if winreg is None:
        raise RuntimeError("winreg 不可用")
    try:
        key = _open_key(hive, key_path, view, KEY_READ | KEY_WRITE)
    except FileNotFoundError:
        key = winreg.CreateKeyEx(
            _hive_constant(hive),
            key_path,
            0,
            KEY_READ | KEY_WRITE | view,
        )
    try:
        try:
            existing, _ = winreg.QueryValueEx(key, value_name)
            raw = bytearray(existing if isinstance(existing, (bytes, bytearray)) else b"")
        except FileNotFoundError:
            raw = bytearray()
        if len(raw) < 12:
            raw.extend(b"\x00" * (12 - len(raw)))
        raw[0] = 0x02 if enabled else 0x03
        winreg.SetValueEx(key, value_name, 0, winreg.REG_BINARY, bytes(raw))
        winreg.FlushKey(key)
    finally:
        winreg.CloseKey(key)


def _b64(value: bytes | None) -> str | None:
    if value is None:
        return None
    return base64.b64encode(value).decode("ascii")


def _unb64(value: str | None) -> bytes | None:
    if not value:
        return None
    return base64.b64decode(value.encode("ascii"))


class StartupManager:
    def __init__(self, database: Database) -> None:
        self.database = database
        self._shortcut_cache: dict[str, str | None] = {}
        self._company_cache: dict[str, str | None] = {}

    # ---------------------------------------------------------------- scan
    def scan(self) -> StartupScanResult:
        result = StartupScanResult()
        if not IS_WINDOWS:
            result.warnings.append("启动项管理仅支持 Windows。")
            return result
        self._shortcut_cache.clear()
        self._company_cache.clear()
        found: dict[str, StartupItem] = {}
        for spec in RUN_SPECS:
            try:
                self._scan_run_spec(spec, found)
            except Exception as exc:
                result.warnings.append(f"{spec['source']} 读取失败：{exc}")
        for spec in STARTUP_FOLDER_SPECS:
            try:
                self._scan_folder_spec(spec, found)
            except Exception as exc:
                result.warnings.append(f"{spec['source']} 读取失败：{exc}")
        try:
            self._scan_scheduled_tasks(found, result.warnings)
        except Exception as exc:
            result.warnings.append(f"登录计划任务读取失败：{exc}")
        result.items = sorted(
            found.values(),
            key=lambda item: (
                0 if item.protected else 1,
                0 if item.recommended_disable else 1,
                item.source,
                item.name.casefold(),
            ),
        )
        return result

    def _scan_run_spec(
        self,
        spec: dict[str, Any],
        found: dict[str, StartupItem],
    ) -> None:
        try:
            key = _open_key(spec["hive"], spec["subkey"], spec["view"], KEY_READ)
        except FileNotFoundError:
            return
        try:
            index = 0
            while True:
                try:
                    name, data, value_type = winreg.EnumValue(key, index)
                except OSError:
                    break
                index += 1
                if not isinstance(name, str):
                    continue
                command = self._value_to_text(data, value_type)
                target_path = extract_executable(command)
                publisher = self._publisher_for(target_path)
                protected, reason = self._protection_for(
                    target_path, publisher, "registry"
                )
                approval_existed, approval_raw = _read_approval(
                    spec["approval_hive"],
                    spec["approval_key"],
                    name,
                    spec["approval_view"],
                )
                enabled = _approval_enabled(approval_existed, approval_raw)
                missing = self._is_missing_target(target_path)
                recommended = missing and not protected
                item = StartupItem(
                    item_id=f"run:{spec['hive']}:{spec['source']}:{name}",
                    name=name or "(默认值)",
                    source=spec["source"],
                    command=command,
                    publisher=publisher,
                    enabled=enabled,
                    protected=protected,
                    protection_reason=reason,
                    recommended_disable=recommended,
                    recommendation_reason="启动目标不存在，可能是残留项。" if recommended else "",
                    can_toggle=not protected,
                    requires_admin=bool(spec["requires_admin"]) and not is_admin(),
                    kind="registry",
                    target_path=target_path,
                    meta={
                        "hive": spec["approval_hive"],
                        "key": spec["approval_key"],
                        "view": spec["approval_view"],
                        "value_name": name,
                        "approval_existed": approval_existed,
                        "approval_raw_b64": _b64(approval_raw),
                        "source": spec["source"],
                    },
                )
                found[item.item_id] = item
        finally:
            winreg.CloseKey(key)

    def _scan_folder_spec(
        self,
        spec: dict[str, Any],
        found: dict[str, StartupItem],
    ) -> None:
        folder: Path = spec["folder"]
        if not folder.is_dir():
            return
        for entry in sorted(folder.iterdir(), key=lambda item: item.name.casefold()):
            if entry.name.lower() in ("desktop.ini",):
                continue
            if entry.is_symlink() or not entry.is_file():
                continue
            target = str(entry)
            if entry.suffix.lower() == ".lnk":
                target = self._resolve_shortcut(str(entry)) or ""
            elif entry.suffix.lower() == ".url":
                target = ""
            publisher = self._publisher_for(target) if target else "未知"
            protected, reason = self._protection_for(target, publisher, "startup_folder")
            approval_existed, approval_raw = _read_approval(
                spec["approval_hive"],
                spec["approval_key"],
                entry.name,
                0 if spec["approval_hive"] == "HKCU" else KEY_WOW64_64,
            )
            enabled = _approval_enabled(approval_existed, approval_raw)
            missing = self._is_missing_target(target) if target else False
            recommended = missing and not protected
            item = StartupItem(
                item_id=f"folder:{spec['source']}:{entry.name}",
                name=entry.stem,
                source=spec["source"],
                command=str(entry) if not target else f"{entry} -> {target}",
                publisher=publisher,
                enabled=enabled,
                protected=protected,
                protection_reason=reason,
                recommended_disable=recommended,
                recommendation_reason="快捷方式目标不存在，可能是残留项。" if recommended else "",
                can_toggle=not protected,
                requires_admin=bool(spec["requires_admin"]) and not is_admin(),
                kind="startup_folder",
                target_path=target or str(entry),
                meta={
                    "hive": spec["approval_hive"],
                    "key": spec["approval_key"],
                    "view": 0 if spec["approval_hive"] == "HKCU" else KEY_WOW64_64,
                    "value_name": entry.name,
                    "approval_existed": approval_existed,
                    "approval_raw_b64": _b64(approval_raw),
                    "source": spec["source"],
                    "shortcut_path": str(entry),
                },
            )
            found[item.item_id] = item

    def _scan_scheduled_tasks(
        self,
        found: dict[str, StartupItem],
        warnings: list[str],
    ) -> None:
        tasks, error = query_scheduled_logon_tasks()
        if error:
            warnings.append(error)
        for task in tasks:
            task_path = str(task.get("task_path") or "\\")
            task_name = str(task.get("task_name") or "")
            if not task_name:
                continue
            state = str(task.get("state") or "")
            enabled = state.casefold() != "disabled"
            execute = str(task.get("execute") or "")
            arguments = str(task.get("arguments") or "")
            command = (execute + (" " + arguments if arguments else "")).strip()
            author = str(task.get("author") or "").strip()
            publisher = author or "未知"
            protected = False
            reasons: list[str] = []
            normalized_path = task_path.casefold()
            if normalized_path.startswith("\\microsoft\\"):
                protected = True
                reasons.append("Microsoft 系统计划任务")
            if author.casefold().startswith("microsoft"):
                protected = True
                reasons.append("发布者为 Microsoft")
            if execute and is_system_path(execute):
                protected = True
                reasons.append("程序位于系统目录")
            requires_admin = (
                not protected
                and (
                    normalized_path.startswith("\\microsoft\\")
                    or normalized_path.startswith("\\windows\\")
                    or author.casefold().startswith("microsoft")
                )
            )
            item = StartupItem(
                item_id=f"task:{task_path}{task_name}",
                name=task_name,
                source="登录计划任务",
                command=command,
                publisher=publisher,
                enabled=enabled,
                protected=protected,
                protection_reason="；".join(reasons),
                recommended_disable=False,
                recommendation_reason="",
                can_toggle=not protected,
                requires_admin=requires_admin,
                kind="scheduled_task",
                target_path=execute,
                meta={
                    "task_path": task_path,
                    "task_name": task_name,
                    "was_enabled": enabled,
                    "source": "登录计划任务",
                },
            )
            found[item.item_id] = item

    # --------------------------------------------------------------- toggle
    def set_enabled(self, item: StartupItem, enabled: bool) -> ActionResult:
        if item.protected:
            return ActionResult(False, f"受保护项目不可修改：{item.protection_reason or '系统关键项'}")
        if item.kind in ("registry", "startup_folder"):
            return self._set_registry_enabled(item, enabled)
        if item.kind == "scheduled_task":
            return self._set_task_enabled(item, enabled)
        return ActionResult(False, "未知的启动项类型。")

    def _set_registry_enabled(self, item: StartupItem, enabled: bool) -> ActionResult:
        meta = item.meta
        hive = str(meta.get("hive", "HKCU"))
        key_path = str(meta.get("key", ""))
        value_name = str(meta.get("value_name", item.name))
        view = int(meta.get("view", 0))
        if not key_path:
            return ActionResult(False, "启动项缺少审批位位置信息。")
        existed, raw = _read_approval(hive, key_path, value_name, view)
        backup = {
            "kind": "startup_approval",
            "hive": hive,
            "key": key_path,
            "view": view,
            "value_name": value_name,
            "approval_existed": existed,
            "approval_raw_b64": _b64(raw),
        }
        try:
            _write_approval(hive, key_path, value_name, view, enabled=enabled)
        except PermissionError:
            return ActionResult(False, "写入 StartupApproved 被拒绝，请以管理员身份重启后再试。")
        except OSError as exc:
            return ActionResult(False, f"写入 StartupApproved 失败：{exc}")
        action = "startup.enable" if enabled else "startup.disable"
        operation_id = self.database.log_operation(
            action,
            f"{item.name}（{item.source}）",
            details={
                "name": item.name,
                "source": item.source,
                "kind": item.kind,
                "command": item.command,
                "publisher": item.publisher,
                "method": "StartupApproved",
                "new_state": enabled,
            },
            backup=backup,
            recoverable=True,
        )
        return ActionResult(
            True,
            "启动项已启用。" if enabled else "启动项已禁用。原始条目未被删除。",
            operation_id,
            {"enabled": enabled},
        )

    def _set_task_enabled(self, item: StartupItem, enabled: bool) -> ActionResult:
        task_path = str(item.meta.get("task_path", "\\"))
        task_name = str(item.meta.get("task_name", item.name))
        current, error = get_scheduled_task_enabled(task_path, task_name)
        if current is None:
            return ActionResult(False, f"无法读取计划任务当前状态：{error}")
        if current == enabled:
            return ActionResult(
                True,
                "计划任务已经是目标状态。" if enabled else "计划任务已经处于禁用状态。",
                details={"enabled": enabled, "changed": False},
            )
        backup = {
            "kind": "scheduled_task",
            "task_path": task_path,
            "task_name": task_name,
            "was_enabled": current,
        }
        ok, message = set_scheduled_task_enabled(task_path, task_name, enabled)
        if not ok:
            return ActionResult(False, f"修改计划任务失败：{message}")
        action = "startup.enable" if enabled else "startup.disable"
        operation_id = self.database.log_operation(
            action,
            f"{task_name}（登录计划任务）",
            details={
                "name": task_name,
                "source": item.source,
                "kind": item.kind,
                "task_path": task_path,
                "command": item.command,
                "publisher": item.publisher,
                "method": "Task Scheduler",
                "new_state": enabled,
            },
            backup=backup,
            recoverable=True,
        )
        return ActionResult(
            True,
            "计划任务已启用。" if enabled else "计划任务已禁用，可在任务计划程序中恢复。",
            operation_id,
            {"enabled": enabled},
        )

    # -------------------------------------------------------------- restore
    def restore(self, backup: dict[str, Any] | None) -> ActionResult:
        if not isinstance(backup, dict):
            return ActionResult(False, "回滚数据缺失或格式错误。")
        kind = backup.get("kind")
        if kind == "startup_approval":
            try:
                hive = str(backup["hive"])
                key_path = str(backup["key"])
                view = int(backup.get("view", 0))
                value_name = str(backup["value_name"])
                existed = bool(backup.get("approval_existed"))
                raw = _unb64(backup.get("approval_raw_b64"))
                if existed:
                    _restore_approval_value(hive, key_path, value_name, view, raw)
                else:
                    _delete_approval_value(hive, key_path, value_name, view)
                return ActionResult(True, "启动项审批位已恢复到修改前状态。")
            except PermissionError:
                return ActionResult(False, "恢复审批位需要管理员权限，请提权重试。")
            except (KeyError, ValueError, OSError) as exc:
                return ActionResult(False, f"恢复启动项失败：{exc}")
        if kind == "scheduled_task":
            try:
                task_path = str(backup["task_path"])
                task_name = str(backup["task_name"])
                was_enabled = bool(backup["was_enabled"])
                ok, message = set_scheduled_task_enabled(task_path, task_name, was_enabled)
                if not ok:
                    return ActionResult(False, f"恢复计划任务失败：{message}")
                return ActionResult(True, "计划任务已恢复到修改前状态。")
            except (KeyError, ValueError) as exc:
                return ActionResult(False, f"恢复计划任务失败：{exc}")
        return ActionResult(False, "不支持的回滚数据类型。")

    # --------------------------------------------------------------- helpers
    def _publisher_for(self, target_path: str) -> str:
        if not target_path:
            return "未知"
        path = os.path.expandvars(target_path.strip().strip('"'))
        if path in self._company_cache:
            return self._company_cache[path] or "未知"
        company = get_file_company_name(path)
        self._company_cache[path] = company
        return company or "未知"

    def _resolve_shortcut(self, path: str) -> str | None:
        if path in self._shortcut_cache:
            return self._shortcut_cache[path]
        target = resolve_shortcut_target(path)
        self._shortcut_cache[path] = target
        return target

    @staticmethod
    def _value_to_text(data: Any, value_type: int) -> str:
        if isinstance(data, str):
            return data
        if isinstance(data, (bytes, bytearray)):
            try:
                return bytes(data).decode("utf-16-le", errors="replace").strip("\x00")
            except Exception:
                return bytes(data).decode("utf-8", errors="replace")
        return str(data)

    @staticmethod
    def _is_missing_target(target_path: str) -> bool:
        if not target_path:
            return False
        path = os.path.expandvars(target_path.strip().strip('"'))
        if not path or not os.path.isabs(path):
            return False
        return not os.path.exists(path)

    @staticmethod
    def _protection_for(
        target_path: str,
        publisher: str,
        kind: str,
    ) -> tuple[bool, str]:
        reasons: list[str] = []
        if target_path and is_system_path(target_path):
            reasons.append("程序位于 Windows 系统目录")
        if publisher.casefold().startswith("microsoft"):
            reasons.append("发布者为 Microsoft")
        if kind == "startup_folder" and not target_path:
            # An unresolved shortcut is not automatically unsafe, but we do not
            # have enough information to recommend disabling it either.
            pass
        return bool(reasons), "；".join(reasons)


def _restore_approval_value(
    hive: str,
    key_path: str,
    value_name: str,
    view: int,
    raw: bytes | None,
) -> None:
    if winreg is None:
        raise RuntimeError("winreg 不可用")
    key = _open_key(hive, key_path, view, KEY_READ | KEY_WRITE)
    try:
        winreg.SetValueEx(
            key,
            value_name,
            0,
            winreg.REG_BINARY,
            raw if raw is not None else b"\x02" + b"\x00" * 11,
        )
        winreg.FlushKey(key)
    finally:
        winreg.CloseKey(key)


def _delete_approval_value(
    hive: str,
    key_path: str,
    value_name: str,
    view: int,
) -> None:
    if winreg is None:
        raise RuntimeError("winreg 不可用")
    try:
        key = _open_key(hive, key_path, view, KEY_WRITE)
    except FileNotFoundError:
        return
    try:
        try:
            winreg.DeleteValue(key, value_name)
        except FileNotFoundError:
            pass
        winreg.FlushKey(key)
    finally:
        winreg.CloseKey(key)


__all__ = [
    "StartupManager",
    "StartupScanResult",
    "extract_executable",
    "_approval_enabled",
]
