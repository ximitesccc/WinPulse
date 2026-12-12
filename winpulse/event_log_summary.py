"""Read-only crash-related System event summary.

The module reads event metadata only.  It never opens MEMORY.DMP/minidumps and
never claims to identify a driver or root cause.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .windows_ops import run_powershell

CRASH_EVENT_IDS = (41, 1001, 6008, 1074)
CRASH_HEALTH_IDS = (41, 1001, 6008)
DEFAULT_DAYS = 30
_DUMP_PATH_RE = re.compile(r"(?:[A-Za-z]:\\|%SystemRoot%\\)[^\r\n\"'<>|]+?\.dmp", re.I)


@dataclass(slots=True)
class CrashEvent:
    timestamp: float
    time_text: str
    event_id: int
    source: str
    level: str
    message: str
    bugcheck_code: int | None
    dump_path: str | None
    inferred: str


@dataclass(slots=True)
class EventLogScan:
    items: list[CrashEvent] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    days: int = DEFAULT_DAYS
    scanned_at: float = field(default_factory=time.time)

    @property
    def available(self) -> bool:
        return not self.warnings

    def crash_count(self, days: int = 7) -> int:
        cutoff = time.time() - max(1, int(days)) * 86400
        return sum(
            1
            for item in self.items
            if item.event_id in CRASH_HEALTH_IDS and item.timestamp >= cutoff
        )


_EVENT_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$days = [int]$env:WINPULSE_EVENT_DAYS
$since = (Get-Date).AddDays(-$days)
try {
    $events = @(Get-WinEvent -FilterHashtable @{
        LogName = 'System'
        Id = 41, 1001, 6008, 1074
        StartTime = $since
    } -ErrorAction Stop)
} catch {
    if ($_.FullyQualifiedErrorId -match 'NoMatchingEventsFound') {
        Write-Output '[]'
        exit 0
    }
    Write-Error $_.Exception.Message
    exit 1
}
$items = @(
    foreach ($event in $events) {
        $bugcheck = $null
        try {
            [xml]$xml = $event.ToXml()
            $node = @($xml.Event.EventData.Data) |
                Where-Object { $_.Name -eq 'BugcheckCode' } |
                Select-Object -First 1
            if ($node) {
                $bugcheck = [string]$node.'#text'
            }
        } catch {
        }
        $timeText = ''
        if ($event.TimeCreated) {
            $timeText = $event.TimeCreated.ToString('o')
        }
        [pscustomobject]@{
            time_created = $timeText
            event_id = [int]$event.Id
            source = [string]$event.ProviderName
            level = [string]$event.LevelDisplayName
            message = [string]$event.Message
            bugcheck_code = $bugcheck
        }
    }
)
if ($items.Count -eq 0) {
    Write-Output '[]'
} else {
    ConvertTo-Json -InputObject $items -Depth 5 -Compress
}
"""


def _parse_timestamp(value: Any) -> tuple[float, str]:
    text = str(value or "").strip()
    if not text:
        return 0.0, "未知时间"
    try:
        parsed = datetime.fromisoformat(text)
        timestamp = parsed.timestamp()
        return timestamp, parsed.strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OverflowError):
        return 0.0, text


def _parse_bugcheck(value: Any) -> int | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        number = int(raw, 0)
    except ValueError:
        try:
            number = int(float(raw))
        except ValueError:
            return None
    return number if number >= 0 else None


def _extract_dump_path(message: str) -> str | None:
    match = _DUMP_PATH_RE.search(message or "")
    return match.group(0).rstrip(".,;") if match else None


def infer_event_type(
    event_id: int,
    bugcheck_code: int | None,
    message: str,
) -> str:
    if event_id == 41:
        if bugcheck_code:
            return f"内核崩溃（Bugcheck 0x{bugcheck_code:X}）"
        return "非正常关机/死机（无蓝屏代码，可能为断电或硬死机）"
    if event_id == 1001:
        dump = _extract_dump_path(message)
        if dump:
            return f"系统记录了 BugCheck 信息，可查看 dump 路径：{dump}"
        return "系统记录了 BugCheck 信息，可查看 dump 路径"
    if event_id == 6008:
        return "上次关机是意外的"
    if event_id == 1074:
        return "用户或程序发起的正常关机/重启"
    return "其他事件"


class EventLogScanner:
    def __init__(self, days: int = DEFAULT_DAYS) -> None:
        self.days = max(1, min(365, int(days)))

    def scan(self, days: int | None = None) -> EventLogScan:
        requested_days = max(1, min(365, int(days or self.days)))
        result = EventLogScan(days=requested_days)
        ok, stdout, stderr = run_powershell(
            _EVENT_SCRIPT,
            env_extra={"WINPULSE_EVENT_DAYS": str(requested_days)},
            timeout=60,
        )
        if not ok:
            result.warnings.append(stderr or "无法读取 System 事件日志。")
            return result
        if not stdout:
            result.warnings.append("事件日志返回为空。")
            return result
        try:
            data = json.loads(stdout)
        except (TypeError, ValueError) as exc:
            result.warnings.append(f"事件日志输出无法解析：{exc}")
            return result
        if isinstance(data, dict):
            data = [data]
        if not isinstance(data, list):
            result.warnings.append("事件日志输出格式异常。")
            return result
        for raw in data:
            if not isinstance(raw, dict):
                continue
            try:
                event_id = int(raw.get("event_id"))
            except (TypeError, ValueError):
                continue
            if event_id not in CRASH_EVENT_IDS:
                continue
            message = str(raw.get("message") or "")
            message_summary = re.sub(r"\s+", " ", message).strip()[:800]
            timestamp, time_text = _parse_timestamp(raw.get("time_created"))
            bugcheck = _parse_bugcheck(raw.get("bugcheck_code"))
            result.items.append(
                CrashEvent(
                    timestamp=timestamp,
                    time_text=time_text,
                    event_id=event_id,
                    source=str(raw.get("source") or "未知来源"),
                    level=str(raw.get("level") or "未知"),
                    message=message_summary,
                    bugcheck_code=bugcheck,
                    dump_path=_extract_dump_path(message),
                    inferred=infer_event_type(event_id, bugcheck, message),
                )
            )
        result.items.sort(key=lambda item: item.timestamp, reverse=True)
        return result


__all__ = [
    "CRASH_EVENT_IDS",
    "CRASH_HEALTH_IDS",
    "CrashEvent",
    "DEFAULT_DAYS",
    "EventLogScan",
    "EventLogScanner",
    "infer_event_type",
]
