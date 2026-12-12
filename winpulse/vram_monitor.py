"""GPU VRAM collection.

This module is deliberately independent of the GUI.  It tries NVML first and
ADLX second, and never raises probe failures into the monitor thread: an
unavailable sample is a normal state.

There is intentionally no VRAM-clearing API here.  Windows user-mode code
cannot safely force other processes to release VRAM; WDDM/VidMm handles
pressure-driven reclaim.  This module only reports usage.
"""

from __future__ import annotations

import atexit
import importlib
import queue
import threading
import time
from dataclasses import dataclass
from typing import Any

VRAM_UNAVAILABLE = "VRAM_UNAVAILABLE"
VRAM_OK = "OK"
CONFIDENCE_EXACT = "exact"
CONFIDENCE_ESTIMATED = "estimated"
CONFIDENCE_UNAVAILABLE = "unavailable"


@dataclass(slots=True)
class VRAMProcess:
    pid: int
    name: str = ""
    used_mb: float | None = None


@dataclass(slots=True)
class VRAMSample:
    timestamp: float
    vendor: str
    device_name: str
    dedicated_used_mb: float | None
    dedicated_total_mb: float | None
    shared_used_mb: float | None
    shared_total_mb: float | None
    source_confidence: str
    processes: tuple[VRAMProcess, ...] = ()
    process_usage_available: bool = False
    status: str = VRAM_OK
    error: str | None = None
    source: str = ""

    @property
    def available(self) -> bool:
        return (
            self.status != VRAM_UNAVAILABLE
            and self.source_confidence != CONFIDENCE_UNAVAILABLE
            and self.dedicated_used_mb is not None
        )

    @property
    def dedicated_percent(self) -> float | None:
        if (
            self.dedicated_used_mb is None
            or self.dedicated_total_mb is None
            or self.dedicated_total_mb <= 0
        ):
            return None
        return min(100.0, max(0.0, self.dedicated_used_mb * 100.0 / self.dedicated_total_mb))

    @property
    def shared_percent(self) -> float | None:
        if (
            self.shared_used_mb is None
            or self.shared_total_mb is None
            or self.shared_total_mb <= 0
        ):
            return None
        return min(100.0, max(0.0, self.shared_used_mb * 100.0 / self.shared_total_mb))

    def as_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "vendor": self.vendor,
            "device_name": self.device_name,
            "dedicated_used_mb": self.dedicated_used_mb,
            "dedicated_total_mb": self.dedicated_total_mb,
            "shared_used_mb": self.shared_used_mb,
            "shared_total_mb": self.shared_total_mb,
            "source_confidence": self.source_confidence,
            "processes": [
                {"pid": item.pid, "name": item.name, "used_mb": item.used_mb}
                for item in self.processes
            ],
            "process_usage_available": self.process_usage_available,
            "status": self.status,
            "error": self.error,
            "source": self.source,
        }

    @classmethod
    def unavailable(cls, error: str | None = None) -> "VRAMSample":
        return cls(
            timestamp=time.time(),
            vendor="UNKNOWN",
            device_name="",
            dedicated_used_mb=None,
            dedicated_total_mb=None,
            shared_used_mb=None,
            shared_total_mb=None,
            source_confidence=CONFIDENCE_UNAVAILABLE,
            status=VRAM_UNAVAILABLE,
            error=error,
        )


