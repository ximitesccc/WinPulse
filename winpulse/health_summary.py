"""Aggregate health states without reading collectors or GUI objects directly.

Each provider normalizes its own data into :class:`HealthInputs`; this module
contains only the rules and presentation-neutral result objects.  It has no Qt
or CustomTkinter imports.
"""

from __future__ import annotations

from dataclasses import dataclass

STATUS_NORMAL = "正常"
STATUS_ATTENTION = "注意"
STATUS_UNAVAILABLE = "不可用"

SEVERITY_NONE = "none"
SEVERITY_YELLOW = "yellow"
SEVERITY_RED = "red"
SEVERITY_GRAY = "gray"


@dataclass(slots=True)
class HealthInputs:
    startup_enabled_third_party: int | None = None
    services_suggest_manual: int | None = None
    scheduled_third_party: int | None = None
    disk_low: bool | None = None
    memory_attention: bool | None = None
    vram_attention: bool | None = None
    temperature_attention: bool | None = None
    crash_events_7d: int | None = None


@dataclass(slots=True)
class HealthItem:
    key: str
    label: str
    value: str
    status: str
    severity: str
    target: str
    detail: str = ""


class HealthSummary:
    STARTUP_THRESHOLD = 8

    def evaluate(self, inputs: HealthInputs) -> list[HealthItem]:
        return [
            self._startup(inputs.startup_enabled_third_party),
            self._services(inputs.services_suggest_manual),
            self._tasks(inputs.scheduled_third_party),
            self._disk(inputs.disk_low),
            self._flag(
                "memory",
                "内存",
                inputs.memory_attention,
                "memory",
                "持续高内存建议已触发",
                "内存占用正常",
            ),
            self._flag(
                "vram",
                "显存",
                inputs.vram_attention,
                "vram",
                "持续高显存建议已触发",
                "显存占用正常",
            ),
            self._flag(
                "temperature",
                "温度",
                inputs.temperature_attention,
                "temperature",
                "持续高温建议已触发",
                "温度正常",
            ),
            self._crash(inputs.crash_events_7d),
        ]

    def _startup(self, count: int | None) -> HealthItem:
        if count is None:
            return self._unavailable("startup", "启动项", "startup")
        if count > self.STARTUP_THRESHOLD:
            return HealthItem(
                "startup",
                "启动项",
                f"{count} 个",
                STATUS_ATTENTION,
                SEVERITY_YELLOW,
                "startup",
                f"已启用第三方启动项 {count} 个，超过阈值 {self.STARTUP_THRESHOLD}",
            )
        return HealthItem(
            "startup",
            "启动项",
            f"{count} 个",
            STATUS_NORMAL,
            SEVERITY_NONE,
            "startup",
            "已启用第三方启动项数量在阈值内",
        )

    def _services(self, count: int | None) -> HealthItem:
        if count is None:
            return self._unavailable("services", "服务", "services")
        if count > 0:
            return HealthItem(
                "services",
                "服务",
                f"{count} 个",
                STATUS_ATTENTION,
                SEVERITY_YELLOW,
                "services",
                "存在建议改为手动的自动服务，请逐项确认",
            )
        return HealthItem(
            "services",
            "服务",
            "0 个",
            STATUS_NORMAL,
            SEVERITY_NONE,
            "services",
            "没有标记为通常可改为手动的自动服务",
        )

    def _tasks(self, count: int | None) -> HealthItem:
        if count is None:
            return self._unavailable("tasks", "计划任务", "tasks")
        if count > 0:
            return HealthItem(
                "tasks",
                "计划任务",
                f"{count} 个",
                STATUS_ATTENTION,
                SEVERITY_YELLOW,
                "tasks",
                "存在登录/启动触发的第三方计划任务，请只读检查",
            )
        return HealthItem(
            "tasks",
            "计划任务",
            "0 个",
            STATUS_NORMAL,
            SEVERITY_NONE,
            "tasks",
            "没有登录/启动触发的第三方计划任务",
        )

    def _disk(self, low: bool | None) -> HealthItem:
        if low is None:
            return self._unavailable("disk", "磁盘", "cleanup")
        if low:
            return HealthItem(
                "disk",
                "磁盘",
                "注意",
                STATUS_ATTENTION,
                SEVERITY_RED,
                "cleanup",
                "存在剩余空间低于 10% 的分区",
            )
        return HealthItem(
            "disk",
            "磁盘",
            "正常",
            STATUS_NORMAL,
            SEVERITY_NONE,
            "cleanup",
            "分区剩余空间均不低于 10%",
        )

    def _crash(self, count: int | None) -> HealthItem:
        if count is None:
            return self._unavailable("crash", "崩溃事件", "events")
        if count > 0:
            return HealthItem(
                "crash",
                "崩溃事件",
                f"{count} 条",
                STATUS_ATTENTION,
                SEVERITY_YELLOW,
                "events",
                "最近 7 天存在 41/1001/6008 事件，请查看只读摘要",
            )
        return HealthItem(
            "crash",
            "崩溃事件",
            "0 条",
            STATUS_NORMAL,
            SEVERITY_NONE,
            "events",
            "最近 7 天没有 41/1001/6008 事件",
        )

    def _flag(
        self,
        key: str,
        label: str,
        active: bool | None,
        target: str,
        attention_detail: str,
        normal_detail: str,
    ) -> HealthItem:
        if active is None:
            return self._unavailable(key, label, target)
        if active:
            return HealthItem(
                key,
                label,
                "注意",
                STATUS_ATTENTION,
                SEVERITY_YELLOW,
                target,
                attention_detail,
            )
        return HealthItem(
            key,
            label,
            "正常",
            STATUS_NORMAL,
            SEVERITY_NONE,
            target,
            normal_detail,
        )

    @staticmethod
    def _unavailable(key: str, label: str, target: str) -> HealthItem:
        return HealthItem(
            key,
            label,
            "不可用",
            STATUS_UNAVAILABLE,
            SEVERITY_GRAY,
            target,
            "对应模块的数据源尚未就绪或已降级",
        )


__all__ = [
    "HealthInputs",
    "HealthItem",
    "HealthSummary",
    "SEVERITY_GRAY",
    "SEVERITY_NONE",
    "SEVERITY_RED",
    "SEVERITY_YELLOW",
    "STATUS_ATTENTION",
    "STATUS_NORMAL",
    "STATUS_UNAVAILABLE",
]
