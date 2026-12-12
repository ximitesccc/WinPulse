from __future__ import annotations

import queue
import unittest

from winpulse.models import ProcessInfo
from winpulse.monitor import MonitorService, ProcessCpuTracker


class _Memory:
    percent = 40.0
    used = 4 * 1024**3
    total = 16 * 1024**3


class _DiskUsage:
    total = 1000
    used = 400
    free = 600
    percent = 40.0


class _Partition:
    device = "C:\\"
    mountpoint = "C:\\"
    fstype = "NTFS"
    opts = "rw,fixed"


class _Counters:
    read_bytes = 1000
    write_bytes = 2000


class _MemoryInfo:
    rss = 200 * 1024**2


class _FakeProcess:
    pid = 4242

    def create_time(self) -> float:
        return 100.0

    def cpu_percent(self, interval=None) -> float:
        return 50.0

    def memory_info(self) -> _MemoryInfo:
        return _MemoryInfo()

    def memory_percent(self) -> float:
        return 5.0

    def name(self) -> str:
        return "demo.exe"

    def status(self) -> str:
        raise AssertionError("Process.status() is expensive on Windows and must not be sampled")

    def exe(self) -> str:
        return r"C:\Apps\demo.exe"

    def username(self) -> str:
        return "DOMAIN\\user"


class FakePsutil:
    def cpu_count(self, logical: bool = True) -> int:
        return 4

    def cpu_percent(self, interval=None, percpu: bool = False):
        return [10.0, 20.0, 30.0, 40.0] if percpu else 25.0

    def virtual_memory(self) -> _Memory:
        return _Memory()

    def pids(self) -> list[int]:
        return [4242]

    def Process(self, pid: int) -> _FakeProcess:
        return _FakeProcess()

    def disk_io_counters(self) -> _Counters:
        return _Counters()

    def disk_partitions(self, all: bool = False) -> list[_Partition]:
        return [_Partition()]

    def disk_usage(self, mountpoint: str) -> _DiskUsage:
        return _DiskUsage()


class MonitorTests(unittest.TestCase):
    def test_collect_once_normalises_process_cpu(self) -> None:
        monitor = MonitorService(psutil_module=FakePsutil())
        snapshot = monitor.collect_once()
        self.assertEqual(snapshot.cpu_percent, 25.0)
        self.assertEqual(snapshot.per_cpu, [10.0, 20.0, 30.0, 40.0])
        self.assertEqual(len(snapshot.processes), 1)
        self.assertAlmostEqual(snapshot.processes[0].cpu_percent, 12.5)
        self.assertEqual(snapshot.processes[0].name, "demo.exe")
        self.assertFalse(snapshot.processes[0].is_system)
        self.assertEqual(len(snapshot.disks), 1)
        self.assertEqual(snapshot.disks[0].free, 600)

    def test_thread_stops_cleanly(self) -> None:
        monitor = MonitorService(
            cpu_interval=0.5,
            process_interval=1.0,
            disk_interval=2.0,
            psutil_module=FakePsutil(),
        )
        monitor.start()
        try:
            snapshot = monitor.queue.get(timeout=3.0)
            self.assertGreater(snapshot.timestamp, 0)
        except queue.Empty:
            self.fail("monitor did not produce a snapshot")
        finally:
            stopped = monitor.stop(timeout=3.0)
        self.assertTrue(stopped)
        self.assertFalse(monitor.is_running)

    def test_process_cpu_tracker_requires_consecutive_samples(self) -> None:
        tracker = ProcessCpuTracker(threshold_percent=15, min_samples=3)
        process = ProcessInfo(
            pid=10,
            name="hot.exe",
            cpu_percent=30,
            memory_percent=1,
            rss=1,
            exe="C:\\Apps\\hot.exe",
            username="user",
            is_system=False,
            status="running",
            create_time=1.0,
        )
        self.assertEqual(tracker.observe([process], 0.0), frozenset())
        self.assertEqual(tracker.observe([process], 2.0), frozenset())
        self.assertEqual(tracker.observe([process], 4.0), frozenset({10}))
        self.assertEqual(tracker.observe([process], 6.0), frozenset({10}))
        process.cpu_percent = 1
        self.assertEqual(tracker.observe([process], 8.0), frozenset())
        self.assertEqual(tracker.observe([process], 10.0), frozenset())


if __name__ == "__main__":
    unittest.main()
