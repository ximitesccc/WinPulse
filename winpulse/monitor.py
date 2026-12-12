"""Layered metric collection with no GUI dependency.

The collector runs in one background thread and pushes immutable snapshots into
a bounded queue.  The GUI drains that queue with ``after``; it never calls
psutil on the Tk thread.  Intervals follow the brief:

* CPU and memory: 1 s
* process table: 2 s
* disk I/O and free space: 5 s
"""

from __future__ import annotations

import queue
import threading
import time
from typing import Any

import psutil

from .models import DiskInfo, MetricSnapshot, ProcessInfo
from .windows_ops import get_commit_memory, is_system_path

_SYSTEM_USERNAMES = {
    "NT AUTHORITY\\SYSTEM",
    "NT AUTHORITY\\LOCAL SERVICE",
    "NT AUTHORITY\\NETWORK SERVICE",
    "NT SERVICE\\TRUSTEDINSTALLER",
}


class MonitorService:
    """Continuously sample Windows metrics on a daemon thread."""

    def __init__(
        self,
        *,
        cpu_interval: float = 1.0,
        process_interval: float = 2.0,
        disk_interval: float = 5.0,
        queue_size: int = 8,
        psutil_module: Any = psutil,
    ) -> None:
        self.cpu_interval = max(0.5, float(cpu_interval))
        self.process_interval = max(1.0, float(process_interval))
        self.disk_interval = max(2.0, float(disk_interval))
        self.queue: queue.Queue[MetricSnapshot] = queue.Queue(maxsize=max(2, queue_size))
        self._psutil = psutil_module
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._logical_cores = max(1, int(self._safe_cpu_count()))
        self._cpu_percent = 0.0
        self._per_cpu: list[float] = []
        self._memory = None
        self._commit = None
        self._disk_read_bps = 0.0
        self._disk_write_bps = 0.0
        self._disks: list[DiskInfo] = []
        self._processes: list[ProcessInfo] = []
        self._process_updated_at = 0.0
        self._disk_updated_at = 0.0
        self._last_disk_counters = None
        self._last_disk_time: float | None = None
        self._proc_cache: dict[int, tuple[float, Any]] = {}
        self._proc_meta: dict[int, tuple[float, str, str, bool]] = {}
        self._last_errors: list[str] = []

    # ------------------------------------------------------------------ life
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        # Prime psutil's CPU counters so the first real sample is not all zero.
        try:
            self._psutil.cpu_percent(interval=None, percpu=True)
        except Exception:
            pass
        self._thread = threading.Thread(
            target=self._run,
            name="WinPulse-Monitor",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> bool:
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout)
            return not thread.is_alive()
        return True

    @property
    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    # --------------------------------------------------------------- collect
    def collect_once(self) -> MetricSnapshot:
        """Synchronous sample used by tests and by the first UI paint."""

        self._collect_cpu_memory()
        self._collect_processes()
        self._collect_disk()
        return self._build_snapshot()

    def _run(self) -> None:
        next_cpu = 0.0
        next_process = 0.0
        next_disk = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            changed = False
            if now >= next_cpu:
                try:
                    self._collect_cpu_memory()
                except Exception as exc:
                    self._last_errors = [f"CPU/内存采集失败：{exc}"]
                next_cpu = now + self.cpu_interval
                changed = True
            if now >= next_process:
                try:
                    self._collect_processes()
                except Exception as exc:
                    self._last_errors.append(f"进程采集失败：{exc}")
                next_process = now + self.process_interval
                changed = True
            if now >= next_disk:
                try:
                    self._collect_disk()
                except Exception as exc:
                    self._last_errors.append(f"磁盘采集失败：{exc}")
                next_disk = now + self.disk_interval
                changed = True
            if changed:
                self._emit(self._build_snapshot())
            self._stop.wait(0.05)

    def _safe_cpu_count(self) -> int:
        try:
            return int(self._psutil.cpu_count(logical=True) or 1)
        except Exception:
            return 1

    def _collect_cpu_memory(self) -> None:
        per_cpu_raw = self._psutil.cpu_percent(interval=None, percpu=True) or []
        # Derive the total from the same per-core sample.  Calling
        # cpu_percent() a second time would start a new, near-zero interval and
        # could make the total disagree with the bars.
        total = (
            sum(float(value) for value in per_cpu_raw) / len(per_cpu_raw)
            if per_cpu_raw
            else 0.0
        )
        self._cpu_percent = min(100.0, max(0.0, total))
        self._per_cpu = [min(100.0, max(0.0, float(value))) for value in per_cpu_raw]
        self._memory = self._psutil.virtual_memory()
        self._commit = get_commit_memory()
        self._last_errors = []

    def _collect_processes(self) -> None:
        now = time.monotonic()
        try:
            pids = list(self._psutil.pids())
        except Exception:
            pids = []
        processes: list[ProcessInfo] = []
        live_pids: set[int] = set()
        failures = 0
        for pid in pids:
            if pid in (0,):
                continue
            live_pids.add(pid)
            try:
                proc = self._proc_for_pid(pid)
                if proc is None:
                    continue
                cpu_raw = float(proc.cpu_percent(interval=None))
                memory_info = proc.memory_info()
                memory_percent = float(proc.memory_percent())
                name = str(proc.name() or f"PID {pid}")
                # Do not call Process.status(): on Windows it additionally
                # probes suspend state for every process, which costs >1s for
                # a few hundred processes and is not displayed by the UI.
                status = ""
                create_time = float(proc.create_time())
                meta = self._proc_meta.get(pid)
                if meta is None or meta[0] != create_time:
                    exe = self._safe_text(proc.exe)
                    username = self._safe_text(proc.username)
                    system = (
                        pid <= 4
                        or is_system_path(exe)
                        or username.upper() in _SYSTEM_USERNAMES
                        or username.upper().endswith("\\SYSTEM")
                    )
                    meta = (create_time, exe, username, system)
                    self._proc_meta[pid] = meta
                _, exe, username, system = meta
                cpu_percent = min(100.0, max(0.0, cpu_raw / self._logical_cores))
                processes.append(
                    ProcessInfo(
                        pid=int(pid),
                        name=name,
                        cpu_percent=cpu_percent,
                        memory_percent=min(100.0, max(0.0, memory_percent)),
                        rss=int(memory_info.rss),
                        exe=exe,
                        username=username,
                        is_system=bool(system),
                        status=status,
                        create_time=create_time,
                    )
                )
            except Exception:
                failures += 1
                continue
        for pid in list(self._proc_cache):
            if pid not in live_pids:
                self._proc_cache.pop(pid, None)
                self._proc_meta.pop(pid, None)
        self._processes = processes
        self._process_updated_at = now
        if failures:
            self._last_errors.append(f"有 {failures} 个进程无法读取详细信息。")

    def _proc_for_pid(self, pid: int) -> Any | None:
        cached = self._proc_cache.get(pid)
        if cached is not None:
            try:
                create_time = float(cached[1].create_time())
                if create_time == cached[0]:
                    return cached[1]
            except Exception:
                pass
            self._proc_cache.pop(pid, None)
            self._proc_meta.pop(pid, None)
        try:
            proc = self._psutil.Process(pid)
            create_time = float(proc.create_time())
        except Exception:
            return None
        self._proc_cache[pid] = (create_time, proc)
        return proc

    def _collect_disk(self) -> None:
        now = time.monotonic()
        try:
            counters = self._psutil.disk_io_counters()
        except Exception:
            counters = None
        if counters is not None:
            if self._last_disk_counters is not None and self._last_disk_time is not None:
                elapsed = max(0.001, now - self._last_disk_time)
                read_delta = max(0, int(counters.read_bytes) - int(self._last_disk_counters.read_bytes))
                write_delta = max(
                    0, int(counters.write_bytes) - int(self._last_disk_counters.write_bytes)
                )
                self._disk_read_bps = read_delta / elapsed
                self._disk_write_bps = write_delta / elapsed
            self._last_disk_counters = counters
            self._last_disk_time = now
        disks: list[DiskInfo] = []
        try:
            partitions = self._psutil.disk_partitions(all=False)
        except Exception:
            partitions = []
        for part in partitions:
            if "cdrom" in (part.opts or "") or not part.fstype:
                continue
            try:
                usage = self._psutil.disk_usage(part.mountpoint)
            except Exception:
                continue
            disks.append(
                DiskInfo(
                    device=part.device,
                    mountpoint=part.mountpoint,
                    fstype=part.fstype,
                    total=int(usage.total),
                    used=int(usage.used),
                    free=int(usage.free),
                    percent=float(usage.percent),
                )
            )
        self._disks = disks
        self._disk_updated_at = now

    def _build_snapshot(self) -> MetricSnapshot:
        memory = self._memory or self._psutil.virtual_memory()
        commit = self._commit
        return MetricSnapshot(
            timestamp=time.time(),
            cpu_percent=self._cpu_percent,
            per_cpu=list(self._per_cpu),
            memory_percent=float(memory.percent),
            memory_used=int(memory.used),
            memory_total=int(memory.total),
            commit_percent=None if commit is None else float(commit.percent),
            commit_used=None if commit is None else int(commit.total),
            commit_limit=None if commit is None else int(commit.limit),
            disk_read_bps=float(self._disk_read_bps),
            disk_write_bps=float(self._disk_write_bps),
            disks=list(self._disks),
            processes=list(self._processes),
            process_updated_at=self._process_updated_at,
            disk_updated_at=self._disk_updated_at,
            errors=list(self._last_errors),
        )

    def _emit(self, snapshot: MetricSnapshot) -> None:
        try:
            self.queue.put_nowait(snapshot)
        except queue.Full:
            try:
                self.queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.queue.put_nowait(snapshot)
            except queue.Full:
                pass

    @staticmethod
    def _safe_text(getter: Any) -> str:
        try:
            value = getter()
            return str(value) if value else ""
        except Exception:
            return ""


