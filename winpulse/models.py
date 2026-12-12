"""Small shared data objects used across collection, operations and GUI."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class DiskInfo:
    device: str
    mountpoint: str
    fstype: str
    total: int
    used: int
    free: int
    percent: float


@dataclass(slots=True)
class ProcessInfo:
    pid: int
    name: str
    cpu_percent: float  # normalised to all logical CPUs (Task Manager style)
    memory_percent: float
    rss: int
    exe: str
    username: str
    is_system: bool
    status: str
    create_time: float = 0.0


@dataclass(slots=True)
class MetricSnapshot:
    timestamp: float
    cpu_percent: float
    per_cpu: list[float]
    memory_percent: float
    memory_used: int
    memory_total: int
    commit_percent: float | None
    commit_used: int | None
    commit_limit: int | None
    disk_read_bps: float
    disk_write_bps: float
    disks: list[DiskInfo]
    processes: list[ProcessInfo]
    process_updated_at: float
    disk_updated_at: float
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class StartupItem:
    item_id: str
    name: str
    source: str
    command: str
    publisher: str
    enabled: bool
    protected: bool
    protection_reason: str
    recommended_disable: bool
    recommendation_reason: str
    can_toggle: bool
    requires_admin: bool
    kind: str
    target_path: str
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ActionResult:
    ok: bool
    message: str
    operation_id: int | None = None
    details: dict[str, Any] = field(default_factory=dict)
