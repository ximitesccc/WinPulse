"""All Windows-specific low-level operations live in this module.

Keeping ``ctypes``, registry-adjacent PowerShell calls and psutil process
manipulation here makes the higher-level operation modules easier to review and
test.  Every function returns a readable error instead of letting a raw
Win32 exception escape into the GUI.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

IS_WINDOWS = sys.platform == "win32"
CREATE_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0

# Win32 access rights / flags
PROCESS_SET_QUOTA = 0x0100
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
FILE_ATTRIBUTE_REPARSE_POINT = 0x0400

_SYSTEM_USERNAMES = {
    "NT AUTHORITY\\SYSTEM",
    "NT AUTHORITY\\LOCAL SERVICE",
    "NT AUTHORITY\\NETWORK SERVICE",
    "NT SERVICE\\TRUSTEDINSTALLER",
    "NT SERVICE\\SYSTEM",
}


@dataclass(slots=True)
class CommitMemory:
    total: int
    limit: int
    peak: int
    percent: float


class _PERFORMANCE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("CommitTotal", ctypes.c_size_t),
        ("CommitLimit", ctypes.c_size_t),
        ("CommitPeak", ctypes.c_size_t),
        ("PhysicalTotal", ctypes.c_size_t),
        ("PhysicalAvailable", ctypes.c_size_t),
        ("SystemCache", ctypes.c_size_t),
        ("KernelTotal", ctypes.c_size_t),
        ("KernelPaged", ctypes.c_size_t),
        ("KernelNonpaged", ctypes.c_size_t),
        ("PageSize", ctypes.c_size_t),
        ("HandleCount", wintypes.DWORD),
        ("ProcessCount", wintypes.DWORD),
        ("ThreadCount", wintypes.DWORD),
    ]


class _SHQUERYRBINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("i64Size", ctypes.c_longlong),
        ("i64NumItems", ctypes.c_longlong),
    ]


# ---------------------------------------------------------------------------
# Elevation / generic process execution
# ---------------------------------------------------------------------------
def is_admin() -> bool:
    if not IS_WINDOWS:
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin(
    script_path: str,
    args: list[str] | None = None,
) -> tuple[bool, str]:
    """Start a second process elevated; the caller should then exit.

    UAC cannot be raised inside an already-running standard process, so the
    safe design is an explicit relaunch button rather than silently asking for
    elevation on every action.
    """

    if not IS_WINDOWS:
        return False, "仅支持 Windows。"
    if is_admin():
        return False, "当前进程已经是管理员权限。"
    args = list(args or [])
    frozen = bool(getattr(sys, "frozen", False))
    executable = sys.executable
    if frozen:
        parameters = subprocess.list2cmdline(args)
        workdir = str(Path(script_path).resolve().parent)
    else:
        parameters = subprocess.list2cmdline([os.path.abspath(script_path), *args])
        workdir = str(Path(script_path).resolve().parent)
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.ShellExecuteW.argtypes = [
            wintypes.HWND,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            ctypes.c_int,
        ]
        shell32.ShellExecuteW.restype = ctypes.c_void_p
        result = shell32.ShellExecuteW(
            None,
            "runas",
            executable,
            parameters,
            workdir,
            1,
        )
        code = int(result or 0)
        if code <= 32:
            return False, f"无法启动提权进程（ShellExecute 返回 {code}）。"
        return True, "已请求以管理员身份重启。"
    except Exception as exc:
        return False, f"无法启动提权进程：{exc}"


def run_powershell(
    script: str,
    *,
    env_extra: dict[str, str] | None = None,
    timeout: int = 45,
) -> tuple[bool, str, str]:
    """Run a fixed PowerShell script without interpolating untrusted values.

    Values that come from Windows (task names, paths) must be passed through
    environment variables and read with ``$env:...`` in the script.
    """

    if not IS_WINDOWS:
        return False, "", "仅支持 Windows。"
    preamble = (
        "$ProgressPreference='SilentlyContinue'; "
        "$OutputEncoding=[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
    )
    env = dict(os.environ)
    if env_extra:
        env.update({str(key): str(value) for key, value in env_extra.items()})
    try:
        completed = subprocess.run(
            [
                "powershell.exe",
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                preamble + script,
            ],
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(5, int(timeout)),
            creationflags=CREATE_NO_WINDOW,
            env=env,
        )
    except FileNotFoundError:
        return False, "", "找不到 powershell.exe。"
    except subprocess.TimeoutExpired:
        return False, "", "PowerShell 命令超时。"
    except OSError as exc:
        return False, "", f"无法启动 PowerShell：{exc}"
    stdout = (completed.stdout or "").strip().lstrip("\ufeff")
    stderr = (completed.stderr or "").strip()
    if completed.returncode != 0:
        return False, stdout, stderr or f"PowerShell 退出码 {completed.returncode}"
    return True, stdout, stderr


# ---------------------------------------------------------------------------
# Commit memory / disk / recycle bin / DNS
# ---------------------------------------------------------------------------
def get_commit_memory() -> CommitMemory | None:
    """Return Windows commit charge (physical + page file) via psapi."""

    if not IS_WINDOWS:
        return None
    try:
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        info = _PERFORMANCE_INFORMATION()
        info.cb = ctypes.sizeof(_PERFORMANCE_INFORMATION)
        psapi.GetPerformanceInfo.argtypes = [
            ctypes.POINTER(_PERFORMANCE_INFORMATION),
            wintypes.DWORD,
        ]
        psapi.GetPerformanceInfo.restype = wintypes.BOOL
        if not psapi.GetPerformanceInfo(ctypes.byref(info), info.cb):
            return None
        if info.PageSize <= 0 or info.CommitLimit <= 0:
            return None
        total = int(info.CommitTotal * info.PageSize)
        limit = int(info.CommitLimit * info.PageSize)
        peak = int(info.CommitPeak * info.PageSize)
        return CommitMemory(
            total=total,
            limit=limit,
            peak=peak,
            percent=min(100.0, total * 100.0 / limit) if limit else 0.0,
        )
    except Exception:
        return None


def get_recycle_bin_info() -> tuple[int, int] | None:
    """Return ``(bytes, item_count)`` for the current user's recycle bins."""

    if not IS_WINDOWS:
        return None
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        info = _SHQUERYRBINFO()
        info.cbSize = ctypes.sizeof(_SHQUERYRBINFO)
        shell32.SHQueryRecycleBinW.argtypes = [
            wintypes.LPCWSTR,
            ctypes.POINTER(_SHQUERYRBINFO),
        ]
        shell32.SHQueryRecycleBinW.restype = ctypes.c_long
        result = shell32.SHQueryRecycleBinW(None, ctypes.byref(info))
        if result != 0:
            return None
        return int(info.i64Size), int(info.i64NumItems)
    except Exception:
        return None


