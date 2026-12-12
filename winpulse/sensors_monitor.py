"""Read-only temperature/fan/battery monitoring.

CPU/motherboard/fan sensors are intentionally reported as unavailable in the
first version.  The previous candidate, LibreHardwareMonitorLib + pythonnet,
often relies on a kernel driver and can require administrator setup, which this
project explicitly avoids.  GPU temperature is read from the already-running
NVML/ADLX backend of the VRAM monitor; no second initialization is performed.
"""

from __future__ import annotations

import json
import queue
import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Any

import psutil

from .vram_monitor import VRAMMonitor
from .windows_ops import run_powershell

TEMP_SUSTAIN_SECONDS = 60.0
TEMP_THRESHOLD_C = 90.0


@dataclass(slots=True)
class BatteryInfo:
    present: bool = False
    percent: float | None = None
    plugged: bool | None = None
    seconds_left: int | None = None
    design_mwh: float | None = None
    full_charge_mwh: float | None = None
    cycle_count: int | None = None
    discharge_w: float | None = None
    health_percent: float | None = None
    source: str = "unavailable"
    error: str | None = None

    @property
    def on_battery(self) -> bool:
        return bool(self.present and self.plugged is False)


@dataclass(slots=True)
class SensorSample:
    timestamp: float
    cpu_temp_c: float | None = None
    gpu_temp_c: float | None = None
    motherboard_temp_c: float | None = None
    disk_temp_c: float | None = None
    fan_rpm: int | None = None
    battery: BatteryInfo = field(default_factory=BatteryInfo)
    errors: list[str] = field(default_factory=list)
    source: str = ""

    @property
    def max_temp_c(self) -> float | None:
        values = [
            value
            for value in (self.cpu_temp_c, self.gpu_temp_c)
            if value is not None
        ]
        return max(values) if values else None


@dataclass(slots=True)
class TemperatureSuggestion:
    triggered_at: float
    max_temp_c: float
    message: str
    cpu_temp_c: float | None = None
    gpu_temp_c: float | None = None


class TemperatureAdvisor:
    """Sustained >90 C detector.  It never changes fan/power settings."""

    def __init__(
        self,
        threshold_c: float = TEMP_THRESHOLD_C,
        sustain_seconds: float = TEMP_SUSTAIN_SECONDS,
    ) -> None:
        self.threshold_c = max(1.0, float(threshold_c))
        self.sustain_seconds = max(1.0, float(sustain_seconds))
        self._high_since: float | None = None
        self._active = False
        self._dismissed = False
        self._emitted = False

    def observe(
        self,
        sample: SensorSample,
        now: float | None = None,
    ) -> TemperatureSuggestion | None:
        now = time.monotonic() if now is None else float(now)
        maximum = sample.max_temp_c
        if maximum is None or maximum <= self.threshold_c:
            self.reset()
            return None
        if self._high_since is None:
            self._high_since = now
        self._active = True
        if self._dismissed or self._emitted:
            return None
        if now - self._high_since < self.sustain_seconds:
            return None
        self._emitted = True
        message = (
            "温度持续偏高，建议检查散热或降低负载。"
            f"（最高 {maximum:.0f}°C，持续超过 {self.sustain_seconds:.0f} 秒）"
        )
        return TemperatureSuggestion(
            triggered_at=time.time(),
            max_temp_c=maximum,
            message=message,
            cpu_temp_c=sample.cpu_temp_c,
            gpu_temp_c=sample.gpu_temp_c,
        )

    def dismiss(self) -> None:
        self._dismissed = True

    def reset(self) -> None:
        self._high_since = None
        self._active = False
        self._dismissed = False
        self._emitted = False

    @property
    def active(self) -> bool:
        return self._active


def _call(obj: Any, name: str) -> Any:
    method = getattr(obj, name, None)
    if method is None:
        return None
    try:
        return method() if callable(method) else method
    except Exception:
        return None


def _number(value: Any) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


