"""Disk cleanup scanning, execution and quarantine rollback.

Safety model
------------
* User-owned temp and browser cache files are *moved* into an app-managed
  quarantine, so the rollback centre can restore them.  They still occupy disk
  space until the user explicitly purges the quarantine.
* OS-managed caches (System Temp, Windows Update downloads, Prefetch,
  thumbnails) are deleted permanently because moving them is often pointless
  and can break the component that owns them.  Those operations are logged as
  non-recoverable.
* The Recycle Bin is emptied only after a separate high-risk confirmation and
  is never reversible.
* Reparse points/junctions are never followed.  Locked files are skipped and
  reported, not forced.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import DATA_DIR, QUARANTINE_DIR
from .logger import Database
from .models import ActionResult
from .windows_ops import (
    create_restore_point as create_windows_restore_point,
    empty_recycle_bin,
    flush_dns,
    get_recycle_bin_info,
)

REPARSE_POINT = 0x0400
MAX_SCAN_FILES = 250_000


@dataclass(slots=True)
class CleanupCategory:
    key: str
    name: str
    mode: str
    risk: str
    requires_admin: bool
    recoverable: bool
    default_selected: bool
    path_summary: str
    notes: str
    roots: tuple[str, ...] = ()
    patterns: tuple[str, ...] = ()
    file_count: int = 0
    total_bytes: int = 0
    scan_errors: int = 0
    truncated: bool = False

    @property
    def risk_label(self) -> str:
        return self.risk

    @property
    def mode_label(self) -> str:
        return {
            "quarantine": "移至隔离区（可还原）",
            "delete": "永久删除（不可还原）",
            "recycle_bin": "清空回收站（不可恢复）",
            "dns": "刷新缓存（不占磁盘）",
        }.get(self.mode, self.mode)


@dataclass(slots=True)
class CleanupScan:
    categories: list[CleanupCategory]
    warnings: list[str] = field(default_factory=list)
    scanned_at: float = field(default_factory=time.time)


@dataclass(slots=True)
class CleanupReport:
    ok: bool
    message: str
    freed_bytes: int = 0
    affected_bytes: int = 0
    files_processed: int = 0
    errors: list[str] = field(default_factory=list)
    operation_ids: list[int] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    restore_point: tuple[bool, str] | None = None
    cancelled: bool = False


@dataclass
class _WalkStats:
    errors: int = 0
    truncated: bool = False
    cancelled: bool = False


def _is_under(path: str | Path, parent: str | Path) -> bool:
    try:
        child_norm = os.path.normcase(os.path.abspath(os.fspath(path)))
        parent_norm = os.path.normcase(os.path.abspath(os.fspath(parent)))
        return os.path.commonpath([child_norm, parent_norm]) == parent_norm
    except (ValueError, OSError):
        return False


class Cleaner:
    def __init__(self, database: Database) -> None:
        self.database = database
        self._last_scan: CleanupScan | None = None

    # ---------------------------------------------------------------- specs
    def _build_specs(self) -> list[CleanupCategory]:
        local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
        system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        user_temp = Path(tempfile.gettempdir())
        explorer = local / "Microsoft/Windows/Explorer"
        chrome = local / "Google/Chrome/User Data"
        edge = local / "Microsoft/Edge/User Data"
        browser_roots: list[str] = []
        for base in (chrome, edge):
            for relative in ("Default/Cache", "Default/Code Cache", "Default/GPUCache"):
                path = base / relative
                if path.is_dir():
                    browser_roots.append(str(path))
        return [
            CleanupCategory(
                key="user_temp",
                name="用户临时文件",
                mode="quarantine",
                risk="低",
                requires_admin=False,
                recoverable=True,
                default_selected=True,
                path_summary=str(user_temp),
                notes="当前用户的临时目录。文件会先移入隔离区，可在回滚中心还原。",
                roots=(str(user_temp),),
            ),
            CleanupCategory(
                key="thumbnails",
                name="缩略图缓存",
                mode="delete",
                risk="低",
                requires_admin=False,
                recoverable=False,
                default_selected=True,
                path_summary=str(explorer / "thumbcache_*.db"),
                notes="资源管理器会自动重建；正在被使用的缓存文件会被跳过。",
                roots=(str(explorer),),
                patterns=("thumbcache_*.db",),
            ),
            CleanupCategory(
                key="browser_cache",
                name="浏览器缓存（Chrome / Edge）",
                mode="quarantine",
                risk="中",
                requires_admin=False,
                recoverable=True,
                default_selected=False,
                path_summary="Chrome / Edge 默认配置文件的 Cache、Code Cache、GPUCache",
                notes="不清除 Cookie、密码、历史记录。建议先关闭浏览器；被占用文件会跳过。",
                roots=tuple(browser_roots),
            ),
            CleanupCategory(
                key="system_temp",
                name="系统临时文件",
                mode="delete",
                risk="中",
                requires_admin=True,
                recoverable=False,
                default_selected=False,
                path_summary=str(system_root / "Temp"),
                notes="系统级临时目录，部分文件可能被服务占用。永久删除，不可在本工具内还原。",
                roots=(str(system_root / "Temp"),),
            ),
            CleanupCategory(
                key="windows_update",
                name="Windows Update 缓存",
                mode="delete",
                risk="中",
                requires_admin=True,
                recoverable=False,
                default_selected=False,
                path_summary=str(system_root / "SoftwareDistribution/Download"),
                notes="仅删除已下载的更新安装包，不会卸载已安装更新；后续更新可能需要重新下载。",
                roots=(str(system_root / "SoftwareDistribution/Download"),),
            ),
            CleanupCategory(
                key="prefetch",
                name="Prefetch 预读文件",
                mode="delete",
                risk="高",
                requires_admin=True,
                recoverable=False,
                default_selected=False,
                path_summary=str(system_root / "Prefetch"),
                notes="删除后程序首次启动可能变慢，通常不建议常规清理。",
                roots=(str(system_root / "Prefetch"),),
            ),
            CleanupCategory(
                key="recycle_bin",
                name="回收站",
                mode="recycle_bin",
                risk="高",
                requires_admin=False,
                recoverable=False,
                default_selected=False,
                path_summary="当前用户所有驱动器的回收站",
                notes="清空后无法通过本工具或回收站恢复。",
            ),
            CleanupCategory(
                key="dns_cache",
                name="DNS 解析缓存",
                mode="dns",
                risk="低",
                requires_admin=True,
                recoverable=False,
                default_selected=False,
                path_summary="Windows DNS Client 缓存",
                notes="只刷新缓存，不释放磁盘空间；网络短暂重新解析域名。",
            ),
        ]

    # ----------------------------------------------------------------- scan
    def scan(self, cancel_event: threading.Event | None = None) -> CleanupScan:
        categories: list[CleanupCategory] = []
        warnings: list[str] = []
        for category in self._build_specs():
            if cancel_event is not None and cancel_event.is_set():
                warnings.append("扫描已取消。")
                break
            if category.mode == "recycle_bin":
                info = get_recycle_bin_info()
                if info is None:
                    warnings.append("无法读取回收站大小，可能没有权限或 Shell 查询失败。")
                else:
                    category.total_bytes, category.file_count = info
                categories.append(category)
                continue
            if category.mode == "dns":
                categories.append(category)
                continue
            stats = _WalkStats()
            for root in category.roots:
                if cancel_event is not None and cancel_event.is_set():
                    stats.cancelled = True
                    break
                if not os.path.exists(root):
                    continue
                for path in self._iter_files(root, category.patterns, stats, cancel_event):
                    try:
                        category.total_bytes += int(os.path.getsize(path))
                        category.file_count += 1
                    except OSError:
                        category.scan_errors += 1
                    if category.file_count >= MAX_SCAN_FILES:
                        stats.truncated = True
                        break
                if stats.truncated or stats.cancelled:
                    break
            category.scan_errors += stats.errors
            category.truncated = stats.truncated
            if stats.truncated:
                warnings.append(f"{category.name} 文件数达到扫描上限，结果可能不完整。")
            if stats.errors:
                warnings.append(f"{category.name} 有 {stats.errors} 个文件或目录无法读取。")
            categories.append(category)
        self._last_scan = CleanupScan(categories=categories, warnings=warnings)
        return self._last_scan

    def _iter_files(
        self,
        root: str,
        patterns: tuple[str, ...],
        stats: _WalkStats,
        cancel_event: threading.Event | None = None,
    ) -> Iterator[str]:
        if patterns:
            for pattern in patterns:
                try:
                    matches = list(Path(root).glob(pattern))
                except OSError:
                    stats.errors += 1
                    continue
                for path in matches:
                    if cancel_event is not None and cancel_event.is_set():
                        stats.cancelled = True
                        return
                    try:
                        if not path.is_file() or path.is_symlink():
                            continue
                        if self._is_reparse(path):
                            continue
                        if self._should_skip(path):
                            continue
                        yield str(path)
                    except OSError:
                        stats.errors += 1
            return
        stack = [root]
        while stack:
            if cancel_event is not None and cancel_event.is_set():
                stats.cancelled = True
                return
            current = stack.pop()
            try:
                with os.scandir(current) as iterator:
                    entries = list(iterator)
            except OSError:
                stats.errors += 1
                continue
            for entry in entries:
                if cancel_event is not None and cancel_event.is_set():
                    stats.cancelled = True
                    return
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if entry.is_symlink() or self._entry_is_reparse(entry):
                            continue
                        stack.append(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        if entry.is_symlink() or self._entry_is_reparse(entry):
                            continue
                        if self._should_skip(Path(entry.path)):
                            continue
                        yield entry.path
                except OSError:
                    stats.errors += 1
            if cancel_event is not None and cancel_event.is_set():
                stats.cancelled = True
                return

    @staticmethod
    def _entry_is_reparse(entry: os.DirEntry[str]) -> bool:
        try:
            attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
            return bool(attrs & REPARSE_POINT)
        except OSError:
            return True

    @staticmethod
    def _is_reparse(path: Path) -> bool:
        try:
            attrs = getattr(path.stat(follow_symlinks=False), "st_file_attributes", 0)
            return bool(attrs & REPARSE_POINT)
        except OSError:
            return True

    @staticmethod
    def _should_skip(path: Path) -> bool:
        return _is_under(path, QUARANTINE_DIR) or _is_under(path, DATA_DIR)

    # ---------------------------------------------------------------- clean
    def clean(
        self,
        category_keys: list[str],
        *,
        create_restore_point: bool = False,
        progress: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> CleanupReport:
        specs = {item.key: item for item in self._build_specs()}
        selected = [specs[key] for key in category_keys if key in specs]
        if not selected:
            return CleanupReport(False, "没有选择任何清理类别。")
        report = CleanupReport(ok=True, message="")

        def notify(message: str) -> None:
            if progress is not None:
                try:
                    progress(message)
                except Exception:
                    pass

        if create_restore_point:
            if cancel_event is not None and cancel_event.is_set():
                return CleanupReport(False, "操作已取消。", cancelled=True)
            notify("正在创建系统还原点…")
            ok, message = create_windows_restore_point(
                f"WinPulse cleanup {time.strftime('%Y-%m-%d %H:%M')}"
            )
            report.restore_point = (ok, message)
            if not ok:
                report.ok = False
                report.message = f"未执行清理：{message}"
                return report

        for category in selected:
            if cancel_event is not None and cancel_event.is_set():
                report.cancelled = True
                report.message = "清理已取消；已完成的部分已写入日志。"
                break
            notify(f"正在处理：{category.name}")
            try:
                if category.mode == "recycle_bin":
                    self._clean_recycle_bin(category, report)
                elif category.mode == "dns":
                    self._clean_dns(category, report)
                else:
                    self._clean_files(category, report, notify, cancel_event)
            except Exception as exc:
                report.ok = False
                report.errors.append(f"{category.name}：{exc}")
            report.categories.append(category.name)

        if not report.message:
            if report.cancelled:
                report.message = "清理已取消；已完成的部分已写入日志。"
            elif report.errors:
                report.message = "清理完成，但有部分文件被跳过或无法删除。"
            else:
                report.message = "清理完成。"
        if not report.ok and report.errors:
            report.message = "清理过程中出现错误，请查看操作日志。"
        return report

    def _clean_recycle_bin(self, category: CleanupCategory, report: CleanupReport) -> None:
        before = get_recycle_bin_info()
        before_bytes = before[0] if before else category.total_bytes
        ok, message = empty_recycle_bin()
        after = get_recycle_bin_info()
        after_bytes = after[0] if after else 0
        freed = max(0, before_bytes - after_bytes)
        report.freed_bytes += freed
        report.affected_bytes += max(0, before_bytes)
        report.files_processed += before[1] if before else 0
        status = "completed" if ok else "failed"
        operation_id = self.database.log_operation(
            "cleanup.recycle_bin",
            "回收站",
            details={
                "category": category.name,
                "files": before[1] if before else 0,
                "message": message,
            },
            size_bytes=before_bytes,
            freed_bytes=freed,
            recoverable=False,
            status=status,
            error=None if ok else message,
        )
        report.operation_ids.append(operation_id)
        if not ok:
            report.ok = False
            report.errors.append(message)

    def _clean_dns(self, category: CleanupCategory, report: CleanupReport) -> None:
        ok, message = flush_dns()
        status = "completed" if ok else "failed"
        operation_id = self.database.log_operation(
            "cleanup.dns",
            "DNS 解析缓存",
            details={"category": category.name, "message": message},
            size_bytes=0,
            freed_bytes=0,
            recoverable=False,
            status=status,
            error=None if ok else message,
        )
        report.operation_ids.append(operation_id)
        if not ok:
            report.ok = False
            report.errors.append(message)

    def _clean_files(
        self,
        category: CleanupCategory,
        report: CleanupReport,
        notify: Callable[[str], None],
        cancel_event: threading.Event | None,
    ) -> None:
        stats = _WalkStats()
        paths: list[str] = []
        for root in category.roots:
            if cancel_event is not None and cancel_event.is_set():
                stats.cancelled = True
                break
            if not os.path.exists(root):
                continue
            for path in self._iter_files(root, category.patterns, stats, cancel_event):
                paths.append(path)
                if len(paths) >= MAX_SCAN_FILES:
                    stats.truncated = True
                    break
            if stats.truncated or stats.cancelled:
                break
        if not paths:
            if stats.errors:
                report.ok = False
                report.errors.append(f"{category.name}：{stats.errors} 个路径无法读取。")
            return
        if category.mode == "quarantine":
            self._quarantine_files(category, paths, report, notify, cancel_event)
        else:
            self._delete_files(category, paths, report, notify, cancel_event)
        if stats.truncated:
            report.errors.append(f"{category.name} 达到文件数上限，部分文件未处理。")

    def _quarantine_files(
        self,
        category: CleanupCategory,
        paths: list[str],
        report: CleanupReport,
        notify: Callable[[str], None],
        cancel_event: threading.Event | None,
    ) -> None:
        run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
        run_dir = QUARANTINE_DIR / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        manifest = run_dir / "manifest.jsonl"
        moved_bytes = 0
        moved_count = 0
        errors: list[str] = []
        with manifest.open("w", encoding="utf-8") as handle:
            for index, path in enumerate(paths, start=1):
                if cancel_event is not None and cancel_event.is_set():
                    break
                if self._should_skip(Path(path)):
                    continue
                try:
                    size = int(os.path.getsize(path))
                except OSError:
                    continue
                name = Path(path).name[:120] or "file"
                destination = run_dir / f"{index:06d}_{name}"
                try:
                    shutil.move(path, destination)
                except (OSError, shutil.Error) as exc:
                    if len(errors) < 20:
                        errors.append(f"{path}: {exc}")
                    continue
                moved_bytes += size
                moved_count += 1
                handle.write(
                    json.dumps(
                        {
                            "original": os.path.abspath(path),
                            "stored": str(destination),
                            "size": size,
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
                if moved_count % 20 == 0:
                    handle.flush()
                    notify(f"{category.name}：已移动 {moved_count} 个文件")
        try:
            handle_size = manifest.stat().st_size
        except OSError:
            handle_size = 0
        if moved_count == 0:
            try:
                manifest.unlink(missing_ok=True)
                run_dir.rmdir()
            except OSError:
                pass
            if errors:
                report.ok = False
                report.errors.extend(errors)
                operation_id = self.database.log_operation(
                    "cleanup.quarantine",
                    category.path_summary,
                    details={"category": category.name, "errors": errors[:20]},
                    size_bytes=0,
                    freed_bytes=0,
                    recoverable=False,
                    status="failed",
                    error=errors[0] if errors else None,
                )
                report.operation_ids.append(operation_id)
            return
        report.affected_bytes += moved_bytes
        report.files_processed += moved_count
        report.errors.extend(errors)
        backup = {
            "kind": "quarantine",
            "run_dir": str(run_dir),
            "manifest": str(manifest),
            "category": category.key,
            "files": moved_count,
        }
        operation_id = self.database.log_operation(
            "cleanup.quarantine",
            category.path_summary,
            details={
                "category": category.name,
                "files": moved_count,
                "bytes_moved": moved_bytes,
                "manifest_bytes": handle_size,
                "errors": errors[:20],
                "note": "隔离区文件仍占用磁盘；可在回滚中心还原或彻底删除。",
            },
            backup=backup,
            size_bytes=moved_bytes,
            freed_bytes=0,
            recoverable=True,
        )
        report.operation_ids.append(operation_id)

    def _delete_files(
        self,
        category: CleanupCategory,
        paths: list[str],
        report: CleanupReport,
        notify: Callable[[str], None],
        cancel_event: threading.Event | None,
    ) -> None:
        freed = 0
        deleted = 0
        errors: list[str] = []
        for path in paths:
            if cancel_event is not None and cancel_event.is_set():
                break
            if self._should_skip(Path(path)):
                continue
            try:
                size = int(os.path.getsize(path))
            except OSError:
                size = 0
            ok, error = self._safe_unlink(path)
            if not ok:
                if len(errors) < 20:
                    errors.append(f"{path}: {error}")
                continue
            freed += size
            deleted += 1
            if deleted % 100 == 0:
                notify(f"{category.name}：已删除 {deleted} 个文件")
        if deleted == 0 and not errors:
            return
        if deleted == 0:
            report.ok = False
            report.errors.extend(errors)
            operation_id = self.database.log_operation(
                "cleanup.delete",
                category.path_summary,
                details={"category": category.name, "errors": errors[:20]},
                size_bytes=0,
                freed_bytes=0,
                recoverable=False,
                status="failed",
                error=errors[0] if errors else None,
            )
            report.operation_ids.append(operation_id)
            return
        report.freed_bytes += freed
        report.affected_bytes += freed
        report.files_processed += deleted
        report.errors.extend(errors)
        operation_id = self.database.log_operation(
            "cleanup.delete",
            category.path_summary,
            details={
                "category": category.name,
                "files": deleted,
                "bytes_freed": freed,
                "errors": errors[:20],
                "risk": category.risk,
            },
            size_bytes=freed,
            freed_bytes=freed,
            recoverable=False,
        )
        report.operation_ids.append(operation_id)

    @staticmethod
    def _safe_unlink(path: str) -> tuple[bool, str]:
        try:
            os.unlink(path)
            return True, ""
        except FileNotFoundError:
            return True, ""
        except PermissionError:
            try:
                os.chmod(path, stat.S_IWRITE)
                os.unlink(path)
                return True, ""
            except OSError as exc:
                return False, str(exc)
        except OSError as exc:
            return False, str(exc)

    # ------------------------------------------------------------- rollback
    def restore(self, backup: dict[str, Any] | None) -> ActionResult:
        if not isinstance(backup, dict) or backup.get("kind") != "quarantine":
            return ActionResult(False, "不是可还原的隔离区清理记录。")
        try:
            run_dir = Path(str(backup["run_dir"])).resolve()
            manifest = Path(str(backup["manifest"])).resolve()
        except (KeyError, OSError, ValueError) as exc:
            return ActionResult(False, f"隔离区信息不完整：{exc}")
        if not _is_under(run_dir, QUARANTINE_DIR) or not _is_under(manifest, run_dir):
            return ActionResult(False, "隔离区路径校验失败，已拒绝还原。")
        if not manifest.is_file():
            return ActionResult(False, "隔离区清单不存在，可能已被清除。")
        restored = 0
        conflicts = 0
        errors: list[str] = []
        try:
            lines = manifest.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            return ActionResult(False, f"读取隔离区清单失败：{exc}")
        for line in lines:
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                original = Path(str(entry["original"]))
                stored = Path(str(entry["stored"])).resolve()
                if not _is_under(stored, run_dir):
                    errors.append("清单包含非法路径，已跳过。")
                    continue
                if not stored.exists():
                    errors.append(f"隔离文件缺失：{stored.name}")
                    continue
                if original.exists():
                    conflicts += 1
                    continue
                original.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(stored), str(original))
                restored += 1
            except (OSError, ValueError, KeyError, shutil.Error) as exc:
                if len(errors) < 20:
                    errors.append(str(exc))
        if not errors and not conflicts:
            self._remove_empty_quarantine(run_dir)
        if errors:
            return ActionResult(
                False,
                f"已还原 {restored} 个文件，但有 {len(errors)} 个问题。",
                details={"restored": restored, "conflicts": conflicts, "errors": errors},
            )
        if conflicts:
            return ActionResult(
                False,
                f"已还原 {restored} 个文件；{conflicts} 个文件因原位置已存在而保留在隔离区。",
                details={"restored": restored, "conflicts": conflicts},
            )
        return ActionResult(True, f"已还原 {restored} 个文件。", details={"restored": restored})

    def purge_quarantine(self, backup: dict[str, Any] | None) -> ActionResult:
        if not isinstance(backup, dict) or backup.get("kind") != "quarantine":
            return ActionResult(False, "不是隔离区清理记录。")
        try:
            run_dir = Path(str(backup["run_dir"])).resolve()
        except (KeyError, OSError, ValueError) as exc:
            return ActionResult(False, f"隔离区信息不完整：{exc}")
        if not _is_under(run_dir, QUARANTINE_DIR) or not run_dir.is_dir():
            return ActionResult(False, "隔离区目录不存在或路径校验失败。")
        freed = 0
        files = 0
        errors: list[str] = []
        for root, dirs, names in os.walk(run_dir, topdown=False, followlinks=False):
            for name in names:
                path = Path(root) / name
                if path.is_symlink() or self._is_reparse(path):
                    try:
                        path.unlink()
                    except OSError:
                        pass
                    continue
                try:
                    size = path.stat().st_size
                    path.unlink()
                    freed += size
                    files += 1
                except OSError as exc:
                    if len(errors) < 20:
                        errors.append(f"{path}: {exc}")
            for name in dirs:
                try:
                    (Path(root) / name).rmdir()
                except OSError:
                    pass
        try:
            run_dir.rmdir()
        except OSError:
            pass
        operation_id = self.database.log_operation(
            "cleanup.purge_quarantine",
            str(run_dir),
            details={"files": files, "bytes_freed": freed, "errors": errors[:20]},
            size_bytes=freed,
            freed_bytes=freed,
            recoverable=False,
        )
        if errors:
            return ActionResult(
                False,
                f"已释放 {freed} 字节，但有 {len(errors)} 个文件无法删除。",
                operation_id,
                {"freed_bytes": freed, "files": files, "errors": errors},
            )
        return ActionResult(
            True,
            f"隔离区已彻底清除，释放 {freed} 字节。",
            operation_id,
            {"freed_bytes": freed, "files": files},
        )

    @staticmethod
    def _remove_empty_quarantine(run_dir: Path) -> None:
        try:
            remaining = [
                child for child in run_dir.iterdir() if child.name != "manifest.jsonl"
            ]
            if remaining:
                return
            (run_dir / "manifest.jsonl").unlink(missing_ok=True)
            run_dir.rmdir()
        except OSError:
            pass


__all__ = [
    "Cleaner",
    "CleanupCategory",
    "CleanupReport",
    "CleanupScan",
]
