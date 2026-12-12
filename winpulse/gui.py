"""Legacy CustomTkinter presentation layer (optional).

The default GUI is now :mod:`winpulse.qt_gui` (PyQt6 + pyqtgraph).  This module
is kept as a lightweight fallback/reference and is not imported by ``app.py``.
It requires ``pip install -r requirements-legacy.txt``.
"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
import traceback
from collections import deque
from collections.abc import Callable
from tkinter import filedialog, messagebox, ttk
from typing import Any

import customtkinter as ctk

from .config import DATA_DIR

# Keep matplotlib's cache out of a possibly unwritable %LOCALAPPDATA% tree.
os.environ.setdefault("MPLCONFIGDIR", str(DATA_DIR / "matplotlib"))

import matplotlib

matplotlib.use("TkAgg")
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402

from .cleaner import Cleaner, CleanupCategory, CleanupReport, CleanupScan
from .config import (
    APP_TITLE,
    APP_VERSION,
    AppConfig,
    DATA_DIR_SOURCE,
    DB_PATH,
    LOG_DIR,
    app_entry_path,
    ensure_data_dirs,
)
from .formatting import format_bytes, format_percent, format_timestamp, shorten_path
from .logger import Database, HistoryRecorder
from .memory_advisor import (
    MemoryAdvisor,
    MemoryOptimizer,
    MemoryTrimReport,
    ProcessPriorityManager,
)
from .models import ActionResult, MetricSnapshot, ProcessInfo, StartupItem
from .monitor import MonitorService, ProcessCpuTracker
from .startup_manager import StartupManager, StartupScanResult
from .windows_ops import IS_WINDOWS, is_admin, relaunch_as_admin

ACTION_LABELS = {
    "startup.disable": "禁用启动项",
    "startup.enable": "启用启动项",
    "cleanup.quarantine": "移至隔离区",
    "cleanup.delete": "永久删除缓存",
    "cleanup.recycle_bin": "清空回收站",
    "cleanup.dns": "刷新 DNS 缓存",
    "cleanup.purge_quarantine": "彻底删除隔离区",
    "memory.trim_working_sets": "压缩工作集",
    "process.lower_priority": "降低进程优先级",
}


def action_label(action: str) -> str:
    return ACTION_LABELS.get(action, action)


def _tree_style() -> None:
    style = ttk.Style()
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure(
        "WinPulse.Treeview",
        background="#181818",
        fieldbackground="#181818",
        foreground="#d8d8d8",
        borderwidth=0,
        rowheight=25,
        font=("Segoe UI", 9),
    )
    style.configure(
        "WinPulse.Treeview.Heading",
        background="#242424",
        foreground="#eaeaea",
        relief="flat",
        padding=(6, 4),
        font=("Segoe UI", 9, "bold"),
    )
    style.map(
        "WinPulse.Treeview",
        background=[("selected", "#1f6aa5")],
        foreground=[("selected", "#ffffff")],
    )
    style.map(
        "WinPulse.Treeview.Heading",
        background=[("active", "#303030")],
    )


class MetricCard(ctk.CTkFrame):
    def __init__(self, master: Any, title: str, color: str = "#e8e8e8") -> None:
        super().__init__(master, fg_color="#1a1a1a", corner_radius=8)
        self._current_color = color
        self.grid_columnconfigure(0, weight=1)
        self.title_label = ctk.CTkLabel(
            self,
            text=title,
            text_color="#9c9c9c",
            font=ctk.CTkFont(size=11),
            anchor="w",
        )
        self.title_label.grid(row=0, column=0, sticky="ew", padx=12, pady=(9, 0))
        self.value_label = ctk.CTkLabel(
            self,
            text="—",
            text_color=color,
            font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"),
            anchor="w",
        )
        self.value_label.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 0))
        self.sub_label = ctk.CTkLabel(
            self,
            text="",
            text_color="#7d7d7d",
            font=ctk.CTkFont(size=10),
            anchor="w",
        )
        self.sub_label.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 8))

    def update(self, value: str, sub: str, color: str | None = None) -> None:
        if self.value_label.cget("text") != value:
            self.value_label.configure(text=value)
        if self.sub_label.cget("text") != sub:
            self.sub_label.configure(text=sub)
        if color and color != self._current_color:
            self.value_label.configure(text_color=color)
            self._current_color = color


class DashboardTab(ctk.CTkFrame):
    def __init__(self, master: Any, app: "WinPulseApp") -> None:
        super().__init__(master, fg_color="transparent")
        self.app = app
        self._processes: list[ProcessInfo] = []
        self._by_pid: dict[int, ProcessInfo] = {}
        self._hot_pids: frozenset[int] = frozenset()
        self._last_process_ts = 0.0
        self._last_disk_ts = 0.0
        self._sort_column = "cpu"
        self._sort_reverse = True
        self._cpu_history: deque[float] = deque(maxlen=60)
        self._mem_history: deque[float] = deque(maxlen=60)
        self._commit_history: deque[float | None] = deque(maxlen=60)
        self._read_history: deque[float] = deque(maxlen=60)
        self._write_history: deque[float] = deque(maxlen=60)
        self._last_per_cpu: list[float] = []
        self._core_bars: list[Any] = []
        self._last_chart_draw = 0.0
        self._chart_interval = 2.0
        self._scroll_hold_until = 0.0
        self._render_after_id: str | None = None
        self._build()

    # ------------------------------------------------------------------ ui
    def _build(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=3)
        self.grid_rowconfigure(3, weight=2)

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=4, pady=(2, 4))
        top.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            top,
            text="实时概览",
            font=ctk.CTkFont(size=16, weight="bold"),
            anchor="w",
        ).grid(row=0, column=0, sticky="w")
        self.memory_button = ctk.CTkButton(
            top,
            text="执行内存清理…",
            width=132,
            height=28,
            fg_color="#285a7a",
            hover_color="#326f96",
            command=self.app.trim_memory,
        )
        self.memory_button.grid(row=0, column=1, sticky="e")

        stats = ctk.CTkFrame(self, fg_color="transparent")
        stats.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        for column in range(5):
            stats.grid_columnconfigure(column, weight=1)
        self.cpu_card = MetricCard(stats, "CPU 总使用率", "#4cc9f0")
        self.mem_card = MetricCard(stats, "物理内存", "#80ed99")
        self.commit_card = MetricCard(stats, "提交内存", "#b8b8ff")
        self.disk_card = MetricCard(stats, "磁盘 I/O", "#ffd166")
        self.free_card = MetricCard(stats, "系统盘剩余", "#f4a261")
        for index, card in enumerate(
            (self.cpu_card, self.mem_card, self.commit_card, self.disk_card, self.free_card)
        ):
            card.grid(
                row=0,
                column=index,
                sticky="nsew",
                padx=(0 if index == 0 else 4, 0 if index == 4 else 4),
            )

        chart_frame = ctk.CTkFrame(self, fg_color="#181818", corner_radius=8)
        chart_frame.grid(row=2, column=0, sticky="nsew", pady=(0, 6))
        chart_frame.grid_rowconfigure(0, weight=1)
        chart_frame.grid_columnconfigure(0, weight=1)
        self.figure = Figure(figsize=(12, 3.2), dpi=100)
        self.figure.patch.set_facecolor("#181818")
        grid = self.figure.add_gridspec(2, 2, hspace=0.62, wspace=0.22)
        self.ax_cpu = self.figure.add_subplot(grid[0, 0])
        self.ax_cores = self.figure.add_subplot(grid[0, 1])
        self.ax_mem = self.figure.add_subplot(grid[1, 0])
        self.ax_disk = self.figure.add_subplot(grid[1, 1])
        self._style_axes()
        self.cpu_line, = self.ax_cpu.plot([], [], color="#4cc9f0", lw=1.7)
        self.mem_line, = self.ax_mem.plot([], [], color="#80ed99", lw=1.5, label="Physical")
        self.commit_line, = self.ax_mem.plot(
            [], [], color="#b8b8ff", lw=1.2, label="Commit"
        )
        self.read_line, = self.ax_disk.plot([], [], color="#ffd166", lw=1.4, label="Read")
        self.write_line, = self.ax_disk.plot(
            [], [], color="#f4a261", lw=1.4, label="Write"
        )
        self.ax_mem.legend(
            loc="upper left",
            fontsize=6,
            frameon=False,
            labelcolor="#b8b8b8",
        )
        self.ax_disk.legend(
            loc="upper left",
            fontsize=6,
            frameon=False,
            labelcolor="#b8b8b8",
        )
        self.canvas = FigureCanvasTkAgg(self.figure, master=chart_frame)
        canvas_widget = self.canvas.get_tk_widget()
        canvas_widget.configure(bg="#181818", highlightthickness=0)
        canvas_widget.grid(row=0, column=0, sticky="nsew", padx=2, pady=2)
        self.figure.subplots_adjust(left=0.065, right=0.985, top=0.88, bottom=0.14)

        process_frame = ctk.CTkFrame(self, fg_color="#181818", corner_radius=8)
        process_frame.grid(row=3, column=0, sticky="nsew")
        process_frame.grid_columnconfigure(0, weight=1)
        process_frame.grid_rowconfigure(1, weight=1)
        header = ctk.CTkFrame(process_frame, fg_color="transparent")
        header.grid(row=0, column=0, columnspan=2, sticky="ew", padx=8, pady=(6, 2))
        header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            header,
            text="进程（点击表头排序；右击非系统进程可调整优先级）",
            text_color="#a8a8a8",
            font=ctk.CTkFont(size=11),
            anchor="w",
        ).grid(row=0, column=0, sticky="w")
        self.process_count = ctk.CTkLabel(
            header,
            text="0 个进程",
            text_color="#777777",
            font=ctk.CTkFont(size=10),
            anchor="e",
        )
        self.process_count.grid(row=0, column=1, sticky="e")

        columns = ("pid", "name", "cpu", "mem", "path")
        self.tree = ttk.Treeview(
            process_frame,
            columns=columns,
            show="headings",
            style="WinPulse.Treeview",
            selectmode="browse",
        )
        headings = {
            "pid": "PID",
            "name": "名称",
            "cpu": "CPU%（占全部核心）",
            "mem": "内存%",
            "path": "路径",
        }
        widths = {"pid": 62, "name": 170, "cpu": 120, "mem": 75, "path": 620}
        for column in columns:
            self.tree.heading(
                column,
                text=headings[column],
                command=lambda c=column: self._sort_by(c),
            )
            self.tree.column(
                column,
                width=widths[column],
                minwidth=40,
                anchor="e" if column in ("pid", "cpu", "mem") else "w",
                stretch=column in ("name", "path"),
            )
        self.tree.tag_configure("system", foreground="#8b8b8b")
        self.tree.tag_configure("hot", foreground="#ffb74d")
        y_scroll = ttk.Scrollbar(process_frame, orient="vertical", command=self.tree.yview)
        x_scroll = ttk.Scrollbar(process_frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=y_scroll.set, xscrollcommand=x_scroll.set)
        self.tree.grid(row=1, column=0, sticky="nsew", padx=(8, 0), pady=(0, 4))
        y_scroll.grid(row=1, column=1, sticky="ns", pady=(0, 4))
        x_scroll.grid(row=2, column=0, sticky="ew", padx=(8, 0), pady=(0, 4))
        self.tree.bind("<Button-3>", self._on_context)
        self.tree.bind("<MouseWheel>", self._on_tree_scroll, add="+")
        self.menu = tk.Menu(self, tearoff=0)
        self._refresh_headings()

    def _style_axes(self) -> None:
        for axis in (self.ax_cpu, self.ax_cores, self.ax_mem, self.ax_disk):
            axis.set_facecolor("#181818")
            axis.tick_params(colors="#9a9a9a", labelsize=7, length=2)
            for spine in axis.spines.values():
                spine.set_color("#333333")
            axis.grid(color="#333333", alpha=0.35, linewidth=0.5)
        self.ax_cpu.set_title("CPU total (%)", color="#c9c9c9", fontsize=8, loc="left")
        self.ax_cores.set_title("CPU per core (%)", color="#c9c9c9", fontsize=8, loc="left")
        self.ax_mem.set_title("Memory (%)", color="#c9c9c9", fontsize=8, loc="left")
        self.ax_disk.set_title("Disk I/O", color="#c9c9c9", fontsize=8, loc="left")
        self.ax_cpu.set_ylim(0, 100)
        self.ax_cores.set_ylim(0, 100)
        self.ax_mem.set_ylim(0, 100)
        self.ax_cpu.set_xlim(0, 59)
        self.ax_mem.set_xlim(0, 59)
        self.ax_disk.set_xlim(0, 59)
        self.ax_cpu.set_xticks([])
        self.ax_mem.set_xticks([])
        self.ax_disk.set_xticks([])
        self.ax_disk.yaxis.set_major_formatter(
            FuncFormatter(lambda value, _pos: f"{value / 1024 / 1024:.1f}")
        )
        self.ax_disk.set_ylabel("MB/s", color="#8f8f8f", fontsize=7)

    # -------------------------------------------------------------- updates
    def update_snapshot(
        self,
        snapshot: MetricSnapshot,
        hot_pids: frozenset[int],
        *,
        force: bool = False,
    ) -> None:
        self._update_cards(snapshot)
        self._append_chart_data(snapshot)
        if snapshot.process_updated_at != self._last_process_ts:
            self._last_process_ts = snapshot.process_updated_at
            self._processes = list(snapshot.processes)
            self._by_pid = {process.pid: process for process in self._processes}
            self._hot_pids = hot_pids
            self._render_processes()
        elif hot_pids != self._hot_pids:
            self._hot_pids = hot_pids
            self._render_processes()

        now = time.monotonic()
        if (
            force or now - self._last_chart_draw >= self._chart_interval
        ) and (force or now >= self._scroll_hold_until):
            self._draw_charts()
            self._last_chart_draw = now

    def _update_cards(self, snapshot: MetricSnapshot) -> None:
        cpu_color = "#ff6b6b" if snapshot.cpu_percent >= 90 else "#ffb74d" if snapshot.cpu_percent >= 75 else "#4cc9f0"
        self.cpu_card.update(
            format_percent(snapshot.cpu_percent),
            f"{len(snapshot.per_cpu)} 个逻辑核心 · 1 秒采样",
            cpu_color,
        )
        mem_color = "#ff6b6b" if snapshot.memory_percent >= 90 else "#ffb74d" if snapshot.memory_percent >= 75 else "#80ed99"
        self.mem_card.update(
            format_percent(snapshot.memory_percent),
            f"{format_bytes(snapshot.memory_used)} / {format_bytes(snapshot.memory_total)}",
            mem_color,
        )
        if snapshot.commit_percent is None:
            self.commit_card.update("N/A", "当前系统不支持提交内存查询")
        else:
            self.commit_card.update(
                format_percent(snapshot.commit_percent),
                f"{format_bytes(snapshot.commit_used)} / {format_bytes(snapshot.commit_limit)}",
            )
        self.disk_card.update(
            f"R {format_bytes(snapshot.disk_read_bps, per_second=True)}",
            f"W {format_bytes(snapshot.disk_write_bps, per_second=True)} · 5 秒区间",
        )
        disk = self._system_disk(snapshot)
        if disk is None:
            self.free_card.update("N/A", "没有可用的固定磁盘信息")
        else:
            self.free_card.update(
                format_bytes(disk.free),
                f"{disk.mountpoint} · 已用 {disk.percent:.0f}% / {format_bytes(disk.total)}",
            )

    @staticmethod
    def _system_disk(snapshot: MetricSnapshot) -> Any:
        drive = (os.environ.get("SystemDrive") or "C:").lower().rstrip("\\")
        for disk in snapshot.disks:
            if disk.mountpoint.lower().rstrip("\\") == drive:
                return disk
        return snapshot.disks[0] if snapshot.disks else None

    def _append_chart_data(self, snapshot: MetricSnapshot) -> None:
        self._cpu_history.append(snapshot.cpu_percent)
        self._mem_history.append(snapshot.memory_percent)
        self._commit_history.append(snapshot.commit_percent)
        if snapshot.disk_updated_at != self._last_disk_ts:
            self._last_disk_ts = snapshot.disk_updated_at
            self._read_history.append(snapshot.disk_read_bps)
            self._write_history.append(snapshot.disk_write_bps)
        self._last_per_cpu = list(snapshot.per_cpu)

    def _draw_charts(self) -> None:
        self.cpu_line.set_data(range(len(self._cpu_history)), list(self._cpu_history))
        self.mem_line.set_data(range(len(self._mem_history)), list(self._mem_history))
        commit_values = [
            float("nan") if value is None else value for value in self._commit_history
        ]
        self.commit_line.set_data(range(len(commit_values)), commit_values)
        self.read_line.set_data(range(len(self._read_history)), list(self._read_history))
        self.write_line.set_data(range(len(self._write_history)), list(self._write_history))
        self._update_cores(self._last_per_cpu)
        max_rate = max(
            max(self._read_history, default=0),
            max(self._write_history, default=0),
            1.0,
        )
        self.ax_disk.set_ylim(0, max_rate * 1.15)
        self.canvas.draw_idle()

    def _update_cores(self, values: list[float]) -> None:
        values = values or [0.0]
        if len(values) != len(self._core_bars):
            for bar in self._core_bars:
                try:
                    bar.remove()
                except Exception:
                    pass
            colors = [
                "#ff6b6b" if value >= 90 else "#ffb74d" if value >= 75 else "#4cc9f0"
                for value in values
            ]
            self._core_bars = list(
                self.ax_cores.bar(range(len(values)), values, color=colors, width=0.72)
            )
            self.ax_cores.set_xticks(range(len(values)))
            labels = [f"C{index}" for index in range(len(values))]
            if len(values) > 20:
                labels = [label if index % 2 == 0 else "" for index, label in enumerate(labels)]
            self.ax_cores.set_xticklabels(labels, fontsize=5, color="#9a9a9a")
        else:
            for bar, value in zip(self._core_bars, values):
                bar.set_height(value)
                bar.set_color(
                    "#ff6b6b" if value >= 90 else "#ffb74d" if value >= 75 else "#4cc9f0"
                )

    # -------------------------------------------------------------- process
    def _sort_by(self, column: str) -> None:
        if self._sort_column == column:
            self._sort_reverse = not self._sort_reverse
        else:
            self._sort_column = column
            self._sort_reverse = column in ("cpu", "mem")
        self._refresh_headings()
        self._scroll_hold_until = 0.0
        self._render_processes(force=True)

    def _refresh_headings(self) -> None:
        labels = {
            "pid": "PID",
            "name": "名称",
            "cpu": "CPU%（占全部核心）",
            "mem": "内存%",
            "path": "路径",
        }
        for column, label in labels.items():
            marker = ""
            if column == self._sort_column:
                marker = " ▼" if self._sort_reverse else " ▲"
            self.tree.heading(column, text=label + marker)

    def _on_tree_scroll(self, _event: tk.Event | None = None) -> None:
        # Native scrolling continues; defer the next data-driven table refresh
        # so a background sample cannot yank the view while the user is reading.
        self._scroll_hold_until = time.monotonic() + 1.2
        self._schedule_process_render()

    def _schedule_process_render(self) -> None:
        if self._render_after_id is not None:
            return
        delay = max(50, int((self._scroll_hold_until - time.monotonic()) * 1000))
        self._render_after_id = self.after(delay, self._run_scheduled_render)

    def _run_scheduled_render(self) -> None:
        self._render_after_id = None
        self._render_processes()

    def _render_processes(self, *, force: bool = False) -> None:
        if not hasattr(self, "tree"):
            return
        if not force and time.monotonic() < self._scroll_hold_until:
            self._schedule_process_render()
            return
        selected = self.tree.selection()
        selected_pid = selected[0] if selected else None
        column = self._sort_column

        def key(process: ProcessInfo) -> Any:
            if column == "pid":
                return process.pid
            if column == "name":
                return process.name.casefold()
            if column == "cpu":
                return process.cpu_percent
            if column == "mem":
                return process.memory_percent
            return process.exe.casefold()

        ordered = sorted(self._processes, key=key, reverse=self._sort_reverse)
        limit = self.app.config.max_process_rows
        desired: list[str] = []
        desired_set: set[str] = set()
        for process in ordered[:limit]:
            iid = str(process.pid)
            desired.append(iid)
            desired_set.add(iid)
            tags: tuple[str, ...] = ()
            if process.pid in self._hot_pids:
                tags = ("hot",)
            elif process.is_system:
                tags = ("system",)
            values = (
                process.pid,
                process.name,
                f"{process.cpu_percent:.1f}",
                f"{process.memory_percent:.1f}",
                process.exe or "—",
            )
            if self.tree.exists(iid):
                self.tree.item(iid, values=values, tags=tags)
            else:
                self.tree.insert("", "end", iid=iid, values=values, tags=tags)
        for iid in self.tree.get_children():
            if iid not in desired_set:
                self.tree.delete(iid)
        for index, iid in enumerate(desired):
            if self.tree.index(iid) != index:
                self.tree.move(iid, "", index)
        count_text = f"{len(ordered)} 个进程 · 显示 {min(len(ordered), limit)} 个"
        if self.process_count.cget("text") != count_text:
            self.process_count.configure(text=count_text)
        if selected_pid and self.tree.exists(selected_pid):
            self.tree.selection_set(selected_pid)

    def _on_context(self, event: tk.Event) -> None:
        row = self.tree.identify_row(event.y)
        if not row:
            return
        self.tree.selection_set(row)
        process = self._by_pid.get(int(row))
        if process is None:
            return
        self.menu.delete(0, "end")
        if process.is_system:
            self.menu.add_command(label="系统进程：不允许调整优先级", state="disabled")
        else:
            hot = "（持续高 CPU）" if process.pid in self._hot_pids else ""
            self.menu.add_command(
                label=f"降低优先级{hot}…",
                command=self._lower_selected_priority,
            )
        self.menu.add_separator()
        self.menu.add_command(
            label="复制 PID",
            command=lambda: self._copy_text(str(process.pid)),
        )
        self.menu.add_command(
            label="复制路径",
            command=lambda: self._copy_text(process.exe or ""),
        )
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def _copy_text(self, text: str) -> None:
        if not text:
            return
        self.clipboard_clear()
        self.clipboard_append(text)

    def _lower_selected_priority(self) -> None:
        selected = self.tree.selection()
        if not selected:
            return
        process = self._by_pid.get(int(selected[0]))
        if process is None:
            return
        if process.is_system:
            messagebox.showinfo("受保护", "系统进程不允许调整优先级。")
            return
        text = (
            f"将把 PID {process.pid}（{process.name}）的优先级降为“低于正常”。\n\n"
            "影响：系统繁忙时该进程会更晚获得 CPU，可能变慢；不会终止进程。\n"
            "可在“回滚中心”恢复原优先级。\n\n继续？"
        )
        if not messagebox.askyesno("确认降低优先级", text):
            return
        self.app.run_background(
            lambda: self.app.priority_manager.lower(process.pid, process.name),
            self._on_priority_done,
            status_message="正在调整进程优先级…",
        )

    def _on_priority_done(self, result: ActionResult) -> None:
        if result.ok:
            messagebox.showinfo("完成", result.message)
        else:
            messagebox.showwarning("未能修改", result.message)
        self.app.refresh_operations()


class StartupTab(ctk.CTkFrame):
    def __init__(self, master: Any, app: "WinPulseApp") -> None:
        super().__init__(master, fg_color="transparent")
        self.app = app
        self.items: dict[str, StartupItem] = {}
        self._scan_result: StartupScanResult | None = None
        self._build()

    def _build(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=4, pady=(2, 4))
        top.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            top,
            text="启动项管理",
            font=ctk.CTkFont(size=16, weight="bold"),
            anchor="w",
        ).grid(row=0, column=0, sticky="w")
        self.scan_button = ctk.CTkButton(
            top,
            text="扫描启动项",
            width=112,
            command=self.scan,
        )
        self.scan_button.grid(row=0, column=1, padx=(0, 6))
        self.toggle_button = ctk.CTkButton(
            top,
            text="启用 / 禁用选中",
            width=130,
            state="disabled",
            command=self.toggle_selected,
        )
        self.toggle_button.grid(row=0, column=2)
        self.summary = ctk.CTkLabel(
            self,
            text="尚未扫描。计划任务枚举可能需要几秒钟。",
            text_color="#9a9a9a",
            anchor="w",
            font=ctk.CTkFont(size=11),
        )
        self.summary.grid(row=1, column=0, sticky="ew", padx=6, pady=(0, 4))

        tree_frame = ctk.CTkFrame(self, fg_color="#181818", corner_radius=8)
        tree_frame.grid(row=2, column=0, sticky="nsew")
        tree_frame.grid_columnconfigure(0, weight=1)
        tree_frame.grid_rowconfigure(0, weight=1)
        columns = ("name", "source", "publisher", "enabled", "protected", "recommend", "command")
        self.tree = ttk.Treeview(
            tree_frame,
            columns=columns,
            show="headings",
            style="WinPulse.Treeview",
            selectmode="browse",
        )
        headings = {
            "name": "名称",
            "source": "来源",
            "publisher": "发布者",
            "enabled": "状态",
            "protected": "保护",
            "recommend": "建议",
            "command": "命令 / 路径",
        }
        widths = {
            "name": 180,
            "source": 180,
            "publisher": 145,
            "enabled": 62,
            "protected": 90,
            "recommend": 85,
            "command": 580,
        }
        for column in columns:
            self.tree.heading(column, text=headings[column])
            self.tree.column(
                column,
                width=widths[column],
                minwidth=50,
                anchor="w",
                stretch=column in ("name", "command"),
            )
        self.tree.tag_configure("protected", foreground="#8b8b8b")
        self.tree.tag_configure("disabled", foreground="#8b8b8b")
        self.tree.tag_configure("recommend", foreground="#ffb74d")
        y_scroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        x_scroll = ttk.Scrollbar(tree_frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=y_scroll.set, xscrollcommand=x_scroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=(8, 0))
        y_scroll.grid(row=0, column=1, sticky="ns", pady=(8, 0))
        x_scroll.grid(row=1, column=0, sticky="ew", padx=(8, 0), pady=(0, 4))
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        detail_frame = ctk.CTkFrame(self, fg_color="#181818", corner_radius=8)
        detail_frame.grid(row=3, column=0, sticky="ew", pady=(6, 0))
        detail_frame.grid_columnconfigure(0, weight=1)
        self.detail = ctk.CTkLabel(
            detail_frame,
            text="选择一项查看详情。受保护项不会提供禁用操作。",
            text_color="#b0b0b0",
            justify="left",
            anchor="w",
            wraplength=900,
            font=ctk.CTkFont(size=11),
        )
        self.detail.grid(row=0, column=0, sticky="ew", padx=10, pady=8)
        self.warnings = ctk.CTkLabel(
            self,
            text="",
            text_color="#e0a84b",
            justify="left",
            anchor="w",
            wraplength=900,
            font=ctk.CTkFont(size=10),
        )
        self.warnings.grid(row=4, column=0, sticky="ew", padx=6, pady=(3, 0))

    # ---------------------------------------------------------------- scan
    def scan(self) -> None:
        if self.app.is_busy:
            messagebox.showinfo("请稍候", "已有后台任务正在执行。")
            return
        self.scan_button.configure(state="disabled")
        self.summary.configure(text="正在枚举注册表、启动文件夹和登录计划任务…")
        started = self.app.run_background(
            self.app.startup.scan,
            self._on_scan_done,
            on_error=self._on_scan_error,
            status_message="正在扫描启动项…",
        )
        if not started:
            self.scan_button.configure(state="normal")

    def _on_scan_error(self, error: Exception) -> None:
        self.scan_button.configure(state="normal")
        self.summary.configure(text="扫描失败。")
        messagebox.showerror("扫描启动项失败", str(error))

    def _on_scan_done(self, result: StartupScanResult) -> None:
        self.scan_button.configure(state="normal")
        self._scan_result = result
        self.items = {item.item_id: item for item in result.items}
        for row in self.tree.get_children():
            self.tree.delete(row)
        for item in result.items:
            tags: tuple[str, ...] = ()
            if item.protected:
                tags = ("protected",)
            elif item.recommended_disable:
                tags = ("recommend",)
            elif not item.enabled:
                tags = ("disabled",)
            self.tree.insert(
                "",
                "end",
                iid=item.item_id,
                values=(
                    item.name,
                    item.source,
                    item.publisher,
                    "启用" if item.enabled else "禁用",
                    "受保护" if item.protected else "可修改",
                    "建议禁用" if item.recommended_disable else "—",
                    shorten_path(item.command, 120),
                ),
                tags=tags,
            )
        protected = sum(1 for item in result.items if item.protected)
        recommended = sum(1 for item in result.items if item.recommended_disable)
        self.summary.configure(
            text=(
                f"共 {len(result.items)} 项 · 受保护 {protected} 项 · "
                f"建议关注 {recommended} 项。禁用不会删除原始条目。"
            )
        )
        if result.warnings:
            self.warnings.configure(text="；".join(result.warnings))
        else:
            self.warnings.configure(text="")
        self.toggle_button.configure(state="disabled")
        self.detail.configure(text="选择一项查看详情。")

    def _on_select(self, _event: tk.Event | None = None) -> None:
        selected = self.tree.selection()
        if not selected:
            self.toggle_button.configure(state="disabled")
            return
        item = self.items.get(selected[0])
        if item is None:
            return
        note = "受保护，禁止修改" if item.protected else "可修改"
        if item.requires_admin and not self.app.admin:
            note += "；可能需要管理员权限"
        extra = ""
        if item.recommended_disable:
            extra = f"\n建议：{item.recommendation_reason}"
        if item.protection_reason:
            extra += f"\n保护原因：{item.protection_reason}"
        self.detail.configure(
            text=(
                f"{item.name} · {item.source}\n"
                f"发布者：{item.publisher} · 状态：{'启用' if item.enabled else '禁用'} · {note}\n"
                f"目标：{item.target_path or '（无法解析）'}\n"
                f"命令：{item.command}{extra}"
            )
        )
        self.toggle_button.configure(
            state="disabled" if item.protected else "normal",
            text="禁用选中项" if item.enabled else "启用选中项",
        )

    # ------------------------------------------------------------- toggle
    def toggle_selected(self) -> None:
        selected = self.tree.selection()
        if not selected:
            return
        item = self.items.get(selected[0])
        if item is None:
            return
        if item.protected:
            messagebox.showinfo("受保护", f"该项不可修改：{item.protection_reason}")
            return
        if item.requires_admin and not self.app.admin:
            messagebox.showinfo(
                "需要管理员权限",
                "该操作可能需要管理员权限。请使用右上角“以管理员身份重启”后再试。",
            )
            return
        target = not item.enabled
        if item.kind == "scheduled_task":
            method = "通过任务计划程序修改该登录任务的状态。"
        else:
            method = "修改 StartupApproved 审批位，不删除原始条目。"
        text = (
            f"{'禁用' if not target else '启用'}“{item.name}”？\n\n"
            f"{method}\n"
            "操作会写入 SQLite 日志，并可在“回滚中心”恢复到修改前状态。"
        )
        if not messagebox.askyesno("确认修改启动项", text):
            return
        self.toggle_button.configure(state="disabled")
        self.app.run_background(
            lambda: self.app.startup.set_enabled(item, target),
            self._on_toggle_done,
            on_error=self._on_toggle_error,
            status_message="正在修改启动项…",
        )

    def _on_toggle_error(self, error: Exception) -> None:
        self.toggle_button.configure(state="normal")
        messagebox.showerror("修改启动项失败", str(error))

    def _on_toggle_done(self, result: ActionResult) -> None:
        if not result.ok:
            self.toggle_button.configure(state="normal")
            messagebox.showwarning("未能修改", result.message)
            return
        selected = self.tree.selection()
        if selected:
            item = self.items.get(selected[0])
            if item is not None and "enabled" in result.details:
                item.enabled = bool(result.details["enabled"])
                self.tree.item(
                    selected[0],
                    values=(
                        item.name,
                        item.source,
                        item.publisher,
                        "启用" if item.enabled else "禁用",
                        "受保护" if item.protected else "可修改",
                        "建议禁用" if item.recommended_disable else "—",
                        shorten_path(item.command, 120),
                    ),
                    tags=("disabled",) if not item.enabled else (("protected",) if item.protected else ()),
                )
        self._on_select()
        self.app.refresh_operations()
        messagebox.showinfo("完成", result.message)


class CleanupTab(ctk.CTkFrame):
    def __init__(self, master: Any, app: "WinPulseApp") -> None:
        super().__init__(master, fg_color="transparent")
        self.app = app
        self.scan_result: CleanupScan | None = None
        self.category_vars: dict[str, tk.BooleanVar] = {}
        self._build()

    def _build(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=4, pady=(2, 4))
        top.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            top,
            text="磁盘清理",
            font=ctk.CTkFont(size=16, weight="bold"),
            anchor="w",
        ).grid(row=0, column=0, sticky="w")
        self.scan_button = ctk.CTkButton(
            top, text="扫描", width=82, command=self.scan
        )
        self.scan_button.grid(row=0, column=1, padx=(0, 6))
        self.select_button = ctk.CTkButton(
            top,
            text="选择推荐项",
            width=104,
            fg_color="#333333",
            hover_color="#444444",
            command=self.select_recommended,
        )
        self.select_button.grid(row=0, column=2, padx=(0, 6))
        self.clean_button = ctk.CTkButton(
            top,
            text="清理选中项…",
            width=120,
            fg_color="#8a3b3b",
            hover_color="#a34a4a",
            command=self.execute_clean,
        )
        self.clean_button.grid(row=0, column=3)

        options = ctk.CTkFrame(self, fg_color="transparent")
        options.grid(row=1, column=0, sticky="ew", padx=6, pady=(0, 4))
        options.grid_columnconfigure(1, weight=1)
        self.restore_var = tk.BooleanVar(value=False)
        self.restore_check = ctk.CTkCheckBox(
            options,
            text="清理前尝试创建系统还原点（需管理员；失败会中止清理）",
            variable=self.restore_var,
            font=ctk.CTkFont(size=11),
        )
        self.restore_check.grid(row=0, column=0, sticky="w")
        self.selected_label = ctk.CTkLabel(
            options,
            text="尚未扫描",
            text_color="#9a9a9a",
            anchor="e",
            font=ctk.CTkFont(size=11),
        )
        self.selected_label.grid(row=0, column=1, sticky="e")

        self.progress_label = ctk.CTkLabel(
            self,
            text="",
            text_color="#8fb8d8",
            anchor="w",
            font=ctk.CTkFont(size=10),
        )
        self.progress_label.grid(row=2, column=0, sticky="ew", padx=6, pady=(0, 2))

        self.list_frame = ctk.CTkScrollableFrame(
            self, fg_color="#141414", corner_radius=8
        )
        self.list_frame.grid(row=3, column=0, sticky="nsew")
        self.list_frame.grid_columnconfigure(0, weight=1)
        self.empty = ctk.CTkLabel(
            self.list_frame,
            text="点击“扫描”读取各类缓存大小。扫描只读，不会删除任何文件。",
            text_color="#8f8f8f",
            font=ctk.CTkFont(size=12),
        )
        self.empty.grid(row=0, column=0, sticky="w", padx=14, pady=20)

    def set_progress(self, message: str) -> None:
        self.progress_label.configure(text=message)

    # ---------------------------------------------------------------- scan
    def scan(self) -> None:
        if self.app.is_busy:
            messagebox.showinfo("请稍候", "已有后台任务正在执行。")
            return
        self.scan_button.configure(state="disabled")
        self.clean_button.configure(state="disabled")
        self.progress_label.configure(text="正在扫描缓存目录…")
        started = self.app.run_background(
            lambda: self.app.cleaner.scan(cancel_event=self.app.cancel_event),
            self._on_scan_done,
            on_error=self._on_scan_error,
            status_message="正在扫描磁盘缓存…",
        )
        if not started:
            self.scan_button.configure(state="normal")
            self.clean_button.configure(state="normal")

    def _on_scan_error(self, error: Exception) -> None:
        self.scan_button.configure(state="normal")
        self.clean_button.configure(state="normal")
        self.progress_label.configure(text="扫描失败。")
        messagebox.showerror("扫描失败", str(error))

    def _on_scan_done(self, result: CleanupScan) -> None:
        self.scan_result = result
        self.scan_button.configure(state="normal")
        self.clean_button.configure(state="normal")
        self.progress_label.configure(
            text="；".join(result.warnings) if result.warnings else "扫描完成。"
        )
        for child in self.list_frame.winfo_children():
            child.destroy()
        self.category_vars.clear()
        self.list_frame.grid_columnconfigure(0, weight=1)
        for index, category in enumerate(result.categories):
            self._add_category_row(index, category)
        if not result.categories:
            ctk.CTkLabel(
                self.list_frame,
                text="没有找到可清理的类别。",
                text_color="#8f8f8f",
            ).grid(row=0, column=0, sticky="w", padx=14, pady=20)
        self._update_summary()

    def _add_category_row(self, index: int, category: CleanupCategory) -> None:
        row = ctk.CTkFrame(self.list_frame, fg_color="#1b1b1b", corner_radius=6)
        row.grid(row=index, column=0, sticky="ew", padx=4, pady=3)
        row.grid_columnconfigure(1, weight=1)
        variable = tk.BooleanVar(value=category.default_selected)
        self.category_vars[category.key] = variable
        check = ctk.CTkCheckBox(
            row,
            text="",
            width=24,
            variable=variable,
            command=self._update_summary,
        )
        check.grid(row=0, column=0, rowspan=2, padx=(10, 4), pady=9, sticky="n")
        ctk.CTkLabel(
            row,
            text=category.name,
            text_color="#e8e8e8",
            font=ctk.CTkFont(size=12, weight="bold"),
            anchor="w",
        ).grid(row=0, column=1, sticky="w", pady=(7, 0))
        notes = ctk.CTkLabel(
            row,
            text=category.notes,
            text_color="#8f8f8f",
            font=ctk.CTkFont(size=10),
            justify="left",
            anchor="w",
            wraplength=720,
        )
        notes.grid(row=1, column=1, sticky="w", pady=(0, 7))
        risk_color = {"低": "#4c9a6a", "中": "#b8862f", "高": "#b34b4b"}.get(
            category.risk, "#555555"
        )
        ctk.CTkLabel(
            row,
            text=f"风险 {category.risk}",
            fg_color=risk_color,
            corner_radius=4,
            text_color="#ffffff",
            font=ctk.CTkFont(size=10),
            width=62,
        ).grid(row=0, column=2, padx=6, pady=(8, 0), sticky="e")
        ctk.CTkLabel(
            row,
            text=format_bytes(category.total_bytes),
            text_color="#d6d6d6",
            font=ctk.CTkFont(size=12, weight="bold"),
            anchor="e",
        ).grid(row=1, column=2, padx=6, pady=(0, 7), sticky="e")
        mode_text = category.mode_label
        ctk.CTkLabel(
            row,
            text=f"{mode_text} · {category.file_count} 个文件",
            text_color="#8f8f8f",
            font=ctk.CTkFont(size=10),
            anchor="e",
            wraplength=300,
        ).grid(row=0, column=3, rowspan=2, padx=(4, 12), sticky="e")
        ctk.CTkLabel(
            row,
            text=shorten_path(category.path_summary, 100),
            text_color="#6f6f6f",
            font=ctk.CTkFont(size=9),
            anchor="w",
        ).grid(row=2, column=1, columnspan=3, sticky="w", pady=(0, 6))

    def select_recommended(self) -> None:
        if self.scan_result is None:
            return
        for category in self.scan_result.categories:
            variable = self.category_vars.get(category.key)
            if variable is not None:
                variable.set(category.default_selected)
        self._update_summary()

    def _selected_categories(self) -> list[CleanupCategory]:
        if self.scan_result is None:
            return []
        selected: list[CleanupCategory] = []
        for category in self.scan_result.categories:
            variable = self.category_vars.get(category.key)
            if variable is not None and variable.get():
                selected.append(category)
        return selected

    def _update_summary(self) -> None:
        selected = self._selected_categories()
        total = sum(category.total_bytes for category in selected)
        self.selected_label.configure(
            text=f"已选 {len(selected)} 项 · 预计处理 {format_bytes(total)}"
        )

    # --------------------------------------------------------------- clean
    def execute_clean(self) -> None:
        if self.scan_result is None:
            messagebox.showinfo("尚未扫描", "请先扫描磁盘缓存。")
            return
        selected = self._selected_categories()
        if not selected:
            messagebox.showinfo("未选择", "请至少选择一个清理类别。")
            return
        if self.app.is_busy:
            messagebox.showinfo("请稍候", "已有后台任务正在执行。")
            return
        if self.restore_var.get() and not self.app.admin:
            messagebox.showinfo(
                "需要管理员权限",
                "创建系统还原点需要管理员权限。请先以管理员身份重启，或取消该选项。",
            )
            return
        admin_categories = [category.name for category in selected if category.requires_admin]
        if admin_categories and not self.app.admin:
            text = (
                "以下类别通常需要管理员权限：\n"
                + "\n".join(f"· {name}" for name in admin_categories)
                + "\n\n仍要尝试吗？失败的文件会被跳过并写入日志。"
            )
            if not messagebox.askyesno("权限提示", text):
                return
        total = sum(category.total_bytes for category in selected)
        lines = [
            f"已选择 {len(selected)} 个类别，预计处理 {format_bytes(total)}：",
            "",
        ]
        for category in selected:
            lines.append(
                f"· {category.name}：{format_bytes(category.total_bytes)}，风险 {category.risk}，{category.mode_label}"
            )
        lines.extend(
            [
                "",
                "注意：",
                "· “移至隔离区”的文件仍占用磁盘，需在回滚中心彻底删除后才会释放空间；可在那里还原。",
                "· “永久删除”和“清空回收站”无法在本工具内恢复。",
                "· 被占用的文件会跳过；正在运行的浏览器可能锁定缓存。",
            ]
        )
        if self.restore_var.get():
            lines.append("· 将先尝试创建系统还原点；若失败，清理会中止。")
        if not messagebox.askyesno(
            "确认清理",
            "\n".join(lines) + "\n\n继续执行？",
            icon="warning",
        ):
            return
        keys = [category.key for category in selected]
        self.clean_button.configure(state="disabled")
        self.scan_button.configure(state="disabled")
        self.progress_label.configure(text="正在清理…")
        started = self.app.run_background(
            lambda: self.app.cleaner.clean(
                keys,
                create_restore_point=self.restore_var.get(),
                progress=lambda message: self.app.progress_queue.put(message),
                cancel_event=self.app.cancel_event,
            ),
            self._on_clean_done,
            on_error=self._on_clean_error,
            status_message="正在清理磁盘缓存…",
        )
        if not started:
            self.clean_button.configure(state="normal")
            self.scan_button.configure(state="normal")

    def _on_clean_error(self, error: Exception) -> None:
        self.clean_button.configure(state="normal")
        self.scan_button.configure(state="normal")
        self.progress_label.configure(text="清理失败。")
        messagebox.showerror("清理失败", str(error))

    def _on_clean_done(self, report: CleanupReport) -> None:
        self.clean_button.configure(state="normal")
        self.scan_button.configure(state="normal")
        self.app.refresh_operations()
        self.progress_label.configure(text=report.message)
        lines = [report.message, ""]
        if report.freed_bytes:
            lines.append(f"实际释放：{format_bytes(report.freed_bytes)}")
        if report.affected_bytes:
            lines.append(f"处理/隔离：{format_bytes(report.affected_bytes)}")
        if report.files_processed:
            lines.append(f"处理文件：{report.files_processed} 个")
        if report.restore_point is not None:
            ok, message = report.restore_point
            lines.append(f"系统还原点：{'成功' if ok else '失败'} · {message}")
        if report.errors:
            lines.append("")
            lines.append("问题（最多显示 8 条）：")
            lines.extend(f"· {error}" for error in report.errors[:8])
        if report.operation_ids:
            lines.append("")
            lines.append("已写入操作日志；可在回滚中心查看可还原项。")
        if report.cancelled:
            messagebox.showwarning("清理已取消", "\n".join(lines))
        elif report.ok:
            messagebox.showinfo("清理完成", "\n".join(lines))
        else:
            messagebox.showwarning("清理有错误", "\n".join(lines))


class RollbackTab(ctk.CTkFrame):
    def __init__(self, master: Any, app: "WinPulseApp") -> None:
        super().__init__(master, fg_color="transparent")
        self.app = app
        self.operations: dict[int, dict[str, Any]] = {}
        self._build()
        self.refresh()

    def _build(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=4, pady=(2, 4))
        top.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            top,
            text="回滚中心",
            font=ctk.CTkFont(size=16, weight="bold"),
            anchor="w",
        ).grid(row=0, column=0, sticky="w")
        self.refresh_button = ctk.CTkButton(
            top, text="刷新", width=72, fg_color="#333333", hover_color="#444444", command=self.refresh
        )
        self.refresh_button.grid(row=0, column=1, padx=(0, 6))
        self.purge_button = ctk.CTkButton(
            top,
            text="彻底删除隔离区",
            width=126,
            fg_color="#6e3a3a",
            hover_color="#874545",
            state="disabled",
            command=self.purge_selected,
        )
        self.purge_button.grid(row=0, column=2, padx=(0, 6))
        self.restore_button = ctk.CTkButton(
            top,
            text="还原选中",
            width=96,
            state="disabled",
            command=self.restore_selected,
        )
        self.restore_button.grid(row=0, column=3)
        self.info = ctk.CTkLabel(
            self,
            text="只显示仍可还原的操作。启动项可恢复审批位，隔离区文件可移回原位置。",
            text_color="#9a9a9a",
            anchor="w",
            font=ctk.CTkFont(size=11),
        )
        self.info.grid(row=1, column=0, sticky="ew", padx=6, pady=(0, 4))

        frame = ctk.CTkFrame(self, fg_color="#181818", corner_radius=8)
        frame.grid(row=2, column=0, sticky="nsew")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=1)
        columns = ("id", "time", "action", "target", "size", "status")
        self.tree = ttk.Treeview(
            frame,
            columns=columns,
            show="headings",
            style="WinPulse.Treeview",
            selectmode="browse",
        )
        headings = {
            "id": "ID",
            "time": "时间",
            "action": "操作",
            "target": "目标",
            "size": "大小",
            "status": "状态",
        }
        widths = {"id": 55, "time": 145, "action": 135, "target": 500, "size": 145, "status": 80}
        for column in columns:
            self.tree.heading(column, text=headings[column])
            self.tree.column(
                column,
                width=widths[column],
                minwidth=45,
                anchor="w",
                stretch=column == "target",
            )
        self.tree.tag_configure("quarantine", foreground="#8fd3ff")
        y_scroll = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=y_scroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=8)
        y_scroll.grid(row=0, column=1, sticky="ns", pady=8)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.detail = ctk.CTkLabel(
            self,
            text="选择一条可还原操作。",
            text_color="#a8a8a8",
            anchor="w",
            justify="left",
            wraplength=900,
            font=ctk.CTkFont(size=10),
        )
        self.detail.grid(row=3, column=0, sticky="ew", padx=6, pady=(4, 0))

    def refresh(self) -> None:
        if not hasattr(self, "tree"):
            return
        try:
            operations = self.app.db.list_operations(
                limit=500,
                reversible_only=True,
                include_rolled_back=False,
            )
        except Exception as exc:
            self.info.configure(text=f"读取日志失败：{exc}")
            return
        self.operations = {int(operation["id"]): operation for operation in operations}
        for row in self.tree.get_children():
            self.tree.delete(row)
        for operation in operations:
            tags = ("quarantine",) if operation["action"] == "cleanup.quarantine" else ()
            self.tree.insert(
                "",
                "end",
                iid=str(operation["id"]),
                values=(
                    operation["id"],
                    format_timestamp(operation["created_at"]),
                    action_label(operation["action"]),
                    shorten_path(str(operation["target"]), 85),
                    format_bytes(operation["size_bytes"]),
                    "可还原",
                ),
                tags=tags,
            )
        self.info.configure(
            text=(
                f"{len(operations)} 条可还原操作。启动项恢复审批位；隔离区文件移回原位置；"
                "进程优先级恢复到修改前。"
            )
        )
        self.restore_button.configure(state="disabled")
        self.purge_button.configure(state="disabled")
        self.detail.configure(text="选择一条可还原操作。")

    def _on_select(self, _event: tk.Event | None = None) -> None:
        selected = self.tree.selection()
        if not selected:
            self.restore_button.configure(state="disabled")
            self.purge_button.configure(state="disabled")
            return
        operation = self.operations.get(int(selected[0]))
        if operation is None:
            return
        quarantine = operation["action"] == "cleanup.quarantine"
        self.restore_button.configure(state="normal")
        self.purge_button.configure(state="normal" if quarantine else "disabled")
        detail = (
            f"{action_label(operation['action'])} · {operation['target']}\n"
            f"时间：{format_timestamp(operation['created_at'])} · "
            f"记录大小：{format_bytes(operation['size_bytes'])} · "
            f"状态：{operation['status']}\n"
            f"说明：{json.dumps(operation.get('details') or {}, ensure_ascii=False)[:900]}"
        )
        if quarantine:
            detail += "\n提示：还原后原位置若已存在同名文件，会保留在隔离区。"
        self.detail.configure(text=detail)

    def restore_selected(self) -> None:
        selected = self.tree.selection()
        if not selected:
            return
        operation = self.operations.get(int(selected[0]))
        if operation is None:
            return
        if not messagebox.askyesno(
            "确认还原",
            f"还原“{action_label(operation['action'])}”对“{operation['target']}”的修改？",
        ):
            return
        self.restore_button.configure(state="disabled")
        self.app.run_background(
            lambda: self.app.rollback_operation(operation),
            self._on_restore_done,
            on_error=self._on_restore_error,
            status_message="正在还原操作…",
        )

    def _on_restore_error(self, error: Exception) -> None:
        self.restore_button.configure(state="normal")
        messagebox.showerror("还原失败", str(error))

    def _on_restore_done(self, result: ActionResult) -> None:
        self.refresh()
        self.app.refresh_operations()
        if result.ok:
            messagebox.showinfo("还原完成", result.message)
        else:
            messagebox.showwarning("未能完全还原", result.message)

    def purge_selected(self) -> None:
        selected = self.tree.selection()
        if not selected:
            return
        operation = self.operations.get(int(selected[0]))
        if operation is None or operation["action"] != "cleanup.quarantine":
            return
        if not messagebox.askyesno(
            "彻底删除隔离区",
            "这会永久删除隔离区中的文件，释放磁盘空间，且无法再还原。\n\n确定继续？",
            icon="warning",
        ):
            return
        self.purge_button.configure(state="disabled")
        self.restore_button.configure(state="disabled")
        self.app.run_background(
            lambda: self.app.purge_quarantine_operation(operation),
            self._on_purge_done,
            on_error=self._on_purge_error,
            status_message="正在清除隔离区…",
        )

    def _on_purge_error(self, error: Exception) -> None:
        self.purge_button.configure(state="normal")
        messagebox.showerror("清除失败", str(error))

    def _on_purge_done(self, result: ActionResult) -> None:
        self.refresh()
        self.app.refresh_operations()
        if result.ok:
            freed = result.details.get("freed_bytes", 0)
            messagebox.showinfo("已清除", f"{result.message}\n释放：{format_bytes(freed)}")
        else:
            messagebox.showwarning("清除有错误", result.message)


class LogTab(ctk.CTkFrame):
    def __init__(self, master: Any, app: "WinPulseApp") -> None:
        super().__init__(master, fg_color="transparent")
        self.app = app
        self.operations: dict[int, dict[str, Any]] = {}
        self._build()
        self.refresh()

    def _build(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=3)
        self.grid_rowconfigure(4, weight=2)
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=4, pady=(2, 4))
        top.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            top,
            text="操作日志",
            font=ctk.CTkFont(size=16, weight="bold"),
            anchor="w",
        ).grid(row=0, column=0, sticky="w")
        self.refresh_button = ctk.CTkButton(
            top, text="刷新", width=72, fg_color="#333333", hover_color="#444444", command=self.refresh
        )
        self.refresh_button.grid(row=0, column=1, padx=(0, 6))
        self.export_csv = ctk.CTkButton(
            top, text="导出 CSV", width=92, command=lambda: self.export("csv")
        )
        self.export_csv.grid(row=0, column=2, padx=(0, 6))
        self.export_json = ctk.CTkButton(
            top, text="导出 JSON", width=98, fg_color="#333333", hover_color="#444444", command=lambda: self.export("json")
        )
        self.export_json.grid(row=0, column=3)
        self.info = ctk.CTkLabel(
            self,
            text="",
            text_color="#9a9a9a",
            anchor="w",
            font=ctk.CTkFont(size=11),
        )
        self.info.grid(row=1, column=0, sticky="ew", padx=6, pady=(0, 4))

        frame = ctk.CTkFrame(self, fg_color="#181818", corner_radius=8)
        frame.grid(row=2, column=0, sticky="nsew")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=1)
        columns = ("id", "time", "action", "target", "status", "size", "freed", "rollback")
        self.tree = ttk.Treeview(
            frame,
            columns=columns,
            show="headings",
            style="WinPulse.Treeview",
            selectmode="browse",
        )
        headings = {
            "id": "ID",
            "time": "时间",
            "action": "操作",
            "target": "目标",
            "status": "状态",
            "size": "处理",
            "freed": "释放",
            "rollback": "可回滚",
        }
        widths = {
            "id": 52,
            "time": 142,
            "action": 125,
            "target": 430,
            "status": 82,
            "size": 90,
            "freed": 90,
            "rollback": 68,
        }
        for column in columns:
            self.tree.heading(column, text=headings[column])
            self.tree.column(
                column,
                width=widths[column],
                minwidth=45,
                anchor="w",
                stretch=column == "target",
            )
        y_scroll = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=y_scroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=8)
        y_scroll.grid(row=0, column=1, sticky="ns", pady=8)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.details = ctk.CTkTextbox(
            self,
            fg_color="#171717",
            text_color="#c8c8c8",
            font=ctk.CTkFont(family="Consolas", size=10),
            corner_radius=8,
        )
        self.details.grid(row=4, column=0, sticky="nsew", pady=(6, 0))
        self.details.insert("1.0", "选择一条日志查看详情。")
        self.details.configure(state="disabled")

    def refresh(self) -> None:
        if not hasattr(self, "tree"):
            return
        try:
            operations = self.app.db.list_operations(limit=1000)
        except Exception as exc:
            self.info.configure(text=f"读取日志失败：{exc}")
            return
        self.operations = {int(operation["id"]): operation for operation in operations}
        for row in self.tree.get_children():
            self.tree.delete(row)
        for operation in operations:
            self.tree.insert(
                "",
                "end",
                iid=str(operation["id"]),
                values=(
                    operation["id"],
                    format_timestamp(operation["created_at"]),
                    action_label(operation["action"]),
                    shorten_path(str(operation["target"]), 80),
                    operation["status"],
                    format_bytes(operation["size_bytes"]),
                    format_bytes(operation["freed_bytes"]),
                    "是" if operation["recoverable"] else "否",
                ),
            )
        reversible = sum(1 for operation in operations if operation["recoverable"])
        self.info.configure(
            text=(
                f"共 {len(operations)} 条操作 · 可回滚 {reversible} 条 · "
                f"数据文件：{DB_PATH}"
            )
        )

    def _on_select(self, _event: tk.Event | None = None) -> None:
        selected = self.tree.selection()
        if not selected:
            return
        operation = self.operations.get(int(selected[0]))
        if operation is None:
            return
        payload = {
            "id": operation["id"],
            "created_at": operation["created_at"],
            "action": operation["action"],
            "target": operation["target"],
            "details": operation.get("details"),
            "backup": operation.get("backup"),
            "status": operation["status"],
            "error": operation.get("error"),
            "rolled_back": operation["rolled_back"],
            "rollback_note": operation.get("rollback_note"),
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self.details.insert("1.0", text)
        self.details.configure(state="disabled")

    def export(self, fmt: str) -> None:
        extension = ".csv" if fmt == "csv" else ".json"
        path = filedialog.asksaveasfilename(
            title="导出操作日志",
            defaultextension=extension,
            filetypes=[("CSV", "*.csv")] if fmt == "csv" else [("JSON", "*.json")],
            initialfile=f"winpulse-operations-{time.strftime('%Y%m%d-%H%M%S')}{extension}",
        )
        if not path:
            return
        self.app.run_background(
            lambda: self.app.db.export_operations(path, fmt),
            lambda count: messagebox.showinfo("导出完成", f"已导出 {count} 条日志到：\n{path}"),
            status_message="正在导出操作日志…",
        )


class SettingsDialog(ctk.CTkToplevel):
    def __init__(self, app: "WinPulseApp") -> None:
        super().__init__(app)
        self.app = app
        self.title("设置")
        self.geometry("500x500")
        self.resizable(False, False)
        self.transient(app)
        self.grab_set()
        self.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            self,
            text="监控与建议阈值",
            font=ctk.CTkFont(size=17, weight="bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=20, pady=(18, 8))
        fields = [
            ("内存建议阈值（%）", "memory_threshold_percent"),
            ("持续高于阈值的时间（秒）", "memory_sustain_seconds"),
            ("进程高 CPU 阈值（占全部核心 %）", "process_cpu_threshold"),
            ("进程连续采样次数", "process_cpu_samples"),
            ("历史采样间隔（秒）", "history_sample_seconds"),
            ("历史保留天数", "history_retention_days"),
            ("进程表最大显示行数", "max_process_rows"),
        ]
        self.vars: dict[str, tk.StringVar] = {}
        for row, (label, key) in enumerate(fields, start=1):
            ctk.CTkLabel(self, text=label, anchor="w").grid(
                row=row, column=0, sticky="w", padx=20, pady=7
            )
            variable = tk.StringVar(value=str(getattr(app.config, key)))
            self.vars[key] = variable
            ctk.CTkEntry(self, textvariable=variable, width=150).grid(
                row=row, column=1, sticky="e", padx=20, pady=7
            )
        ctk.CTkLabel(
            self,
            text=(
                "提示：内存建议只是提示，不会自动操作。\n"
                "历史采样间隔与保留天数在下次启动时完全生效。"
            ),
            text_color="#8f8f8f",
            justify="left",
            font=ctk.CTkFont(size=10),
        ).grid(row=8, column=0, columnspan=2, sticky="w", padx=20, pady=(8, 12))
        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.grid(row=9, column=0, columnspan=2, sticky="e", padx=20, pady=8)
        ctk.CTkButton(buttons, text="取消", width=90, fg_color="#333333", command=self.destroy).grid(
            row=0, column=0, padx=(0, 8)
        )
        ctk.CTkButton(buttons, text="保存", width=90, command=self.save).grid(row=0, column=1)

    def save(self) -> None:
        try:
            values = {
                "memory_threshold_percent": float(self.vars["memory_threshold_percent"].get()),
                "memory_sustain_seconds": float(self.vars["memory_sustain_seconds"].get()),
                "process_cpu_threshold": float(self.vars["process_cpu_threshold"].get()),
                "process_cpu_samples": int(self.vars["process_cpu_samples"].get()),
                "history_sample_seconds": int(self.vars["history_sample_seconds"].get()),
                "history_retention_days": int(self.vars["history_retention_days"].get()),
                "max_process_rows": int(self.vars["max_process_rows"].get()),
            }
            config = AppConfig(**values)
            config.validate()
            config.save()
        except (ValueError, TypeError) as exc:
            messagebox.showerror("无效设置", f"请输入有效数字：{exc}")
            return
        except OSError as exc:
            messagebox.showerror("保存失败", str(exc))
            return
        self.app.config = config
        self.app.advisor.set_threshold(
            config.memory_threshold_percent, config.memory_sustain_seconds
        )
        self.app.cpu_tracker.set_threshold(
            config.process_cpu_threshold, config.process_cpu_samples
        )
        self.app.history.interval_seconds = config.history_sample_seconds
        self.app.dashboard._render_processes()
        messagebox.showinfo("已保存", "设置已保存。部分历史设置将在下次启动时完全生效。")
        self.destroy()


class WinPulseApp(ctk.CTk):
    def __init__(self) -> None:
        super().__init__()
        ensure_data_dirs()
        self.config = AppConfig.load()
        self.config.validate()
        self.db = Database(retention_days=self.config.history_retention_days)
        self.history = HistoryRecorder(self.db, self.config.history_sample_seconds)
        self.monitor = MonitorService()
        self.startup = StartupManager(self.db)
        self.cleaner = Cleaner(self.db)
        self.memory_optimizer = MemoryOptimizer(self.db)
        self.priority_manager = ProcessPriorityManager(self.db)
        self.advisor = MemoryAdvisor(
            self.config.memory_threshold_percent,
            self.config.memory_sustain_seconds,
        )
        self.cpu_tracker = ProcessCpuTracker(
            self.config.process_cpu_threshold,
            self.config.process_cpu_samples,
        )
        self.admin = is_admin()
        self.progress_queue: queue.Queue[str] = queue.Queue()
        self._results_queue: queue.Queue[tuple[Any, Any, Exception | None, Any]] = queue.Queue()
        self._busy_count = 0
        self._closing = False
        self._settings_open = False
        self._last_snapshot: MetricSnapshot | None = None
        self._last_hot_pids: frozenset[int] = frozenset()
        self._pending_dashboard: tuple[MetricSnapshot, frozenset[int]] | None = None
        self._window_interacting = False
        self._configure_after_id: str | None = None
        self.cancel_event = threading.Event()
        self.title(APP_TITLE)
        screen_width = self.winfo_screenwidth()
        screen_height = self.winfo_screenheight()
        width = min(1440, max(1040, screen_width - 80))
        height = min(860, max(680, screen_height - 120))
        x = max(20, (screen_width - width) // 2)
        y = max(20, (screen_height - height) // 3)
        self.geometry(f"{width}x{height}+{x}+{y}")
        self.minsize(1040, 680)
        self.configure(fg_color="#0f0f0f")
        _tree_style()
        self._build_ui()
        self.bind("<Configure>", self._on_window_configure, add="+")
        self.history.start()
        self.after(120, self.monitor.start)
        self.after(100, self._poll_monitor)
        self.after(100, self._poll_results)
        self.after(150, self._poll_progress)
        self.after(250, self.refresh_operations)
        self.after(300, self._bring_to_front)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------ ui
    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)
        header = ctk.CTkFrame(self, fg_color="#151515", corner_radius=0)
        header.grid(row=0, column=0, sticky="ew")
        header.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            header,
            text="WinPulse",
            font=ctk.CTkFont(family="Segoe UI", size=22, weight="bold"),
            text_color="#e8f4ff",
        ).grid(row=0, column=0, sticky="w", padx=(18, 10), pady=(9, 0))
        ctk.CTkLabel(
            header,
            text="可解释的 Windows 监控与清理 · 不承诺提升性能",
            font=ctk.CTkFont(size=10),
            text_color="#8d8d8d",
        ).grid(row=1, column=0, sticky="w", padx=(18, 10), pady=(0, 9))
        right = ctk.CTkFrame(header, fg_color="transparent")
        right.grid(row=0, column=2, rowspan=2, sticky="e", padx=14, pady=8)
        badge_color = "#2f6b46" if self.admin else "#333333"
        self.admin_badge = ctk.CTkLabel(
            right,
            text="管理员" if self.admin else "标准用户",
            fg_color=badge_color,
            corner_radius=6,
            text_color="#e8e8e8",
            font=ctk.CTkFont(size=11),
            width=78,
        )
        self.admin_badge.grid(row=0, column=0, padx=(0, 8))
        self.busy_badge = ctk.CTkLabel(
            right,
            text="",
            text_color="#8fb8d8",
            font=ctk.CTkFont(size=10),
        )
        self.busy_badge.grid(row=0, column=1, padx=(0, 8))
        ctk.CTkButton(
            right,
            text="设置",
            width=64,
            fg_color="#333333",
            hover_color="#444444",
            command=self.open_settings,
        ).grid(row=0, column=2, padx=(0, 6))
        if not self.admin:
            ctk.CTkButton(
                right,
                text="以管理员身份重启",
                width=138,
                fg_color="#285a7a",
                hover_color="#326f96",
                command=self.restart_as_admin,
            ).grid(row=0, column=3, padx=(0, 6))
        ctk.CTkButton(
            right,
            text="退出",
            width=58,
            fg_color="#4a2b2b",
            hover_color="#653838",
            command=self._on_close,
        ).grid(row=0, column=4)

        self.banner = ctk.CTkFrame(
            self,
            fg_color="#3a2b09",
            border_color="#a57b1f",
            border_width=1,
            corner_radius=8,
        )
        self.banner.grid(row=1, column=0, sticky="ew", padx=14, pady=(8, 0))
        self.banner.grid_columnconfigure(0, weight=1)
        self.banner_label = ctk.CTkLabel(
            self.banner,
            text="",
            text_color="#f0d28a",
            justify="left",
            anchor="w",
            wraplength=780,
            font=ctk.CTkFont(size=12),
        )
        self.banner_label.grid(row=0, column=0, sticky="ew", padx=12, pady=8)
        ctk.CTkButton(
            self.banner,
            text="说明",
            width=60,
            height=26,
            fg_color="#6b531a",
            hover_color="#826622",
            command=self.show_memory_details,
        ).grid(row=0, column=1, padx=4, pady=6)
        ctk.CTkButton(
            self.banner,
            text="忽略",
            width=60,
            height=26,
            fg_color="#4a3a13",
            hover_color="#5c4818",
            command=self.dismiss_banner,
        ).grid(row=0, column=2, padx=(4, 10), pady=6)
        self.banner.grid_remove()

        self.tabview = ctk.CTkTabview(
            self,
            fg_color="#141414",
            segmented_button_selected_color="#1f6aa5",
            segmented_button_selected_hover_color="#2a7bbd",
            segmented_button_unselected_color="#242424",
            corner_radius=8,
            command=self._on_tab_changed,
        )
        self.tabview.grid(row=2, column=0, sticky="nsew", padx=14, pady=10)
        for name in ("仪表盘", "启动项", "磁盘清理", "回滚中心", "操作日志"):
            self.tabview.add(name)
        self.dashboard = DashboardTab(self.tabview.tab("仪表盘"), self)
        self.dashboard.grid(row=0, column=0, sticky="nsew")
        self.tabview.tab("仪表盘").grid_columnconfigure(0, weight=1)
        self.tabview.tab("仪表盘").grid_rowconfigure(0, weight=1)
        self.startup_tab = StartupTab(self.tabview.tab("启动项"), self)
        self.startup_tab.grid(row=0, column=0, sticky="nsew")
        self.tabview.tab("启动项").grid_columnconfigure(0, weight=1)
        self.tabview.tab("启动项").grid_rowconfigure(0, weight=1)
        self.cleanup_tab = CleanupTab(self.tabview.tab("磁盘清理"), self)
        self.cleanup_tab.grid(row=0, column=0, sticky="nsew")
        self.tabview.tab("磁盘清理").grid_columnconfigure(0, weight=1)
        self.tabview.tab("磁盘清理").grid_rowconfigure(0, weight=1)
        self.rollback_tab = RollbackTab(self.tabview.tab("回滚中心"), self)
        self.rollback_tab.grid(row=0, column=0, sticky="nsew")
        self.tabview.tab("回滚中心").grid_columnconfigure(0, weight=1)
        self.tabview.tab("回滚中心").grid_rowconfigure(0, weight=1)
        self.log_tab = LogTab(self.tabview.tab("操作日志"), self)
        self.log_tab.grid(row=0, column=0, sticky="nsew")
        self.tabview.tab("操作日志").grid_columnconfigure(0, weight=1)
        self.tabview.tab("操作日志").grid_rowconfigure(0, weight=1)

        footer = ctk.CTkFrame(self, fg_color="#101010", corner_radius=0)
        footer.grid(row=3, column=0, sticky="ew", padx=14, pady=(0, 8))
        footer.grid_columnconfigure(0, weight=1)
        self.status_label = ctk.CTkLabel(
            footer,
            text="正在启动监控…",
            text_color="#8f8f8f",
            font=ctk.CTkFont(size=10),
            anchor="w",
        )
        self.status_label.grid(row=0, column=0, sticky="w")
        source_labels = {
            "local_app_data": "本地应用数据",
            "user_profile": "用户目录回退",
            "temp": "临时目录回退",
            "project_fallback": "项目目录回退",
            "WINPULSE_DATA_DIR": "环境变量指定",
        }
        source_note = (
            ""
            if DATA_DIR_SOURCE == "local_app_data"
            else f" · 数据目录：{source_labels.get(DATA_DIR_SOURCE, DATA_DIR_SOURCE)}"
        )
        ctk.CTkLabel(
            footer,
            text=(
                f"v{APP_VERSION} · 本地 SQLite：{shorten_path(str(DB_PATH), 52)}"
                f"{source_note}"
            ),
            text_color="#555555",
            font=ctk.CTkFont(size=9),
            anchor="e",
        ).grid(row=0, column=1, sticky="e")

    # -------------------------------------------------------------- polling
    def _poll_monitor(self) -> None:
        if self._closing:
            return
        # Coalesce any backlog and paint only the newest snapshot.  During a
        # window drag or a slow matplotlib redraw several samples can queue up;
        # processing them all would trigger repeated full redraws and make the
        # drag feel worse.
        latest: MetricSnapshot | None = None
        while True:
            try:
                snapshot = self.monitor.queue.get_nowait()
            except queue.Empty:
                break
            # The history writer throttles to one sample per configured
            # interval; feeding every queued item keeps history complete even
            # when the UI coalesces a backlog into one visible repaint.
            self.history.offer(snapshot)
            latest = snapshot
        if latest is not None:
            self._on_snapshot(latest)
        self.after(100, self._poll_monitor)

    def _on_snapshot(self, snapshot: MetricSnapshot) -> None:
        self._last_snapshot = snapshot
        active = self.advisor.observe(snapshot.memory_percent)
        if active:
            self._show_banner()
        elif self.banner.winfo_ismapped():
            self._hide_banner()
        hot_pids = self.cpu_tracker.observe(
            snapshot.processes, snapshot.process_updated_at
        )
        self._last_hot_pids = hot_pids
        if self._dashboard_visible():
            if self._window_interacting:
                self._pending_dashboard = (snapshot, hot_pids)
            else:
                self.dashboard.update_snapshot(snapshot, hot_pids)
        if not self._window_interacting:
            self._set_sample_status(snapshot)

    def _set_sample_status(self, snapshot: MetricSnapshot) -> None:
        text = (
            f"采样 {time.strftime('%H:%M:%S')} · CPU {snapshot.cpu_percent:.1f}% · "
            f"内存 {snapshot.memory_percent:.1f}% · 采集间隔 1s/2s/5s"
        )
        if self.status_label.cget("text") != text:
            self.status_label.configure(text=text)

    def _dashboard_visible(self) -> bool:
        return hasattr(self, "dashboard") and self.tabview.get() == "仪表盘"

    def _on_tab_changed(self) -> None:
        if not hasattr(self, "dashboard"):
            return
        if self._dashboard_visible():
            snapshot = self._last_snapshot
            if snapshot is not None and not self._window_interacting:
                self.dashboard.update_snapshot(
                    snapshot, self._last_hot_pids, force=True
                )
            self._pending_dashboard = None

    def _on_window_configure(self, event: tk.Event) -> None:
        if event.widget is not self or self._closing:
            return
        self._window_interacting = True
        if self._configure_after_id is not None:
            try:
                self.after_cancel(self._configure_after_id)
            except tk.TclError:
                pass
        self._configure_after_id = self.after(250, self._end_window_interaction)

    def _end_window_interaction(self) -> None:
        self._configure_after_id = None
        self._window_interacting = False
        if not self._dashboard_visible():
            self._pending_dashboard = None
            return
        pending = self._pending_dashboard
        if pending is None and self._last_snapshot is not None:
            pending = (self._last_snapshot, self._last_hot_pids)
        self._pending_dashboard = None
        if pending is not None:
            snapshot, hot_pids = pending
            self.dashboard.update_snapshot(snapshot, hot_pids, force=True)
            self._set_sample_status(snapshot)

    def _poll_results(self) -> None:
        if self._closing:
            return
        while True:
            try:
                callback, result, error, on_error = self._results_queue.get_nowait()
            except queue.Empty:
                break
            self._busy_count = max(0, self._busy_count - 1)
            self._set_busy_ui(self._busy_count > 0)
            if error is not None:
                if on_error is not None:
                    try:
                        on_error(error)
                    except Exception as callback_error:
                        messagebox.showerror("后台任务失败", str(callback_error))
                else:
                    messagebox.showerror("后台任务失败", str(error))
            elif callback is not None:
                try:
                    callback(result)
                except Exception as callback_error:
                    messagebox.showerror("处理结果失败", str(callback_error))
            if self._busy_count == 0:
                self.status_label.configure(text="就绪 · 监控仍在运行")
        self.after(100, self._poll_results)

    def _poll_progress(self) -> None:
        if self._closing:
            return
        while True:
            try:
                message = self.progress_queue.get_nowait()
            except queue.Empty:
                break
            self.status_label.configure(text=message)
            if hasattr(self, "cleanup_tab"):
                self.cleanup_tab.set_progress(message)
        self.after(150, self._poll_progress)

    @property
    def is_busy(self) -> bool:
        return self._busy_count > 0

    def run_background(
        self,
        function: Callable[[], Any],
        on_success: Callable[[Any], None],
        *,
        on_error: Callable[[Exception], None] | None = None,
        status_message: str = "正在执行后台任务…",
    ) -> bool:
        if self._closing:
            return False
        if self._busy_count > 0:
            messagebox.showinfo("请稍候", "已有后台任务正在执行，请等待完成。")
            return False
        self._busy_count += 1
        self._set_busy_ui(True)
        self.status_label.configure(text=status_message)

        def worker() -> None:
            try:
                result = function()
            except Exception as exc:  # delivered to the Tk thread below
                self._results_queue.put((on_success, None, exc, on_error))
            else:
                self._results_queue.put((on_success, result, None, None))

        threading.Thread(
            target=worker,
            name="WinPulse-Operation",
            daemon=True,
        ).start()
        return True

    def _set_busy_ui(self, busy: bool) -> None:
        self.busy_badge.configure(text="后台任务运行中…" if busy else "")
        if hasattr(self, "dashboard"):
            self.dashboard.memory_button.configure(state="disabled" if busy else "normal")

    def refresh_operations(self) -> None:
        if hasattr(self, "rollback_tab"):
            self.rollback_tab.refresh()
        if hasattr(self, "log_tab"):
            self.log_tab.refresh()

    # -------------------------------------------------------------- actions
    def rollback_operation(self, operation: dict[str, Any]) -> ActionResult:
        action = str(operation.get("action", ""))
        backup = operation.get("backup")
        if action.startswith("startup."):
            result = self.startup.restore(backup)
        elif action == "cleanup.quarantine":
            result = self.cleaner.restore(backup)
        elif action == "process.lower_priority":
            result = self.priority_manager.restore(backup)
        else:
            return ActionResult(False, f"该操作类型不支持回滚：{action}")
        if result.ok:
            self.db.mark_rolled_back(int(operation["id"]), result.message)
        return result

    def purge_quarantine_operation(self, operation: dict[str, Any]) -> ActionResult:
        result = self.cleaner.purge_quarantine(operation.get("backup"))
        if result.ok:
            self.db.mark_rolled_back(int(operation["id"]), "隔离区已彻底删除")
        return result

    def trim_memory(self) -> None:
        if self.is_busy:
            messagebox.showinfo("请稍候", "已有后台任务正在执行。")
            return
        text = (
            "将请求 Windows 压缩内存占用超过 100 MB 的非系统后台进程工作集。\n\n"
            "可能的副作用：相关程序会短暂卡顿，系统随后会逐步重新缓存；提交内存不一定下降。\n"
            "本工具不会清理系统备用列表，不会终止进程，也不会自动执行。\n\n继续？"
        )
        if not messagebox.askyesno("内存优化说明", text):
            return
        self.run_background(
            lambda: self.memory_optimizer.trim_working_sets(
                progress=lambda message: self.progress_queue.put(message),
                cancel_event=self.cancel_event,
            ),
            self._on_trim_done,
            status_message="正在压缩后台进程工作集…",
        )

    def _on_trim_done(self, report: MemoryTrimReport) -> None:
        text = report.message
        if report.errors:
            text += "\n\n部分错误：\n" + "\n".join(report.errors[:6])
        if report.cancelled:
            messagebox.showwarning("操作已取消", text)
        else:
            messagebox.showinfo("内存清理完成", text)
        self.refresh_operations()

    def show_memory_details(self) -> None:
        snapshot = self._last_snapshot
        current = (
            f"{snapshot.memory_percent:.1f}%"
            if snapshot is not None
            else "未知"
        )
        text = (
            f"当前物理内存使用率：{current}\n"
            f"建议阈值：{self.advisor.threshold_percent:.0f}%，持续 {self.advisor.sustain_seconds:.0f} 秒\n\n"
            "建议不是自动执行：\n"
            "· 可点击仪表盘“执行内存清理”，请求压缩后台进程工作集；\n"
            "· 可右击持续高 CPU 的非系统进程，降低其优先级；\n"
            "· 本工具不提供“清理备用列表”功能（需要未文档化系统调用，风险较高）。\n\n"
            "压缩工作集可能导致程序短暂卡顿，系统会重新缓存。效果因机器状态而异。"
        )
        messagebox.showinfo("内存建议", text)

    def _show_banner(self) -> None:
        self.banner_label.configure(text=self.advisor.suggestion_text)
        if not self.banner.winfo_ismapped():
            self.banner.grid()

    def _hide_banner(self) -> None:
        self.banner.grid_remove()

    def dismiss_banner(self) -> None:
        self.advisor.dismiss()
        self._hide_banner()

    def _bring_to_front(self) -> None:
        """Make a double-click launch visibly foregrounded.

        Windows can deny foreground activation to a newly started pythonw
        process.  A short topmost pulse is less surprising than an app that
        appears not to have started.
        """

        if self._closing:
            return
        try:
            self.deiconify()
            self.lift()
            self.focus_force()
            self.attributes("-topmost", True)
            self.after(300, self._drop_topmost)
        except tk.TclError:
            pass

    def _drop_topmost(self) -> None:
        if self._closing:
            return
        try:
            self.attributes("-topmost", False)
        except tk.TclError:
            pass

    def report_callback_exception(
        self,
        exc_type: type[BaseException],
        exc_value: BaseException,
        exc_traceback: Any,
    ) -> None:
        """Show GUI callbacks errors instead of only writing them to stderr."""

        detail = "".join(
            traceback.format_exception(exc_type, exc_value, exc_traceback)
        )
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            with (LOG_DIR / "gui-errors.log").open("a", encoding="utf-8") as handle:
                handle.write(
                    f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}]\n{detail}\n"
                )
        except OSError:
            pass
        try:
            messagebox.showerror(
                "WinPulse 内部错误",
                f"{exc_value}\n\n详细信息已写入：\n{LOG_DIR / 'gui-errors.log'}",
            )
        except tk.TclError:
            pass

    def open_settings(self) -> None:
        if self._settings_open:
            return
        self._settings_open = True
        dialog = SettingsDialog(self)

        def on_destroy(event: tk.Event) -> None:
            if event.widget is dialog:
                self._settings_open = False

        dialog.bind("<Destroy>", on_destroy)

    def restart_as_admin(self) -> None:
        if self.admin:
            messagebox.showinfo("已是管理员", "当前进程已具有管理员权限。")
            return
        if not messagebox.askyesno(
            "以管理员身份重启",
            "Windows 会显示 UAC 提示。当前窗口将关闭，新窗口会重新开始监控。\n\n继续？",
        ):
            return
        ok, message = relaunch_as_admin(app_entry_path())
        if ok:
            messagebox.showinfo("已请求提权", "新实例启动后，当前窗口会关闭。")
            self._force_close()
        else:
            messagebox.showwarning("提权失败", message)

    # ----------------------------------------------------------------- close
    def _on_close(self) -> None:
        if self._closing:
            return
        if self._busy_count > 0:
            if not messagebox.askyesno(
                "后台任务进行中",
                "仍有后台任务在执行。退出会中断任务，可能留下部分已处理文件。\n\n确定退出？",
                icon="warning",
            ):
                return
        self._force_close()

    def _force_close(self) -> None:
        if self._closing:
            return
        self._closing = True
        self.cancel_event.set()
        for after_id in (
            self._configure_after_id,
            getattr(self.dashboard, "_render_after_id", None),
        ):
            if after_id is not None:
                try:
                    self.after_cancel(after_id)
                except tk.TclError:
                    pass
        try:
            self.monitor.stop(timeout=3.0)
        except Exception:
            pass
        try:
            self.history.stop(timeout=2.0)
            if self._busy_count == 0:
                self.history.drain()
        except Exception:
            pass
        if self._busy_count == 0:
            try:
                self.db.close()
            except Exception:
                pass
        try:
            self.destroy()
        except Exception:
            pass


def run() -> None:
    if not IS_WINDOWS:
        print("WinPulse 的监控和系统操作仅支持 Windows。", file=sys.stderr)
        return
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("blue")
    app = WinPulseApp()
    app.mainloop()


if __name__ == "__main__":
    run()
