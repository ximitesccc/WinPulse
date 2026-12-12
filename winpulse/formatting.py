"""Human-readable formatting helpers (kept free of GUI imports)."""

from __future__ import annotations

from datetime import datetime


def format_bytes(value: float | int | None, *, per_second: bool = False) -> str:
    if value is None:
        return "N/A"
    value = float(value)
    sign = "-" if value < 0 else ""
    value = abs(value)
    units = ("B", "KB", "MB", "GB", "TB")
    index = 0
    while value >= 1024.0 and index < len(units) - 1:
        value /= 1024.0
        index += 1
    if index == 0:
        text = f"{sign}{int(value)} {units[index]}"
    elif value >= 100:
        text = f"{sign}{value:.0f} {units[index]}"
    elif value >= 10:
        text = f"{sign}{value:.1f} {units[index]}"
    else:
        text = f"{sign}{value:.2f} {units[index]}"
    if per_second:
        text += "/s"
    return text


def format_percent(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "N/A"
    return f"{value:.{digits}f}%"


def format_timestamp(value: str | float | None, *, local: bool = True) -> str:
    if not value:
        return "-"
    try:
        if isinstance(value, (int, float)):
            moment = datetime.fromtimestamp(value)
        else:
            moment = datetime.fromisoformat(value)
            if moment.tzinfo is not None:
                moment = moment.astimezone()
        if not local:
            return moment.isoformat(timespec="seconds")
        return moment.strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OSError, TypeError):
        return str(value)


def shorten_path(path: str, limit: int = 64) -> str:
    if not path:
        return ""
    if len(path) <= limit:
        return path
    keep = max(8, limit - 3)
    head = keep // 2
    tail = keep - head
    return f"{path[:head]}...{path[-tail:]}"
