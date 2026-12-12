"""VRAM advice logic.

No operation is performed here.  The advisor only decides when a sustained
high-VRAM condition deserves a banner and how to describe the top processes
when the driver exposes per-process VRAM.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from .vram_monitor import (
    CONFIDENCE_ESTIMATED,
    VRAM_UNAVAILABLE,
    VRAMProcess,
    VRAMSample,
)

_BROWSER_NAMES = {
    "chrome.exe",
    "msedge.exe",
    "msedgewebview2.exe",
    "firefox.exe",
    "opera.exe",
    "brave.exe",
    "vivaldi.exe",
    "chromium.exe",
}
_RENDER_KEYWORDS = (
    "blender",
    "unreal",
    "unity",
    "maya",
    "3dsmax",
    "3ds max",
    "cinema 4d",
    "houdini",
    "premiere",
    "aftereffects",
    "after effects",
    "davinci",
    "resolve",
    "render",
    "training",
    "trainer",
    "stable-diffusion",
    "stable diffusion",
    "comfyui",
    "octane",
    "redshift",
)
_GAME_KEYWORDS = (
    "game",
    "steam",
    "epicgames",
    "epic games",
    "battle.net",
    "riot",
    "launcher",
    "wuthering",
    "genshin",
    "honkai",
)


@dataclass(slots=True)
class VRAMProcessNote:
    pid: int
    name: str
    used_mb: float | None
    note: str


@dataclass(slots=True)
class VRAMSuggestion:
    triggered_at: float
    vendor: str
    device_name: str
    used_mb: float
    total_mb: float
    usage_percent: float
    top_processes: tuple[VRAMProcessNote, ...] = ()
    message: str = ""
    source_confidence: str = "exact"


def annotate_process(process: VRAMProcess) -> str:
    """Return a cautious, non-actionable description for one process."""

    raw_name = (process.name or "").strip()
    name = raw_name.casefold()
    if name == "dwm.exe":
        return "桌面窗口管理器，系统进程，正常占用 500–800 MB，不建议操作"
    if name in _BROWSER_NAMES:
        return "浏览器 GPU 进程，可尝试关闭闲置标签页"
    if any(keyword in name for keyword in _RENDER_KEYWORDS):
        return "渲染/训练类高显存应用，可尝试重启该程序或降低画质/批次设置"
    if any(keyword in name for keyword in _GAME_KEYWORDS):
        return "游戏/启动器类高显存应用，可尝试重启游戏或降低画质设置"
    return ""


class VRAMAdvisor:
    """Sustained-high-VRAM detector with a dismissible one-shot suggestion."""

    def __init__(
        self,
        threshold_percent: float = 85.0,
        sustain_seconds: float = 30.0,
    ) -> None:
        self.threshold_percent = max(1.0, min(100.0, float(threshold_percent)))
        self.sustain_seconds = max(1.0, float(sustain_seconds))
        self._high_since: float | None = None
        self._active = False
        self._dismissed = False
        self._emitted = False

    def observe(
        self,
        sample: VRAMSample,
        now: float | None = None,
    ) -> VRAMSuggestion | None:
        now = time.monotonic() if now is None else float(now)
        if sample.status == VRAM_UNAVAILABLE or not sample.available:
            self.reset()
            return None
        ratio = sample.dedicated_percent
        if ratio is None:
            # Without a total, we cannot make a threshold claim.
            self.reset()
            return None
        if ratio < self.threshold_percent:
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
        return self._build_suggestion(sample, ratio)

    def _build_suggestion(
        self,
        sample: VRAMSample,
        ratio: float,
    ) -> VRAMSuggestion:
        top: list[VRAMProcessNote] = []
        if sample.process_usage_available and sample.processes:
            candidates = [
                process
                for process in sample.processes
                if process.used_mb is not None and process.used_mb > 0
            ]
            candidates.sort(key=lambda item: item.used_mb or 0.0, reverse=True)
            for process in candidates[:3]:
                top.append(
                    VRAMProcessNote(
                        pid=process.pid,
                        name=process.name or f"PID {process.pid}",
                        used_mb=process.used_mb,
                        note=annotate_process(process),
                    )
                )

        device = f"{sample.vendor} {sample.device_name}".strip()
        used = sample.dedicated_used_mb or 0.0
        total = sample.dedicated_total_mb or 0.0
        confidence = (
            "（估算值）" if sample.source_confidence == CONFIDENCE_ESTIMATED else ""
        )
        lines = [
            f"显存持续偏高：{device} 专用显存 {used:.0f} / {total:.0f} MB"
            f"（{ratio:.1f}%{confidence}），已超过 {self.sustain_seconds:.0f} 秒。"
        ]
        if top:
            lines.append("Top 3 进程：")
            for process in top:
                text = f"· {process.name}（PID {process.pid}"
                if process.used_mb is not None:
                    text += f"，约 {process.used_mb:.0f} MB"
                text += "）"
                if process.note:
                    text += f"：{process.note}"
                lines.append(text)
        else:
            lines.append(
                "显卡驱动未提供可靠的按进程显存占用，仅显示设备级总量。"
            )
        lines.append(
            "建议：可关闭闲置标签页、重启高占用程序或降低其画质/批次设置；"
            "本工具不会自动操作。"
        )
        return VRAMSuggestion(
            triggered_at=time.time(),
            vendor=sample.vendor,
            device_name=sample.device_name,
            used_mb=used,
            total_mb=total,
            usage_percent=ratio,
            top_processes=tuple(top),
            message="\n".join(lines),
            source_confidence=sample.source_confidence,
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
        """True while dedicated VRAM is above threshold for this episode."""

        return self._active

    @property
    def high_since(self) -> float | None:
        return self._high_since

    @property
    def dismissed(self) -> bool:
        return self._dismissed


__all__ = [
    "VRAMAdvisor",
    "VRAMProcessNote",
    "VRAMSuggestion",
    "annotate_process",
]
