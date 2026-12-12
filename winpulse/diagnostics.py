"""Read-only diagnostic snapshots and item-level comparisons."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class DiagnosticChange:
    category: str
    item: str
    change: str
    detail: str


def load_snapshot(path: Path | str) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    return data if isinstance(data, dict) else {}


def save_snapshot(path: Path | str, data: dict[str, Any]) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with open(destination, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)


def _index(data: dict[str, Any], key: str, item_key: str) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    items = data.get(key) or []
    if not isinstance(items, list):
        return result
    for item in items:
        if isinstance(item, dict):
            value = str(item.get(item_key) or "")
            if value:
                result[value] = item
    return result


def compare_snapshots(
    old: dict[str, Any],
    new: dict[str, Any],
) -> list[DiagnosticChange]:
    changes: list[DiagnosticChange] = []
    specs = (
        ("启动项", "startup", "key", ("enabled", "protected", "source")),
        ("服务", "services", "name", ("start_type", "suggestion", "status")),
        ("计划任务", "tasks", "key", ("state", "triggers", "last_result")),
    )
    for label, key, item_key, fields in specs:
        old_items = _index(old, key, item_key)
        new_items = _index(new, key, item_key)
        for item_id in sorted(set(old_items) | set(new_items)):
            if item_id not in old_items:
                changes.append(DiagnosticChange(label, item_id, "新增", "当前快照中新增"))
                continue
            if item_id not in new_items:
                changes.append(DiagnosticChange(label, item_id, "移除", "当前快照中已不存在"))
                continue
            old_item = old_items[item_id]
            new_item = new_items[item_id]
            for field in fields:
                before = old_item.get(field)
                after = new_item.get(field)
                if before != after:
                    changes.append(
                        DiagnosticChange(
                            label,
                            item_id,
                            "变化",
                            f"{field}: {before!r} → {after!r}",
                        )
                    )
    return changes


__all__ = [
    "DiagnosticChange",
    "compare_snapshots",
    "load_snapshot",
    "save_snapshot",
]
