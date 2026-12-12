"""One-shot read-only process disk I/O attribution."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import psutil


@dataclass(slots=True)
class ProcessIOItem:
    pid: int
    name: str
    read_bytes: int
    write_bytes: int
    read_rate: float | None = None
    write_rate: float | None = None


@dataclass(slots=True)
class ProcessIOSample:
    items: list[ProcessIOItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    sampled_at: float = field(default_factory=time.time)


class ProcessIOMonitor:
    """Manual sampling only; avoids a per-process call every two seconds."""

    def __init__(self) -> None:
        self._previous: dict[int, tuple[int, int, float]] = {}

    def sample(self) -> ProcessIOSample:
        now = time.monotonic()
        items: list[ProcessIOItem] = []
        for process in psutil.process_iter(["pid", "name"]):
            try:
                counters = process.io_counters()
                read = int(counters.read_bytes)
                write = int(counters.write_bytes)
            except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                continue
            pid = int(process.info.get("pid") or 0)
            previous = self._previous.get(pid)
            read_rate = write_rate = None
            if previous is not None:
                elapsed = max(0.001, now - previous[2])
                read_rate = max(0.0, read - previous[0]) / elapsed
                write_rate = max(0.0, write - previous[1]) / elapsed
            self._previous[pid] = (read, write, now)
            if read == 0 and write == 0:
                continue
            items.append(
                ProcessIOItem(
                    pid=pid,
                    name=str(process.info.get("name") or f"PID {pid}"),
                    read_bytes=read,
                    write_bytes=write,
                    read_rate=read_rate,
                    write_rate=write_rate,
                )
            )
        items.sort(key=lambda item: (item.read_bytes + item.write_bytes), reverse=True)
        sample = ProcessIOSample(items=items)
        if not items:
            sample.warnings.append("没有读取到进程 I/O 计数器。")
        return sample


__all__ = ["ProcessIOItem", "ProcessIOSample", "ProcessIOMonitor"]