def empty_recycle_bin() -> tuple[bool, str]:
    if not IS_WINDOWS:
        return False, "仅支持 Windows。"
    ok, out, err = run_powershell(
        "Clear-RecycleBin -Force -ErrorAction Stop; 'OK'",
        timeout=90,
    )
    if ok:
        return True, "回收站已清空。此操作不可恢复。"
    return False, (err or out or "清空回收站失败。")


def flush_dns() -> tuple[bool, str]:
    if not IS_WINDOWS:
        return False, "仅支持 Windows。"
    try:
        completed = subprocess.run(
            ["ipconfig", "/flushdns"],
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"刷新 DNS 缓存失败：{exc}"
    output = ((completed.stdout or "") + "\n" + (completed.stderr or "")).strip()
    if completed.returncode == 0:
        return True, output or "DNS 缓存已刷新。"
    return False, output or f"ipconfig 退出码 {completed.returncode}"


def create_restore_point(description: str = "WinPulse cleanup") -> tuple[bool, str]:
    if not IS_WINDOWS:
        return False, "仅支持 Windows。"
    if not is_admin():
        return False, "创建系统还原点需要管理员权限。"
    ok, out, err = run_powershell(
        (
            "$ErrorActionPreference='Stop'; "
            "Checkpoint-Computer -Description $env:WINPULSE_RP_DESC "
            "-RestorePointType 'MODIFY_SETTINGS'; 'OK'"
        ),
        env_extra={"WINPULSE_RP_DESC": description[:200]},
        timeout=300,
    )
    if ok:
        return True, "已创建系统还原点。"
    return False, (err or out or "创建系统还原点失败（系统保护可能未启用）。")


# ---------------------------------------------------------------------------
# Scheduled tasks (logon triggers)
# ---------------------------------------------------------------------------
_ALL_TASKS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$items = @(
    Get-ScheduledTask | ForEach-Object {
        $task = $_
        try {
            $triggerTypes = @()
            foreach ($trigger in @($task.Triggers)) {
                $className = [string]$trigger.CimClass.CimClassName
                if ($className -eq 'MSFT_TaskLogonTrigger') {
                    $triggerTypes += 'logon'
                } elseif ($className -eq 'MSFT_TaskBootTrigger') {
                    $triggerTypes += 'boot'
                } elseif ($className -eq 'MSFT_TaskIdleTrigger') {
                    $triggerTypes += 'idle'
                }
            }
            if ($triggerTypes.Count -gt 0) {
                $action = @($task.Actions) | Select-Object -First 1
                $exec = ''
                $arguments = ''
                if ($action) {
                    $exec = [string]$action.Execute
                    $arguments = [string]$action.Arguments
                }
                $user = ''
                if ($task.Principal) {
                    $user = [string]$task.Principal.UserId
                }
                $lastRun = ''
                $lastResult = $null
                try {
                    $info = Get-ScheduledTaskInfo -TaskPath $task.TaskPath `
                        -TaskName $task.TaskName -ErrorAction Stop
                    if ($info.LastRunTime) {
                        $lastRun = $info.LastRunTime.ToString('o')
                    }
                    if ($null -ne $info.LastTaskResult) {
                        $lastResult = [int64]$info.LastTaskResult
                    }
                } catch {
                }
                [pscustomobject]@{
                    task_path = [string]$task.TaskPath
                    task_name = [string]$task.TaskName
                    state = [string]$task.State
                    author = [string]$task.Author
                    execute = $exec
                    arguments = $arguments
                    user_id = $user
                    trigger_types = @($triggerTypes)
                    last_run_time = $lastRun
                    last_task_result = $lastResult
                }
            }
        } catch {
            # One malformed task must not hide every other task.
        }
    }
)
if ($items.Count -eq 0) {
    Write-Output '[]'
} else {
    ConvertTo-Json -InputObject $items -Depth 6 -Compress
}
"""


def query_scheduled_tasks_all() -> tuple[list[dict[str, Any]], str | None]:
    """Read logon/boot/idle tasks with last-run metadata in one PowerShell call.

    This is shared by the existing startup manager (which filters ``logon``) and
    the read-only scheduled-task view.  Keeping one structured query avoids
    duplicating localized ``schtasks`` parsing.
    """

    ok, stdout, stderr = run_powershell(_ALL_TASKS_SCRIPT, timeout=90)
    if not ok:
        return [], stderr or "无法读取计划任务。"
    if not stdout:
        return [], None
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        return [], f"计划任务输出无法解析：{exc}"
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return [], "计划任务输出格式异常。"
    normalized: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        triggers = item.get("trigger_types")
        if isinstance(triggers, str):
            triggers = [triggers]
        elif not isinstance(triggers, list):
            triggers = []
        item["trigger_types"] = [str(value) for value in triggers]
        normalized.append(item)
    return normalized, None


def query_scheduled_logon_tasks() -> tuple[list[dict[str, Any]], str | None]:
    tasks, error = query_scheduled_tasks_all()
    if error:
        return [], error
    return [
        task for task in tasks if "logon" in task.get("trigger_types", [])
    ], None


def get_scheduled_task_enabled(
    task_path: str,
    task_name: str,
) -> tuple[bool | None, str]:
    """Read a task's enabled state without localised text parsing."""

    if not IS_WINDOWS:
        return None, "仅支持 Windows。"
    script = r"""
$ErrorActionPreference = 'Stop'
$task = Get-ScheduledTask -TaskPath $env:WINPULSE_TASK_PATH `
    -TaskName $env:WINPULSE_TASK_NAME -ErrorAction Stop
if ($task.State -eq 'Disabled') { '0' } else { '1' }
"""
    ok, out, err = run_powershell(
        script,
        env_extra={
            "WINPULSE_TASK_PATH": task_path,
            "WINPULSE_TASK_NAME": task_name,
        },
        timeout=30,
    )
    if not ok:
        return None, (err or out or "无法读取计划任务状态。")
    return out.strip() == "1", ""


def set_scheduled_task_enabled(
    task_path: str,
    task_name: str,
    enabled: bool,
) -> tuple[bool, str]:
    if not IS_WINDOWS:
        return False, "仅支持 Windows。"
    script = r"""
$ErrorActionPreference = 'Stop'
$path = $env:WINPULSE_TASK_PATH
$name = $env:WINPULSE_TASK_NAME
if ($env:WINPULSE_TASK_ENABLE -eq '1') {
    Enable-ScheduledTask -TaskPath $path -TaskName $name -ErrorAction Stop | Out-Null
    'enabled'
} else {
    Disable-ScheduledTask -TaskPath $path -TaskName $name -ErrorAction Stop | Out-Null
    'disabled'
}
"""
    ok, out, err = run_powershell(
        script,
        env_extra={
            "WINPULSE_TASK_PATH": task_path,
            "WINPULSE_TASK_NAME": task_name,
            "WINPULSE_TASK_ENABLE": "1" if enabled else "0",
        },
        timeout=45,
    )
    if ok:
        return True, "计划任务已启用。" if enabled else "计划任务已禁用。"
    return False, (err or out or "修改计划任务失败。")


# ---------------------------------------------------------------------------
# Shortcut / version information
# ---------------------------------------------------------------------------
def resolve_shortcut_target(path: str) -> str | None:
    if not IS_WINDOWS or not path:
        return None
    ok, out, _err = run_powershell(
        (
            "$w = New-Object -ComObject WScript.Shell; "
            "$s = $w.CreateShortcut($env:WINPULSE_LNK); "
            "if ($s.TargetPath) { $s.TargetPath }"
        ),
        env_extra={"WINPULSE_LNK": path},
        timeout=10,
    )
    if ok and out:
        return out.splitlines()[0].strip()
    return None


def get_file_company_name(path: str) -> str | None:
    if not IS_WINDOWS or not path:
        return None
    full_path = os.path.expandvars(path).strip().strip('"')
    if not os.path.isfile(full_path):
        return None
    try:
        version = ctypes.WinDLL("version", use_last_error=True)
        version.GetFileVersionInfoSizeW.argtypes = [
            wintypes.LPCWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        ignored = wintypes.DWORD()
        size = version.GetFileVersionInfoSizeW(full_path, ctypes.byref(ignored))
        if not size:
            return None
        buffer = ctypes.create_string_buffer(int(size))
        version.GetFileVersionInfoW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
        ]
        version.GetFileVersionInfoW.restype = wintypes.BOOL
        if not version.GetFileVersionInfoW(full_path, 0, size, buffer):
            return None

        value_ptr = ctypes.c_void_p()
        value_len = wintypes.UINT()
        version.VerQueryValueW.argtypes = [
            wintypes.LPCVOID,
            wintypes.LPCWSTR,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(wintypes.UINT),
        ]
        version.VerQueryValueW.restype = wintypes.BOOL

        translations: list[tuple[int, int]] = []
        if version.VerQueryValueW(
            ctypes.cast(buffer, ctypes.c_void_p),
            "\\VarFileInfo\\Translation",
            ctypes.byref(value_ptr),
            ctypes.byref(value_len),
        ) and value_len.value >= 4:
            count = value_len.value // 4
            lang_ptr = ctypes.cast(value_ptr, ctypes.POINTER(wintypes.WORD))
            for index in range(count):
                lang = int(lang_ptr[index * 2])
                codepage = int(lang_ptr[index * 2 + 1])
                translations.append((lang, codepage))
        if not translations:
            translations = [(0x0409, 0x04B0), (0x0409, 0x04E4), (0x0000, 0x04B0)]

        for lang, codepage in translations:
            sub_block = f"\\StringFileInfo\\{lang:04x}{codepage:04x}\\CompanyName"
            if version.VerQueryValueW(
                ctypes.cast(buffer, ctypes.c_void_p),
                sub_block,
                ctypes.byref(value_ptr),
                ctypes.byref(value_len),
            ) and value_ptr.value:
                text = ctypes.wstring_at(value_ptr.value, value_len.value)
                text = text.strip("\x00").strip()
                if text:
                    return text
    except Exception:
        return None
    return None


def is_system_path(path: str | os.PathLike[str] | None) -> bool:
    if not path or not IS_WINDOWS:
        return False
    try:
        expanded = os.path.expandvars(os.fspath(path))
        normalized = os.path.normcase(os.path.abspath(expanded))
    except (OSError, ValueError):
        return False
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    roots = [
        os.path.join(system_root, "System32"),
        os.path.join(system_root, "SysWOW64"),
    ]
    for root in roots:
        root = os.path.normcase(os.path.abspath(root)).rstrip("\\") + "\\"
        if normalized.startswith(root):
            return True
    return False


def is_system_process(process: psutil.Process) -> bool:
    try:
        if int(process.pid) <= 4:
            return True
    except Exception:
        return True
    try:
        exe = process.exe()
        if exe and is_system_path(exe):
            return True
    except (psutil.Error, OSError):
        pass
    try:
        username = (process.username() or "").upper()
        if username in _SYSTEM_USERNAMES or username.endswith("\\SYSTEM"):
            return True
    except (psutil.Error, OSError):
        pass
    return False


# ---------------------------------------------------------------------------
# Working set trimming / priority
# ---------------------------------------------------------------------------
def trim_process_working_set(pid: int) -> tuple[bool, str]:
    """Ask Windows to trim one process' working set.

    ``EmptyWorkingSet`` is documented and reversible by normal paging.  The
    fallback ``SetProcessWorkingSetSize(-1, -1)`` performs the same request on
    older systems.  This does *not* clear the system standby list.
    """

    if not IS_WINDOWS:
        return False, "仅支持 Windows。"
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
    psapi.EmptyWorkingSet.restype = wintypes.BOOL
    kernel32.SetProcessWorkingSetSize.argtypes = [
        wintypes.HANDLE,
        ctypes.c_size_t,
        ctypes.c_size_t,
    ]
    kernel32.SetProcessWorkingSetSize.restype = wintypes.BOOL

    handle = kernel32.OpenProcess(
        PROCESS_SET_QUOTA | PROCESS_QUERY_INFORMATION,
        False,
        int(pid),
    )
    if not handle:
        handle = kernel32.OpenProcess(
            PROCESS_SET_QUOTA | PROCESS_QUERY_LIMITED_INFORMATION,
            False,
            int(pid),
        )
    if not handle:
        error = ctypes.get_last_error()
        return False, f"无法打开进程（Win32 错误 {error}），可能需要管理员权限或进程已退出。"
    try:
        if psapi.EmptyWorkingSet(handle):
            return True, "已请求压缩工作集。"
        if kernel32.SetProcessWorkingSetSize(handle, ctypes.c_size_t(-1), ctypes.c_size_t(-1)):
            return True, "已通过 SetProcessWorkingSetSize 请求压缩工作集。"
        error = ctypes.get_last_error()
        return False, f"压缩工作集失败（Win32 错误 {error}）。"
    finally:
        kernel32.CloseHandle(handle)


def lower_process_priority(pid: int) -> tuple[bool, str, int | None]:
    try:
        process = psutil.Process(int(pid))
        old_nice = int(process.nice())
        target = int(getattr(psutil, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000))
        if old_nice == target:
            return True, "进程已经是“低于正常”优先级。", old_nice
        process.nice(target)
        return True, "进程优先级已降为“低于正常”。", old_nice
    except psutil.NoSuchProcess:
        return False, "进程已退出。", None
    except psutil.AccessDenied:
        return False, "没有权限修改该进程的优先级。", None
    except (psutil.Error, OSError, ValueError) as exc:
        return False, f"修改优先级失败：{exc}", None


def restore_process_priority(pid: int, old_nice: int) -> tuple[bool, str]:
    try:
        process = psutil.Process(int(pid))
        process.nice(int(old_nice))
        return True, "进程优先级已恢复。"
    except psutil.NoSuchProcess:
        return False, "原进程已退出，无法恢复优先级。"
    except psutil.AccessDenied:
        return False, "没有权限恢复该进程的优先级。"
    except (psutil.Error, OSError, ValueError) as exc:
        return False, f"恢复优先级失败：{exc}"
