"""Narrow read-only network diagnostics: connections and basic latency."""

from __future__ import annotations

import ipaddress
import locale
import re
import subprocess
import time
import winreg
from dataclasses import dataclass, field

import psutil

NETWORK_TIMEOUT = 5.0
DNS_PROBE_NAME = "example.com"
PUBLIC_DNS = ("223.5.5.5", "8.8.8.8")
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(slots=True)
class ConnectionItem:
    protocol: str
    local: str
    remote: str
    status: str
    pid: int | None
    process_name: str


@dataclass(slots=True)
class ConnectionScan:
    items: list[ConnectionItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    scanned_at: float = field(default_factory=time.time)


@dataclass(slots=True)
class LatencyResult:
    kind: str
    target: str
    status: str
    latency_ms: float | None = None
    loss_percent: float | None = None
    detail: str = ""


@dataclass(slots=True)
class NetworkLatencyReport:
    gateway: str | None
    results: list[LatencyResult] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    measured_at: float = field(default_factory=time.time)


def _endpoint(address: object) -> str:
    if not address:
        return "—"
    try:
        ip = str(getattr(address, "ip", ""))
        port = getattr(address, "port", None)
        if port is None:
            port = address[1]  # type: ignore[index]
    except (AttributeError, IndexError, TypeError):
        return "—"
    if ":" in ip:
        return f"[{ip}]:{port}"
    return f"{ip}:{port}"


def _process_name(pid: int | None) -> str:
    if pid is None or pid <= 0:
        return "系统/未知"
    try:
        name = psutil.Process(pid).name()
    except psutil.AccessDenied:
        return "需要更高权限"
    except psutil.NoSuchProcess:
        return "进程已退出"
    except (OSError, ValueError):
        return "未知"
    return name or f"PID {pid}"


def _run_command(
    command: list[str],
    timeout: float = NETWORK_TIMEOUT,
) -> tuple[int | None, str, str, bool]:
    """Run a console command without flashing a window.

    Returns ``(returncode, stdout, stderr, timed_out)``.  A missing command is
    reported as a normal failure, not as an exception to the GUI thread.
    """

    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding=locale.getpreferredencoding(False) or "utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
        return completed.returncode, completed.stdout, completed.stderr, False
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout or ""
        if isinstance(output, bytes):
            output = output.decode(locale.getpreferredencoding(False), errors="replace")
        return None, str(output), "超时", True
    except (OSError, ValueError) as exc:
        return None, "", str(exc), False


class NetworkDiagnostics:
    def list_connections(self) -> ConnectionScan:
        scan = ConnectionScan()
        try:
            connections = psutil.net_connections(kind="inet")
        except psutil.AccessDenied:
            scan.warnings.append("读取系统连接需要更高权限，当前只显示可访问部分。")
            return scan
        except (OSError, RuntimeError) as exc:
            scan.warnings.append(f"读取连接失败：{exc}")
            return scan
        for connection in connections:
            pid = getattr(connection, "pid", None)
            protocol = "TCP" if connection.type == 1 else "UDP"
            status_value = str(getattr(connection, "status", "") or "")
            scan.items.append(
                ConnectionItem(
                    protocol=protocol,
                    local=_endpoint(connection.laddr),
                    remote=_endpoint(connection.raddr),
                    status="—" if status_value in ("", "NONE") else status_value,
                    pid=pid,
                    process_name=_process_name(pid),
                )
            )
        scan.items.sort(
            key=lambda item: (
                item.process_name.casefold(),
                item.remote.casefold(),
                item.local.casefold(),
            )
        )
        return scan

    def _default_gateway(self) -> tuple[str | None, str | None]:
        code, out, err, timed_out = _run_command(["route", "print", "-4"])
        if timed_out:
            return None, "读取路由表超时"
        if code != 0:
            return None, err or out or "读取路由表失败"
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[0] == "0.0.0.0" and parts[1] == "0.0.0.0":
                gateway = parts[2]
                if gateway not in ("0.0.0.0", "On-link"):
                    return gateway, None
        return None, "未找到默认网关"

    @staticmethod
    def _system_dns() -> list[str]:
        values: list[str] = []
        base = r"SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces"
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as interfaces:
                subkey_count = winreg.QueryInfoKey(interfaces)[0]
                for index in range(subkey_count):
                    try:
                        name = winreg.EnumKey(interfaces, index)
                        with winreg.OpenKey(interfaces, name) as interface:
                            for value_name in ("NameServer", "DhcpNameServer"):
                                try:
                                    raw = str(winreg.QueryValueEx(interface, value_name)[0])
                                except OSError:
                                    continue
                                for part in re.split(r"[\s,]+", raw):
                                    part = part.strip()
                                    if not part:
                                        continue
                                    try:
                                        ipaddress.ip_address(part)
                                    except ValueError:
                                        continue
                                    if part not in values:
                                        values.append(part)
                    except OSError:
                        continue
        except OSError:
            pass
        return values

    def _ping(self, target: str) -> LatencyResult:
        code, out, err, timed_out = _run_command(
            ["ping", "-n", "4", "-w", "1000", target]
        )
        if timed_out:
            return LatencyResult("网关", target, "超时", None, None, "4 次探测超过 5 秒")
        if not out and code != 0:
            return LatencyResult("网关", target, "失败", None, None, err or "ping 执行失败")
        average_match = re.search(r"(?:Average|平均)\s*=\s*(\d+)\s*ms", out, re.I)
        if average_match:
            average = float(average_match.group(1))
        else:
            values = [float(value) for value in re.findall(r"(\d+)\s*ms", out, re.I)]
            average = sum(values) / len(values) if values else None
        loss_match = re.search(r"(\d+)%\s*(?:loss|丢失)", out, re.I)
        if not loss_match:
            loss_match = re.search(r"\((\d+)%", out)
        loss = float(loss_match.group(1)) if loss_match else None
        if average is None:
            return LatencyResult("网关", target, "失败", None, loss, "ping 无有效回复")
        return LatencyResult("网关", target, "正常", average, loss)

    def _dns(self, target: str, kind: str) -> LatencyResult:
        started = time.perf_counter()
        code, out, err, timed_out = _run_command(
            ["nslookup", DNS_PROBE_NAME, target], timeout=NETWORK_TIMEOUT
        )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if timed_out:
            return LatencyResult(kind, target, "超时", None, None, "DNS 查询超过 5 秒")
        lowered = out.casefold()
        if (
            "can't find" in lowered
            or "找不到" in out
            or "non-existent" in lowered
        ):
            return LatencyResult(kind, target, "失败", elapsed_ms, None, err or "域名未解析")
        if code != 0:
            return LatencyResult(kind, target, "失败", elapsed_ms, None, err or "nslookup 执行失败")
        if not re.search(r"(?:Name|名称)\s*:", out, re.I):
            return LatencyResult(kind, target, "失败", elapsed_ms, None, "没有返回名称记录")
        return LatencyResult(kind, target, "成功", round(elapsed_ms, 1))

    def measure_latency(self) -> NetworkLatencyReport:
        report = NetworkLatencyReport(gateway=None)
        gateway, error = self._default_gateway()
        report.gateway = gateway
        if gateway:
            report.results.append(self._ping(gateway))
        else:
            report.results.append(
                LatencyResult("网关", "—", "不可用", None, None, error or "未找到默认网关")
            )
        system_dns = self._system_dns()
        if not system_dns:
            report.warnings.append("未从注册表读取到系统 DNS，仅测试公共 DNS。")
        for server in system_dns:
            report.results.append(self._dns(server, "系统 DNS"))
        for server in PUBLIC_DNS:
            report.results.append(self._dns(server, "公共 DNS"))
        return report


__all__ = [
    "ConnectionItem",
    "ConnectionScan",
    "DNS_PROBE_NAME",
    "LatencyResult",
    "NETWORK_TIMEOUT",
    "NetworkDiagnostics",
    "NetworkLatencyReport",
    "PUBLIC_DNS",
]
