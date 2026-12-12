"""Read-only service dependency lookup via structured PowerShell objects."""

from __future__ import annotations

import json
from dataclasses import dataclass

from .windows_ops import run_powershell

_DEPENDENCY_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$name = $env:WINPULSE_SERVICE_NAME
$service = Get-Service -Name $name -ErrorAction Stop
$dependents = @($service.DependentServices | ForEach-Object { [string]$_.Name })
$required = @($service.RequiredServices | ForEach-Object { [string]$_.Name })
[pscustomobject]@{
    name = [string]$service.Name
    display_name = [string]$service.DisplayName
    status = [string]$service.Status
    dependents = @($dependents)
    required = @($required)
} | ConvertTo-Json -Depth 3 -Compress
"""


@dataclass(slots=True)
class ServiceDependencies:
    name: str
    display_name: str
    status: str
    dependents: list[str]
    required: list[str]
    error: str = ""

    @property
    def available(self) -> bool:
        return not self.error


def query_dependencies(name: str) -> ServiceDependencies:
    ok, out, err = run_powershell(
        _DEPENDENCY_SCRIPT,
        env_extra={"WINPULSE_SERVICE_NAME": name},
        timeout=20,
    )
    if not ok or not out:
        return ServiceDependencies(name, name, "", [], [], err or "无法读取服务依赖。")
    try:
        data = json.loads(out)
    except (TypeError, ValueError) as exc:
        return ServiceDependencies(name, name, "", [], [], f"依赖输出无法解析：{exc}")
    if not isinstance(data, dict):
        return ServiceDependencies(name, name, "", [], [], "依赖输出格式异常。")

    def names(value: object) -> list[str]:
        if isinstance(value, str):
            return [value]
        if isinstance(value, list):
            return [str(item) for item in value]
        return []

    return ServiceDependencies(
        name=str(data.get("name") or name),
        display_name=str(data.get("display_name") or name),
        status=str(data.get("status") or ""),
        dependents=names(data.get("dependents")),
        required=names(data.get("required")),
    )


__all__ = ["ServiceDependencies", "query_dependencies"]