def _to_mb(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def _call(obj: Any, name: str, default: Any = None) -> Any:
    """Call an optional ADLX method defensively."""

    method = getattr(obj, name, None)
    if method is None:
        return default
    try:
        return method() if callable(method) else method
    except Exception:
        return default


class _NvidiaBackend:
    def __init__(self) -> None:
        self._nvml = importlib.import_module("pynvml")
        self._closed = False
        try:
            self._nvml.nvmlInit()
            self._handle = self._choose_handle()
            self._device_name = self._read_name(self._handle)
        except Exception:
            self.close()
            raise
        atexit.register(self.close)

    def _choose_handle(self) -> Any:
        count = int(self._nvml.nvmlDeviceGetCount())
        if count <= 0:
            raise RuntimeError("NVML 未报告任何 NVIDIA 设备")
        best_handle = None
        best_total = -1
        for index in range(count):
            handle = self._nvml.nvmlDeviceGetHandleByIndex(index)
            try:
                memory = self._nvml.nvmlDeviceGetMemoryInfo(handle)
                total = int(memory.total)
            except Exception:
                total = 0
            if total > best_total:
                best_total = total
                best_handle = handle
        if best_handle is None:
            raise RuntimeError("NVML 无法读取 NVIDIA 设备")
        return best_handle

    def _read_name(self, handle: Any) -> str:
        try:
            name = self._nvml.nvmlDeviceGetName(handle)
            if isinstance(name, bytes):
                name = name.decode("utf-8", errors="replace")
            return str(name)
        except Exception:
            return "NVIDIA GPU"

    def sample(self) -> VRAMSample:
        memory = self._nvml.nvmlDeviceGetMemoryInfo(self._handle)
        used_mb = _to_mb(int(memory.used) / 1024 / 1024)
        total_mb = _to_mb(int(memory.total) / 1024 / 1024)
        processes, process_available = self._read_processes(self._handle)
        return VRAMSample(
            timestamp=time.time(),
            vendor="NVIDIA",
            device_name=self._device_name,
            dedicated_used_mb=used_mb,
            dedicated_total_mb=total_mb,
            shared_used_mb=None,
            shared_total_mb=None,
            source_confidence=CONFIDENCE_EXACT,
            processes=processes,
            process_usage_available=process_available,
            status=VRAM_OK,
            source="nvml",
        )

    def _read_processes(self, handle: Any) -> tuple[tuple[VRAMProcess, ...], bool]:
        """Read per-process VRAM when the driver exposes it.

        On Windows/WDDM, NVML often returns process entries with
        ``usedGpuMemory = None``.  In that case there is no reliable per-process
        VRAM value, so the sample is device-level only.
        """

        usage: dict[int, int] = {}
        for function_name in (
            "nvmlDeviceGetGraphicsRunningProcesses",
            "nvmlDeviceGetComputeRunningProcesses",
        ):
            function = getattr(self._nvml, function_name, None)
            if function is None:
                continue
            try:
                rows = function(handle)
            except Exception:
                continue
            for row in rows or ():
                try:
                    pid = int(getattr(row, "pid", 0))
                    used = getattr(row, "usedGpuMemory", None)
                    if pid <= 0 or used is None:
                        continue
                    used = int(used)
                    # NVML uses an all-ones sentinel for "not available".
                    if used <= 0 or used >= (1 << 62):
                        continue
                    usage[pid] = max(usage.get(pid, 0), used)
                except Exception:
                    continue
        if not usage:
            return (), False
        processes: list[VRAMProcess] = []
        try:
            import psutil

            top = sorted(usage.items(), key=lambda item: item[1], reverse=True)[:20]
            for pid, used in top:
                try:
                    name = psutil.Process(pid).name()
                except Exception:
                    name = f"PID {pid}"
                processes.append(
                    VRAMProcess(
                        pid=pid,
                        name=name,
                        used_mb=_to_mb(used / 1024 / 1024),
                    )
                )
        except Exception:
            for pid, used in sorted(
                usage.items(), key=lambda item: item[1], reverse=True
            )[:20]:
                processes.append(
                    VRAMProcess(pid=pid, used_mb=_to_mb(used / 1024 / 1024))
                )
        return tuple(processes), True

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._nvml.nvmlShutdown()
        except Exception:
            pass


class _AMDADLXBackend:
    def __init__(self) -> None:
        self._adlx = None
        self._helper = None
        self._gpu = None
        self._monitoring = None
        self._device_name = "AMD GPU"
        self._total_mb: float | None = None
        self._closed = False
        try:
            from adlx import ADLX

            self._adlx = ADLX
            self._helper = ADLX.ADLXHelper()
            result = self._helper.Initialize()
            if not self._is_ok(result):
                raise RuntimeError(f"ADLX 初始化失败：{result}")
            system = self._helper.GetSystemServices()
            gpus = list(system.GetGPUs())
            if not gpus:
                raise RuntimeError("ADLX 未报告任何 AMD GPU")
            self._gpu = gpus[0]
            self._monitoring = system.GetPerformanceMonitoringServices()
            if self._monitoring is None:
                raise RuntimeError("ADLX 性能监控服务不可用")
            self._device_name = str(_call(self._gpu, "Name", "AMD GPU") or "AMD GPU")
            self._total_mb = _to_mb(_call(self._gpu, "TotalVRAM"))
            atexit.register(self.close)
        except Exception:
            self.close()
            raise

    def _is_ok(self, result: Any) -> bool:
        if self._adlx is None:
            return False
        try:
            return result == self._adlx.ADLX_RESULT.ADLX_OK
        except Exception:
            return str(result).endswith("ADLX_OK")

    def sample(self) -> VRAMSample:
        if self._monitoring is None or self._gpu is None:
            raise RuntimeError("ADLX 会话已关闭")
        metrics = self._monitoring.GetCurrentGPUMetrics(self._gpu)
        if metrics is None:
            raise RuntimeError("ADLX 未返回 GPU 指标")
        used = _to_mb(_call(metrics, "GPUVRAM"))
        shared_used = _to_mb(_call(metrics, "GPUSharedMemory"))
        return VRAMSample(
            timestamp=time.time(),
            vendor="AMD",
            device_name=self._device_name,
            dedicated_used_mb=used,
            dedicated_total_mb=self._total_mb,
            shared_used_mb=shared_used,
            shared_total_mb=None,
            source_confidence=CONFIDENCE_EXACT,
            processes=(),
            process_usage_available=False,
            status=VRAM_OK,
            source="adlx",
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        helper = self._helper
        self._helper = None
        self._monitoring = None
        self._gpu = None
        if helper is not None:
            try:
                helper.Terminate()
            except Exception:
                pass
        self._adlx = None


class VRAMMonitor:
    """Sample VRAM every two seconds on a dedicated daemon thread."""

    def __init__(
        self,
        *,
        interval: float = 2.0,
        queue_size: int = 8,
        probe_retry_seconds: float = 30.0,
    ) -> None:
        self.interval = max(1.0, float(interval))
        self.probe_retry_seconds = max(5.0, float(probe_retry_seconds))
        self.queue: queue.Queue[VRAMSample] = queue.Queue(maxsize=max(2, queue_size))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._backend: Any | None = None
        self._last_sample = VRAMSample.unavailable("尚未采样")
        self._next_probe = 0.0
        self._last_error: str | None = None

    # ------------------------------------------------------------------ life
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="WinPulse-VRAM",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> bool:
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout)
            alive = thread.is_alive()
        else:
            alive = False
        with self._lock:
            backend = self._backend
            self._backend = None
            if backend is not None:
                try:
                    backend.close()
                except Exception:
                    pass
        return not alive

    @property
    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    @property
    def last_sample(self) -> VRAMSample:
        with self._lock:
            return self._last_sample

    # --------------------------------------------------------------- sample
    def sample_once(self) -> VRAMSample:
        with self._lock:
            now = time.monotonic()
            if self._backend is None and now < self._next_probe:
                return self._last_sample
            if self._backend is None:
                self._probe_backend()
            if self._backend is None:
                return self._last_sample
            try:
                sample = self._backend.sample()
            except Exception as exc:
                error = f"显存采样失败：{exc}"
                self._last_error = error
                self._close_backend()
                self._next_probe = time.monotonic() + self.probe_retry_seconds
                sample = VRAMSample.unavailable(error)
            self._last_sample = sample
            return sample

    def _probe_backend(self) -> None:
        errors: list[str] = []
        for label, factory in (
            ("NVIDIA NVML", _NvidiaBackend),
            ("AMD ADLX", _AMDADLXBackend),
        ):
            try:
                backend = factory()
            except Exception as exc:
                errors.append(f"{label}: {type(exc).__name__}: {exc}")
                continue
            self._backend = backend
            self._last_error = None
            return
        self._backend = None
        self._last_error = "；".join(errors) if errors else "没有可用的 GPU 采集后端"
        self._next_probe = time.monotonic() + self.probe_retry_seconds
        self._last_sample = VRAMSample.unavailable(self._last_error)

    def _close_backend(self) -> None:
        backend = self._backend
        self._backend = None
        if backend is not None:
            try:
                backend.close()
            except Exception:
                pass

    def _run(self) -> None:
        while not self._stop.is_set():
            sample = self.sample_once()
            self._emit(sample)
            self._stop.wait(self.interval)

    def _emit(self, sample: VRAMSample) -> None:
        try:
            self.queue.put_nowait(sample)
        except queue.Full:
            try:
                self.queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.queue.put_nowait(sample)
            except queue.Full:
                pass


__all__ = [
    "CONFIDENCE_ESTIMATED",
    "CONFIDENCE_EXACT",
    "CONFIDENCE_UNAVAILABLE",
    "VRAM_OK",
    "VRAM_UNAVAILABLE",
    "VRAMMonitor",
    "VRAMProcess",
    "VRAMSample",
]