class SensorMonitor:
    """Sample GPU temperature every 5 s and battery state via psutil/WMI."""

    def __init__(
        self,
        vram_monitor: VRAMMonitor,
        *,
        interval: float = 5.0,
        queue_size: int = 8,
    ) -> None:
        self.vram_monitor = vram_monitor
        self.interval = max(2.0, float(interval))
        self.queue: queue.Queue[SensorSample] = queue.Queue(maxsize=max(2, queue_size))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._battery_static_loaded = False
        self._battery_static: dict[str, Any] = {}
        self._battery_static_error: str | None = None
        self._last_battery_query = 0.0
        self._battery_dynamic: dict[str, Any] = {}
        self._last_battery_dynamic_query = 0.0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="WinPulse-Sensors",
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

    def sample_once(self) -> SensorSample:
        errors: list[str] = []
        gpu_temp = self._read_gpu_temp()
        if gpu_temp is None:
            errors.append("GPU 温度不可用")
        battery = self._read_battery()
        return SensorSample(
            timestamp=time.time(),
            gpu_temp_c=gpu_temp,
            battery=battery,
            errors=errors,
            source="NVML/ADLX + psutil/WMI",
        )

    def _run(self) -> None:
        while not self._stop.is_set():
            sample = self.sample_once()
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
            self._stop.wait(self.interval)

    def _read_gpu_temp(self) -> float | None:
        """Reuse the VRAM monitor's initialized NVML/ADLX backend."""

        backend = getattr(self.vram_monitor, "_backend", None)
        if backend is None:
            return None
        lock = getattr(self.vram_monitor, "_lock", None)
        context = lock if lock is not None else nullcontext()
        try:
            with context:
                nvml = getattr(backend, "_nvml", None)
                handle = getattr(backend, "_handle", None)
                if nvml is not None and handle is not None:
                    sensor = getattr(nvml, "NVML_TEMPERATURE_GPU", 0)
                    return _number(nvml.nvmlDeviceGetTemperature(handle, sensor))
                monitoring = getattr(backend, "_monitoring", None)
                gpu = getattr(backend, "_gpu", None)
                if monitoring is not None and gpu is not None:
                    metrics = monitoring.GetCurrentGPUMetrics(gpu)
                    return _number(_call(metrics, "GPUTemperature"))
        except Exception:
            return None
        return None

    def _read_battery(self) -> BatteryInfo:
        try:
            battery = psutil.sensors_battery()
        except Exception as exc:
            return BatteryInfo(present=False, error=str(exc))
        if battery is None:
            return BatteryInfo(present=False, source="psutil")
        if not self._battery_static_loaded and time.monotonic() - self._last_battery_query > 60:
            self._load_battery_static()
        if not battery.power_plugged and (
            time.monotonic() - self._last_battery_dynamic_query > 15
        ):
            self._load_battery_dynamic()
        seconds_left = battery.secsleft
        if seconds_left in (psutil.POWER_TIME_UNKNOWN, psutil.POWER_TIME_UNLIMITED):
            seconds_left = None
        info = BatteryInfo(
            present=True,
            percent=float(battery.percent),
            plugged=bool(battery.power_plugged),
            seconds_left=seconds_left,
            source="psutil + WMI",
            error=self._battery_static_error,
        )
        design = _number(self._battery_static.get("designed"))
        full = _number(self._battery_static.get("full"))
        info.design_mwh = design
        info.full_charge_mwh = full
        try:
            cycles = self._battery_static.get("cycles")
            info.cycle_count = int(cycles) if cycles is not None else None
        except (TypeError, ValueError):
            info.cycle_count = None
        if design and full and design > 0:
            info.health_percent = max(0.0, min(200.0, full * 100.0 / design))
        discharge_mw = _number(self._battery_dynamic.get("discharge_mw"))
        if discharge_mw is None:
            discharge_mw = _number(self._battery_static.get("discharge_mw"))
        if discharge_mw is not None and discharge_mw > 0:
            info.discharge_w = discharge_mw / 1000.0
        return info

    def _load_battery_dynamic(self) -> None:
        self._last_battery_dynamic_query = time.monotonic()
        script = r"""
$ErrorActionPreference = 'SilentlyContinue'
$status = Get-CimInstance -Namespace root/WMI -ClassName BatteryStatus |
    Select-Object -First 1
$discharge = $null
if ($status) { $discharge = [double]$status.DischargeRate }
[pscustomobject]@{ discharge_mw = $discharge } | ConvertTo-Json -Compress
"""
        ok, out, _err = run_powershell(script, timeout=20)
        if not ok or not out:
            return
        try:
            data = json.loads(out)
        except (TypeError, ValueError):
            return
        if isinstance(data, dict):
            self._battery_dynamic = data

    def _load_battery_static(self) -> None:
        self._battery_static_loaded = True
        self._last_battery_query = time.monotonic()
        script = r"""
$ErrorActionPreference = 'SilentlyContinue'
$static = Get-CimInstance -Namespace root/WMI -ClassName BatteryStaticData |
    Select-Object -First 1
$full = Get-CimInstance -Namespace root/WMI -ClassName BatteryFullChargedCapacity |
    Select-Object -First 1
$cycles = Get-CimInstance -Namespace root/WMI -ClassName BatteryCycleCount |
    Select-Object -First 1
$status = Get-CimInstance -Namespace root/WMI -ClassName BatteryStatus |
    Select-Object -First 1
$designed = $null
$fullCapacity = $null
$cycleCount = $null
$discharge = $null
if ($static) { $designed = [double]$static.DesignedCapacity }
if ($full) { $fullCapacity = [double]$full.FullChargedCapacity }
if ($cycles) { $cycleCount = [int]$cycles.CycleCount }
if ($status) { $discharge = [double]$status.DischargeRate }
[pscustomobject]@{
    designed = $designed
    full = $fullCapacity
    cycles = $cycleCount
    discharge_mw = $discharge
} | ConvertTo-Json -Compress
"""
        ok, out, err = run_powershell(script, timeout=25)
        if not ok or not out:
            self._battery_static_error = err or out or "无法读取电池 WMI 数据"
            return
        try:
            data = json.loads(out)
        except (TypeError, ValueError):
            self._battery_static_error = "电池 WMI 输出无法解析"
            return
        if isinstance(data, dict):
            self._battery_static = data
            self._battery_static_error = None
        else:
            self._battery_static_error = "电池 WMI 输出格式异常"


def battery_banner_suffix(battery: BatteryInfo | None) -> str:
    if battery is None or not battery.on_battery:
        return ""
    return "\n当前为电池供电，建议优先关闭后台高负载进程以延长续航。"


__all__ = [
    "BatteryInfo",
    "SensorMonitor",
    "SensorSample",
    "TEMP_SUSTAIN_SECONDS",
    "TEMP_THRESHOLD_C",
    "TemperatureAdvisor",
    "TemperatureSuggestion",
    "battery_banner_suffix",
]