class ProcessCpuTracker:
    """Tracks sustained process CPU use without touching the GUI.

    The process list is sampled every two seconds.  A process must exceed the
    threshold for ``min_samples`` consecutive samples before it is considered
    hot.  The table can still offer priority changes for any non-system process;
    this tracker only drives the warning marker.
    """

    def __init__(self, threshold_percent: float = 15.0, min_samples: int = 5) -> None:
        self.threshold_percent = max(1.0, float(threshold_percent))
        self.min_samples = max(2, int(min_samples))
        self._streaks: dict[tuple[int, float], int] = {}
        self._hot: frozenset[int] = frozenset()
        self._last_timestamp: float | None = None

    def observe(
        self,
        processes: list[ProcessInfo],
        process_updated_at: float,
    ) -> frozenset[int]:
        if self._last_timestamp is not None and process_updated_at == self._last_timestamp:
            return self._hot
        self._last_timestamp = process_updated_at
        seen: set[tuple[int, float]] = set()
        hot: set[int] = set()
        for process in processes:
            key = (process.pid, process.create_time)
            if process.is_system:
                self._streaks.pop(key, None)
                continue
            seen.add(key)
            if process.cpu_percent >= self.threshold_percent:
                count = self._streaks.get(key, 0) + 1
            else:
                count = 0
            self._streaks[key] = count
            if count >= self.min_samples:
                hot.add(process.pid)
        self._streaks = {
            key: value for key, value in self._streaks.items() if key in seen
        }
        self._hot = frozenset(hot)
        return self._hot

    def set_threshold(self, threshold_percent: float, min_samples: int | None = None) -> None:
        self.threshold_percent = max(1.0, float(threshold_percent))
        if min_samples is not None:
            self.min_samples = max(2, int(min_samples))
        self._streaks.clear()
        self._hot = frozenset()

    @property
    def hot_pids(self) -> frozenset[int]:
        return self._hot


__all__ = ["MonitorService", "ProcessCpuTracker"]
