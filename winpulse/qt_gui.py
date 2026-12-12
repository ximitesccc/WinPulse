"""PyQt6 + pyqtgraph presentation layer (default GUI).

This replaces the original CustomTkinter window for users who need smoother
window dragging and list scrolling.  Core collection and operation modules are
unchanged.  pyqtgraph is configured for OpenGL rendering when available:

* native Qt widgets avoid the many per-widget Tk child windows used by
  CustomTkinter;
* QTableWidget / QTreeWidget provide fast native scrolling;
* charts update every two seconds and only while the dashboard is visible;
* snapshots are coalesced so a busy UI cannot accumulate a redraw backlog.
"""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import queue
import sys
import threading
import time
from collections import deque
from datetime import datetime
from typing import Any, Callable

import pyqtgraph as pg
from PyQt6.QtCore import (
    QAbstractTableModel,
    QEasingCurve,
    QEvent,
    QModelIndex,
    QPoint,
    QPropertyAnimation,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush,
    QCloseEvent,
    QColor,
    QFont,
    QIcon,
    QOpenGLContext,
    QPalette,
    QSurfaceFormat,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QDialog,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QButtonGroup,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTableView,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .alerts import AlertEngine
from .cleaner import Cleaner, CleanupCategory, CleanupReport, CleanupScan
from .config import (
    APP_TITLE,
    APP_VERSION,
    AppConfig,
    DATA_DIR_SOURCE,
    DB_PATH,
    app_entry_path,
    ensure_data_dirs,
)
from .formatting import format_bytes, format_percent, format_timestamp, shorten_path
from .event_log_summary import (
    EventLogScan,
    EventLogScanner,
)
from .network_diag import (
    ConnectionScan,
    NetworkDiagnostics,
    NetworkLatencyReport,
)
from .process_io import ProcessIOSample, ProcessIOMonitor
from .power_plan_manager import (
    PowerPlanManager,
    PowerPlanScan,
    is_high_performance,
)
from .diagnostics import (
    DiagnosticChange,
    compare_snapshots,
    load_snapshot,
    save_snapshot,
)
from .history_store import HistoryStore
from .health_summary import (
    HealthInputs,
    HealthItem,
    HealthSummary,
    SEVERITY_GRAY,
    SEVERITY_NONE,
    SEVERITY_RED,
    SEVERITY_YELLOW,
)
from .service_dependencies import ServiceDependencies, query_dependencies
from .scheduled_tasks import (
    ScheduledTaskManager,
    ScheduledTaskScan,
    open_task_scheduler,
)
from .sensors_monitor import (
    SensorMonitor,
    SensorSample,
    TemperatureAdvisor,
    battery_banner_suffix,
)
from .service_manager import (
    MANUAL,
    PROTECT,
    ServiceItem,
    ServiceManager,
    ServiceScanResult,
)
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
from .vram_advisor import VRAMAdvisor
from .vram_monitor import VRAMSample, VRAMMonitor
from .windows_ops import IS_WINDOWS, is_admin, relaunch_as_admin

# OpenGL is the reason for this GUI variant.  WINPULSE_SOFTWARE_RENDER=1 is a
# safe fallback for machines with broken/remote GPU drivers.
_USE_OPENGL = os.environ.get("WINPULSE_SOFTWARE_RENDER", "0") != "1"
pg.setConfigOptions(
    antialias=False,
    background="#181818",
    foreground="#c8c8c8",
)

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
    "service.set_start_type": "修改服务启动类型",
    "power.set_active": "切换电源计划",
}


def action_label(action: str) -> str:
    return ACTION_LABELS.get(action, action)


def _brush(color: str) -> QBrush:
    return QBrush(QColor(color))
def _add_plot_legend(plot: "pg.PlotWidget") -> None:
    """Small opaque legend so line colours are self-explanatory."""

    legend = plot.addLegend(
        offset=(8, 8),
        labelTextColor="#d8d8d8",
        brush=pg.mkBrush(20, 20, 20, 190),
        pen=pg.mkPen("#3a3a3a"),
    )
    legend.setLabelTextSize("8pt")


QSS = """
QMainWindow, QWidget { background: #0f0f0f; color: #d8d8d8; }
QWidget { font-family: "Microsoft YaHei UI", "Segoe UI"; font-size: 12px; }
QFrame#card { background: #1a1a1a; border-radius: 8px; }
QFrame#sidebar { background: #101010; border-right: 1px solid #2a2a2a; }
QLabel#navLogo { color: #e8f4ff; font-size: 16px; font-weight: 700; padding: 8px 8px; }
QLabel#navGroup { color: #666666; font-size: 10px; padding: 8px 8px 3px; }
QPushButton#navButton {
    background: transparent; color: #b8b8b8; border: none; border-radius: 0;
    text-align: left; padding: 9px 12px;
}
QPushButton#navButton[collapsed="true"] { text-align: center; padding: 9px 4px; }
QPushButton#navButton:hover { background: #242424; color: #eeeeee; }
QPushButton#navButton:checked { background: #1f6aa5; color: #ffffff; }
QFrame#healthSummary { background: #1a1a1a; border: none; border-radius: 0; }
QFrame#segmentGroup { background: transparent; border: none; }
QFrame#banner { background: #3a2b09; border: 1px solid #a57b1f; border-radius: 8px; }
QFrame#cleanupRow { background: #1b1b1b; border-radius: 6px; }
QLabel#title { color: #e8f4ff; font-size: 24px; font-weight: 700; }
QLabel#subtitle { color: #8d8d8d; font-size: 11px; }
QLabel#muted { color: #8a8a8a; }
QLabel#section { color: #e8e8e8; font-size: 16px; font-weight: 700; }
QLabel#cardTitle { color: #9c9c9c; font-size: 11px; }
QLabel#healthTitle {
    color: #9c9c9c; font-size: 11px; padding: 0 12px;
    border-right: 1px solid #4a4a4a;
}
QLabel#cardSub { color: #7d7d7d; font-size: 10px; }
QLabel#badge { border-radius: 5px; padding: 3px 8px; color: #ffffff; }
QPushButton {
    background: #2d2d2d; border: 1px solid #3a3a3a; border-radius: 5px;
    padding: 6px 12px; color: #e0e0e0;
}
QPushButton:hover { background: #3a3a3a; }
QPushButton:disabled { color: #666666; background: #222222; }
QPushButton#primary { background: #1f6aa5; border-color: #2a7bbd; }
QPushButton#primary:hover { background: #2a7bbd; }
QPushButton#danger { background: #6e3a3a; border-color: #874545; }
QPushButton#danger:hover { background: #874545; }
QPushButton[segment="true"] {
    border: 0; border-right: 1px solid #4a4a4a; border-radius: 0;
    margin: 0; padding: 7px 14px;
}
QPushButton[segment="last"] { border-right: 0; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background: #1b1b1b; border: 1px solid #333333; border-radius: 4px;
    padding: 4px; color: #e0e0e0;
}
QComboBox::drop-down { border: none; width: 20px; }
QComboBox QAbstractItemView {
    background: #202020; color: #e0e0e0; border: 1px solid #3a3a3a;
    selection-background-color: #1f6aa5;
}
QTabWidget::pane {
    border: 0px; background: #141414; border-radius: 0; top: 0px;
}
QTabBar {
    background: transparent; border: none; border-bottom: 0px;
    qproperty-drawBase: false;
}
QTabBar::tab {
    background: #242424; color: #cfcfcf; padding: 8px 18px;
    margin: 0; border: none; border-right: 1px solid #3a3a3a;
    border-bottom: 0px; border-radius: 0;
}
QTabBar::tab:first { border-left: 1px solid #3a3a3a; }
QTabBar::tab:selected { background: #1f6aa5; color: #ffffff; border-right: 1px solid #3a3a3a; }
QTableView, QTableWidget, QTreeWidget {
    background: #181818; alternate-background-color: #1c1c1c;
    gridline-color: #2a2a2a; border: none; selection-background-color: #1f6aa5;
    selection-color: #ffffff;
}
QTableView::item, QTableWidget::item, QTreeWidget::item { padding: 2px 4px; }
QTableView::item:selected, QTableWidget::item:selected, QTreeWidget::item:selected {
    background: #1f6aa5; color: #ffffff;
}
QHeaderView::section {
    background: #242424; color: #eaeaea; padding: 5px;
    border: none; border-right: 1px solid #2e2e2e;
}
QScrollBar:vertical { background: #141414; width: 12px; margin: 0; }
QScrollBar::handle:vertical { background: #3a3a3a; min-height: 24px; border-radius: 5px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { background: #141414; height: 12px; margin: 0; }
QScrollBar::handle:horizontal { background: #3a3a3a; min-width: 24px; border-radius: 5px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QTextEdit { background: #171717; border: 1px solid #2a2a2a; color: #c8c8c8; }
QMenu { background: #202020; color: #e0e0e0; border: 1px solid #3a3a3a; }
QMenu::item:selected { background: #1f6aa5; }
QCheckBox { spacing: 7px; }
QProgressBar {
    background: #252525; border: 0; border-radius: 4px;
    min-height: 8px; max-height: 8px; text-align: center; color: transparent;
}
QProgressBar::chunk { background: #4cc9f0; border-radius: 4px; }
QProgressBar#sharedBar::chunk { background: #b8b8ff; }
QProgressBar#disabledBar::chunk { background: #3a3a3a; }
QToolTip { background: #242424; color: #e0e0e0; border: 1px solid #444444; }
"""


def mark_segment(widget: QWidget, *, last: bool = False) -> None:
    """Use the shared segmented rectangle style for future clickable blocks.

    Put widgets in a zero-spacing QHBoxLayout; the last one gets no right
    divider so the group reads as one rectangle instead of floating chips.
    """

    widget.setProperty("segment", "last" if last else "true")
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


class SortableTreeWidget(QTreeWidget):
    """Tree table with click-to-sort headers and a stable refresh sort."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._sort_column = -1
        self._sort_order = Qt.SortOrder.AscendingOrder
        self.header().setSectionsClickable(True)
        self.header().setSortIndicatorShown(False)
        self.header().sectionClicked.connect(self._on_header_clicked)

    def _on_header_clicked(self, column: int) -> None:
        if column == self._sort_column:
            self._sort_order = (
                Qt.SortOrder.DescendingOrder
                if self._sort_order == Qt.SortOrder.AscendingOrder
                else Qt.SortOrder.AscendingOrder
            )
        else:
            self._sort_column = column
            self._sort_order = Qt.SortOrder.AscendingOrder
        self.apply_sort()

    def set_initial_sort(
        self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder
    ) -> None:
        self._sort_column = column
        self._sort_order = order
        self.apply_sort()

    def ensure_sort(
        self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder
    ) -> None:
        """Apply a default only when the user has not chosen a sort column."""

        if self._sort_column < 0:
            self._sort_column = column
            self._sort_order = order
        self.apply_sort()

    def apply_sort(self) -> None:
        if self._sort_column < 0 or self.topLevelItemCount() == 0:
            return
        self.header().setSortIndicatorShown(True)
        self.header().setSortIndicator(self._sort_column, self._sort_order)
        self.sortItems(self._sort_column, self._sort_order)


class HoverSidebar(QFrame):
    def __init__(self, nav: "SidebarNav") -> None:
        super().__init__()
        self.nav = nav
        self.setObjectName("sidebar")
        self.setFixedWidth(58)
        self.setMouseTracking(True)
        self._collapse_timer = QTimer(self)
        self._collapse_timer.setSingleShot(True)
        self._collapse_timer.timeout.connect(self._collapse_if_outside)

    def enterEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self._collapse_timer.stop()
        self.nav.set_expanded(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self._collapse_timer.start(240)
        super().leaveEvent(event)

    def _collapse_if_outside(self) -> None:
        if not self.underMouse():
            self.nav.set_expanded(False)


class SidebarNav(QWidget):
    """Left grouped navigation with hover expansion and a stack page area."""

    currentChanged = pyqtSignal(int)

    def __init__(self) -> None:
        super().__init__()
        self._buttons: list[QPushButton] = []
        self._labels: list[str] = []
        self._shorts: list[str] = []
        self._groups: dict[str, QLabel] = {}
        self._expanded = False
        self._current = -1
        self._button_group = QButtonGroup(self)
        self._button_group.setExclusive(True)
        self._width_animation = QVariantAnimation(self)
        self._width_animation.setDuration(180)
        self._width_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._width_animation.valueChanged.connect(
            lambda value: self.sidebar.setFixedWidth(int(value))
        )

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.sidebar = HoverSidebar(self)
        self._nav_layout = QVBoxLayout(self.sidebar)
        self._nav_layout.setContentsMargins(6, 8, 6, 8)
        self._nav_layout.setSpacing(2)
        self.logo = QLabel("≡")
        self.logo.setObjectName("navLogo")
        self.logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.logo.setFixedHeight(34)
        self._nav_layout.addWidget(self.logo)
        self._nav_layout.addSpacing(6)
        self._nav_layout.addStretch(1)
        layout.addWidget(self.sidebar)

        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)

    def addTab(
        self,
        widget: QWidget,
        label: str,
        group: str = "其他",
        short: str = "",
    ) -> int:
        index = self.stack.addWidget(widget)
        self._labels.append(label)
        self._shorts.append(short or label[:1])
        if group not in self._groups:
            group_label = QLabel(group if self._expanded else "")
            group_label.setObjectName("navGroup")
            group_label.setFixedHeight(22)
            self._groups[group] = group_label
            insert_at = self._nav_layout.count() - 1
            self._nav_layout.insertWidget(insert_at, group_label)
        button = QPushButton(self._labels[-1] if self._expanded else self._shorts[-1])
        button.setObjectName("navButton")
        button.setCheckable(True)
        button.setToolTip(label)
        button.setProperty("collapsed", "false" if self._expanded else "true")
        button.clicked.connect(lambda _checked=False, idx=index: self.setCurrentIndex(idx))
        self._buttons.append(button)
        self._button_group.addButton(button, index)
        self._nav_layout.insertWidget(self._nav_layout.count() - 1, button)
        if len(self._buttons) == 1:
            self.setCurrentIndex(0)
        return index

    def set_expanded(self, expanded: bool) -> None:
        if expanded == self._expanded:
            return
        self._expanded = expanded
        target_width = 196 if expanded else 58
        self._width_animation.stop()
        self._width_animation.setStartValue(self.sidebar.width())
        self._width_animation.setEndValue(target_width)
        self._width_animation.start()
        self.logo.setText("菜单" if expanded else "≡")
        self.logo.setAlignment(
            Qt.AlignmentFlag.AlignLeft if expanded else Qt.AlignmentFlag.AlignCenter
        )
        for group, group_label in self._groups.items():
            group_label.setText(group if expanded else "")
        for button, label, short in zip(self._buttons, self._labels, self._shorts):
            button.setText(label if expanded else short)
            button.setProperty("collapsed", "false" if expanded else "true")
            button.style().unpolish(button)
            button.style().polish(button)

    def indexOf(self, widget: QWidget) -> int:
        return self.stack.indexOf(widget)

    def setCurrentIndex(self, index: int) -> None:
        if index < 0 or index >= self.stack.count():
            return
        changed = index != self._current
        self._current = index
        self.stack.setCurrentIndex(index)
        for button_index, button in enumerate(self._buttons):
            button.setChecked(button_index == index)
        if changed:
            self.currentChanged.emit(index)

    def currentIndex(self) -> int:
        return self.stack.currentIndex()

    def currentWidget(self) -> QWidget:
        return self.stack.currentWidget()

    def setCurrentWidget(self, widget: QWidget) -> None:
        index = self.indexOf(widget)
        if index >= 0:
            self.setCurrentIndex(index)

    def count(self) -> int:
        return self.stack.count()

    def tabText(self, index: int) -> str:
        if 0 <= index < len(self._labels):
            return self._labels[index]
        return ""


class MetricCard(QFrame):
    def __init__(self, title: str, color: str = "#e8e8e8", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self.setMinimumHeight(78)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(1)
        title_label = QLabel(title)
        title_label.setObjectName("cardTitle")
        self.value_label = QLabel("—")
        self.value_label.setStyleSheet(f"color: {color}; font-size: 20px; font-weight: 700;")
        self.sub_label = QLabel("")
        self.sub_label.setObjectName("cardSub")
        layout.addWidget(title_label)
        layout.addWidget(self.value_label)
        layout.addWidget(self.sub_label)
        self._color = color

    def update(self, value: str, sub: str, color: str | None = None) -> None:
        if self.value_label.text() != value:
            self.value_label.setText(value)
        if self.sub_label.text() != sub:
            self.sub_label.setText(sub)
        if color and color != self._color:
            self.value_label.setStyleSheet(
                f"color: {color}; font-size: 20px; font-weight: 700;"
            )
            self._color = color


class ProcessTableModel(QAbstractTableModel):
    """A lightweight model/view table.

    QTableWidget rebuilds hundreds of item objects every two seconds.  This
    model keeps the process list and only emits dataChanged; the view paints
    the visible rows.  Rows keep their order while values update, so the table
    never jumps under the user's scroll position.  Clicking a header explicitly
    re-sorts.
    """

    HEADERS = ("PID", "名称", "CPU%（占全部核心）", "内存%", "路径")

    def __init__(self, app: "QtWinPulse", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.app = app
        self._rows: list[ProcessInfo] = []
        self._hot: frozenset[int] = frozenset()
        self._sort_column = 2
        self._sort_reverse = True
        self._initialized = False
        self._total = 0

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else 5

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or index.row() < 0 or index.row() >= len(self._rows):
            return None
        process = self._rows[index.row()]
        column = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if column == 0:
                return str(process.pid)
            if column == 1:
                return process.name
            if column == 2:
                return f"{process.cpu_percent:.1f}"
            if column == 3:
                return f"{process.memory_percent:.1f}"
            if column == 4:
                return process.exe or "—"
        if role == Qt.ItemDataRole.TextAlignmentRole and column in (0, 2, 3):
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ForegroundRole:
            if process.pid in self._hot:
                return _brush("#ffb74d")
            if process.is_system:
                return _brush("#8b8b8b")
        return None

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.HEADERS[section]
        return None

    def pid_at(self, row: int) -> int | None:
        if 0 <= row < len(self._rows):
            return self._rows[row].pid
        return None

    def row_for_pid(self, pid: int) -> int | None:
        for row, process in enumerate(self._rows):
            if process.pid == pid:
                return row
        return None

    @property
    def total(self) -> int:
        return self._total

    @property
    def sort_column(self) -> int:
        return self._sort_column

    @property
    def sort_reverse(self) -> bool:
        return self._sort_reverse

    def set_processes(
        self,
        processes: list[ProcessInfo],
        hot: frozenset[int],
    ) -> None:
        self._total = len(processes)
        self._hot = hot
        limit = self.app.config.max_process_rows
        by_pid = {process.pid: process for process in processes}
        if self._initialized and self._rows:
            kept: list[ProcessInfo] = []
            old_pids = set()
            for old in self._rows:
                old_pids.add(old.pid)
                current = by_pid.get(old.pid)
                if current is not None:
                    kept.append(current)
            new = [process for process in processes if process.pid not in old_pids]
            new.sort(key=self._sort_key, reverse=self._sort_reverse)
            rows = (kept + new)[:limit]
        else:
            rows = sorted(processes, key=self._sort_key, reverse=self._sort_reverse)[:limit]
            self._initialized = True

        old_pids_order = [process.pid for process in self._rows]
        new_pids_order = [process.pid for process in rows]
        if old_pids_order != new_pids_order:
            self.beginResetModel()
            self._rows = rows
            self.endResetModel()
        else:
            self._rows = rows
            if rows:
                self.dataChanged.emit(
                    self.index(0, 0),
                    self.index(len(rows) - 1, self.columnCount() - 1),
                )

    def _sort_key(self, process: ProcessInfo) -> Any:
        if self._sort_column == 0:
            return process.pid
        if self._sort_column == 1:
            return process.name.casefold()
        if self._sort_column == 2:
            return process.cpu_percent
        if self._sort_column == 3:
            return process.memory_percent
        return process.exe.casefold()

    def sort_by(self, column: int) -> None:
        if self._sort_column == column:
            self._sort_reverse = not self._sort_reverse
        else:
            self._sort_column = column
            self._sort_reverse = column in (2, 3)
        self.beginResetModel()
        self._rows = sorted(
            self._rows, key=self._sort_key, reverse=self._sort_reverse
        )
        self.endResetModel()


class VRAMCard(QFrame):
    """Read-only GPU memory card.  It intentionally has no action button."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self.setMinimumHeight(92)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 7, 12, 7)
        layout.setSpacing(3)

        top = QHBoxLayout()
        title = QLabel("显存（GPU）")
        title.setObjectName("cardTitle")
        top.addWidget(title)
        self.device_label = QLabel("正在探测…")
        self.device_label.setStyleSheet("color: #c8c8c8; font-weight: 600;")
        top.addWidget(self.device_label)
        top.addStretch(1)
        self.source_label = QLabel("")
        self.source_label.setObjectName("muted")
        top.addWidget(self.source_label)
        layout.addLayout(top)

        self.placeholder = QLabel("当前系统未检测到可读取显存的 GPU")
        self.placeholder.setStyleSheet("color: #777777;")
        self.placeholder.setVisible(False)
        layout.addWidget(self.placeholder)

        self.content = QWidget()
        grid = QGridLayout(self.content)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(2)
        dedicated_label = QLabel("专用显存")
        dedicated_label.setObjectName("muted")
        self.dedicated_bar = QProgressBar()
        self.dedicated_bar.setTextVisible(False)
        self.dedicated_text = QLabel("—")
        self.dedicated_text.setMinimumWidth(220)
        self.dedicated_text.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        shared_label = QLabel("共享显存")
        shared_label.setObjectName("muted")
        self.shared_bar = QProgressBar()
        self.shared_bar.setObjectName("sharedBar")
        self.shared_bar.setTextVisible(False)
        self.shared_text = QLabel("—")
        self.shared_text.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        grid.addWidget(dedicated_label, 0, 0)
        grid.addWidget(self.dedicated_bar, 0, 1)
        grid.addWidget(self.dedicated_text, 0, 2)
        grid.addWidget(shared_label, 1, 0)
        grid.addWidget(self.shared_bar, 1, 1)
        grid.addWidget(self.shared_text, 1, 2)
        grid.setColumnStretch(1, 1)
        layout.addWidget(self.content)

    def update_sample(self, sample: VRAMSample | None) -> None:
        if sample is None or not sample.available:
            self.placeholder.setVisible(True)
            self.content.setVisible(False)
            self.device_label.setText("显存（GPU）")
            self.source_label.setText("")
            if sample is not None and sample.error:
                self.placeholder.setToolTip(sample.error)
            return
        self.placeholder.setVisible(False)
        self.content.setVisible(True)
        if sample.vendor.casefold() in sample.device_name.casefold():
            self.device_label.setText(sample.device_name)
        else:
            self.device_label.setText(f"{sample.vendor} · {sample.device_name}")
        confidence = {
            "exact": "设备级精确",
            "estimated": "估算",
            "unavailable": "不可用",
        }.get(sample.source_confidence, sample.source_confidence)
        source = {
            "nvml": "NVML",
            "adlx": "ADLX",
        }.get(sample.source, sample.source)
        self.source_label.setText(f"{source} · {confidence}" if source else confidence)
        used = sample.dedicated_used_mb
        total = sample.dedicated_total_mb
        if used is None:
            self.dedicated_bar.setEnabled(False)
            self.dedicated_bar.setRange(0, 1)
            self.dedicated_bar.setValue(0)
            self.dedicated_text.setText("已用不可用")
        elif total is None or total <= 0:
            self.dedicated_bar.setEnabled(False)
            self.dedicated_bar.setRange(0, 1)
            self.dedicated_bar.setValue(0)
            self.dedicated_text.setText(f"已用 {used:.0f} MB · 总量不可用")
        else:
            percent = sample.dedicated_percent or 0.0
            self.dedicated_bar.setEnabled(True)
            self.dedicated_bar.setRange(0, 100)
            self.dedicated_bar.setValue(int(round(percent)))
            self.dedicated_text.setText(
                f"{used:.0f} / {total:.0f} MB · {percent:.1f}%"
            )
        shared_used = sample.shared_used_mb
        shared_total = sample.shared_total_mb
        if shared_used is None:
            self.shared_bar.setEnabled(False)
            self.shared_bar.setRange(0, 1)
            self.shared_bar.setValue(0)
            self.shared_text.setText("不适用")
        elif shared_total is None or shared_total <= 0:
            self.shared_bar.setEnabled(False)
            self.shared_bar.setRange(0, 1)
            self.shared_bar.setValue(0)
            self.shared_text.setText(f"已用 {shared_used:.0f} MB · 总量不可用")
        else:
            percent = sample.shared_percent or 0.0
            self.shared_bar.setEnabled(True)
            self.shared_bar.setRange(0, 100)
            self.shared_bar.setValue(int(round(percent)))
            self.shared_text.setText(
                f"{shared_used:.0f} / {shared_total:.0f} MB · {percent:.1f}%"
            )


class DashboardWidget(QWidget):
    def __init__(self, app: "QtWinPulse") -> None:
        super().__init__()
        self.app = app
        self._processes: list[ProcessInfo] = []
        self._by_pid: dict[int, ProcessInfo] = {}
        self._hot_pids: frozenset[int] = frozenset()
        self._sort_column = 2  # CPU
        self._sort_reverse = True
        self._last_process_ts = 0.0
        self._last_disk_ts = 0.0
        self._cpu_hist: deque[float] = deque(maxlen=60)
        self._mem_hist: deque[float] = deque(maxlen=60)
        self._commit_hist: deque[float | None] = deque(maxlen=60)
        self._read_hist: deque[float] = deque(maxlen=60)
        self._write_hist: deque[float] = deque(maxlen=60)
        self._last_per_cpu: list[float] = []
        self._last_chart_draw = 0.0
        self._chart_interval = 2.0
        self._scroll_hold_until = 0.0
        self._updating_table = False
        self._core_bar: Any = None
        self._last_sensor: SensorSample | None = None
        self._power_scan: PowerPlanScan | None = None
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.timeout.connect(lambda: self._render_processes())
        self._build()

    # ------------------------------------------------------------------ ui
    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(6)

        top = QHBoxLayout()
        title = QLabel("主页")
        title.setObjectName("section")
        top.addWidget(title)
        top.addStretch(1)
        self.memory_button = QPushButton("执行内存清理…")
        self.memory_button.setObjectName("primary")
        self.memory_button.clicked.connect(self.app.trim_memory)
        top.addWidget(self.memory_button)
        layout.addLayout(top)

        self.health_card = HealthSummaryCard(self.app)
        layout.addWidget(self.health_card)

        stats = QHBoxLayout()
        stats.setSpacing(8)
        self.cpu_card = MetricCard("CPU 状态", "#4cc9f0")
        self.gpu_card = MetricCard("GPU 状态", "#b8b8ff")
        self.power_card = MetricCard("电源状态", "#ffd166")
        self.temp_card = MetricCard("温度", "#f4a261")
        self.mem_card = MetricCard("内存状态", "#80ed99")
        self.disk_card = MetricCard("硬盘状态", "#ffd166")
        for card in (
            self.cpu_card,
            self.gpu_card,
            self.power_card,
            self.temp_card,
            self.mem_card,
            self.disk_card,
        ):
            stats.addWidget(card, 1)
        layout.addLayout(stats)

        self.vram_card = VRAMCard()
        layout.addWidget(self.vram_card)

        self.vram_banner = QFrame()
        self.vram_banner.setObjectName("banner")
        vram_banner_layout = QHBoxLayout(self.vram_banner)
        vram_banner_layout.setContentsMargins(10, 6, 10, 6)
        self.vram_banner_label = QLabel("")
        self.vram_banner_label.setWordWrap(True)
        self.vram_banner_label.setStyleSheet("color: #f0d28a;")
        vram_banner_layout.addWidget(self.vram_banner_label, 1)
        vram_ignore = QPushButton("忽略本次")
        vram_ignore.clicked.connect(self._dismiss_vram_banner)
        vram_banner_layout.addWidget(vram_ignore)
        self.vram_banner.setVisible(False)
        layout.addWidget(self.vram_banner)

        charts = QGridLayout()
        charts.setSpacing(6)
        self.cpu_plot = self._new_plot("CPU total (%)")
        self.core_plot = self._new_plot("CPU per core (%)")
        self.mem_plot = self._new_plot("Memory (%)")
        self.disk_plot = self._new_plot("Disk I/O (MB/s)")
        for plot in (self.cpu_plot, self.mem_plot, self.disk_plot):
            _add_plot_legend(plot)
        self.cpu_curve = self.cpu_plot.plot(pen=pg.mkPen("#4cc9f0", width=2), name="CPU %")
        self.mem_curve = self.mem_plot.plot(pen=pg.mkPen("#80ed99", width=2), name="物理内存 %")
        self.commit_curve = self.mem_plot.plot(pen=pg.mkPen("#b8b8ff", width=1.5), name="提交内存 %")
        self.read_curve = self.disk_plot.plot(pen=pg.mkPen("#ffd166", width=2), name="读取 MB/s")
        self.write_curve = self.disk_plot.plot(pen=pg.mkPen("#f4a261", width=2), name="写入 MB/s")
        self.cpu_plot.setYRange(0, 100, padding=0)
        self.core_plot.setYRange(0, 100, padding=0)
        self.mem_plot.setYRange(0, 100, padding=0)
        for plot in (self.cpu_plot, self.core_plot, self.mem_plot, self.disk_plot):
            plot.setXRange(0, 60, padding=0)
        charts.addWidget(self.cpu_plot, 0, 0)
        charts.addWidget(self.core_plot, 0, 1)
        charts.addWidget(self.mem_plot, 1, 0)
        charts.addWidget(self.disk_plot, 1, 1)
        layout.addLayout(charts, 3)

        process_header = QHBoxLayout()
        process_title = QLabel("进程（点击表头排序；右键非系统进程可调整优先级）")
        process_title.setObjectName("muted")
        process_header.addWidget(process_title)
        process_header.addStretch(1)
        self.process_count = QLabel("0 个进程")
        self.process_count.setObjectName("muted")
        process_header.addWidget(self.process_count)
        layout.addLayout(process_header)

        self.model = ProcessTableModel(self.app, self)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.setSortingEnabled(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setCornerButtonEnabled(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        header.resizeSection(1, 180)
        header.resizeSection(2, 130)
        header.resizeSection(3, 75)
        header.setSortIndicatorShown(True)
        header.setSectionsClickable(True)
        header.sectionClicked.connect(self._sort_by)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.table.verticalScrollBar().valueChanged.connect(self._on_scroll)
        layout.addWidget(self.table, 2)
        self._update_sort_indicator()

    def _new_plot(self, title: str) -> pg.PlotWidget:
        plot = pg.PlotWidget()
        plot.setBackground("#181818")
        plot.setTitle(title, color="#c9c9c9", size="8pt")
        plot.showGrid(x=True, y=True, alpha=0.18)
        plot.setMenuEnabled(False)
        plot.setMouseEnabled(False, False)
        plot.getPlotItem().hideButtons()
        plot.getAxis("left").setTextPen("#9a9a9a")
        plot.getAxis("bottom").setTextPen("#9a9a9a")
        plot.getAxis("left").setPen("#333333")
        plot.getAxis("bottom").setPen("#333333")
        plot.setMinimumHeight(135)
        return plot

    # ------------------------------------------------------------- updates
    def update_snapshot(
        self,
        snapshot: MetricSnapshot,
        hot_pids: frozenset[int],
        *,
        force: bool = False,
    ) -> None:
        self._update_cards(snapshot)
        self._append_data(snapshot)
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

    def update_vram(self, sample: VRAMSample | None) -> None:
        self.vram_card.update_sample(sample)
        self._update_gpu_card(sample)

    def update_sensors(self, sample: SensorSample | None) -> None:
        self._last_sensor = sample
        self._update_temp_card(sample)
        self._update_power_card()

    def update_power(self, scan: PowerPlanScan | None) -> None:
        self._power_scan = scan
        self._update_power_card()

    def _dismiss_vram_banner(self) -> None:
        self.app.dismiss_vram_banner()

    def _update_cards(self, snapshot: MetricSnapshot) -> None:
        cpu_color = (
            "#ff6b6b"
            if snapshot.cpu_percent >= 90
            else "#ffb74d"
            if snapshot.cpu_percent >= 75
            else "#4cc9f0"
        )
        self.cpu_card.update(
            format_percent(snapshot.cpu_percent),
            f"{len(snapshot.per_cpu)} 核 · CPU 1 秒采样",
            cpu_color,
        )
        mem_color = (
            "#ff6b6b"
            if snapshot.memory_percent >= 90
            else "#ffb74d"
            if snapshot.memory_percent >= 75
            else "#80ed99"
        )
        commit = (
            format_percent(snapshot.commit_percent)
            if snapshot.commit_percent is not None
            else "N/A"
        )
        self.mem_card.update(
            format_percent(snapshot.memory_percent),
            f"{format_bytes(snapshot.memory_used)} / {format_bytes(snapshot.memory_total)}"
            f" · 提交 {commit}",
            mem_color,
        )
        disk = self._system_disk(snapshot)
        if disk is None:
            self.disk_card.update("N/A", "没有可用的固定磁盘信息")
        else:
            self.disk_card.update(
                format_bytes(disk.free),
                f"{disk.mountpoint} · 已用 {disk.percent:.0f}% / {format_bytes(disk.total)}"
                f" · R {format_bytes(snapshot.disk_read_bps, per_second=True)}",
            )

    def _update_gpu_card(self, sample: VRAMSample | None) -> None:
        if sample is None or not sample.available:
            self.gpu_card.update("不可用", "未检测到可读取显存的 GPU")
            return
        used = sample.dedicated_used_mb
        total = sample.dedicated_total_mb
        if used is None:
            self.gpu_card.update("不可用", "显存已用不可读")
            return
        percent = sample.dedicated_percent
        color = (
            "#ff6b6b"
            if percent is not None and percent >= 90
            else "#ffb74d"
            if percent is not None and percent >= 75
            else "#b8b8ff"
        )
        if total and total > 0 and percent is not None:
            self.gpu_card.update(
                f"{percent:.1f}%",
                f"{used:.0f} / {total:.0f} MB 专用显存",
                color,
            )
        else:
            self.gpu_card.update(f"{used:.0f} MB", "显存总量不可用", color)

    def _update_temp_card(self, sample: SensorSample | None) -> None:
        if sample is None or sample.max_temp_c is None:
            self.temp_card.update("不可用", "没有可读的温度传感器")
            return
        celsius = sample.max_temp_c
        color = "#ff6b6b" if celsius > 90 else "#ffb74d" if celsius > 80 else "#f4a261"
        gpu = f"GPU {sample.gpu_temp_c:.0f}°C" if sample.gpu_temp_c is not None else "GPU 不可用"
        cpu = f"CPU {sample.cpu_temp_c:.0f}°C" if sample.cpu_temp_c is not None else "CPU 不可用"
        self.temp_card.update(f"{celsius:.0f}°C", f"{gpu} · {cpu}", color)

    def _update_power_card(self) -> None:
        scan = self._power_scan
        if scan is None:
            self.power_card.update("未读取", "电源计划列表尚未读取")
            return
        if not scan.available or scan.active_plan is None:
            self.power_card.update("不可用", "无法读取当前电源计划")
            return
        battery = self._last_sensor.battery if self._last_sensor is not None else None
        if battery is not None and battery.present:
            percent = f"{battery.percent:.0f}%" if battery.percent is not None else "未知"
            state = "接通电源" if battery.plugged else "电池供电"
            sub = f"{percent} · {state}"
        else:
            sub = f"已注册 {len(scan.plans)} 个计划"
        self.power_card.update(scan.active_plan.name, sub, "#ffd166")

    @staticmethod
    def _system_disk(snapshot: MetricSnapshot) -> Any:
        drive = (os.environ.get("SystemDrive") or "C:").lower().rstrip("\\")
        for disk in snapshot.disks:
            if disk.mountpoint.lower().rstrip("\\") == drive:
                return disk
        return snapshot.disks[0] if snapshot.disks else None

    def _append_data(self, snapshot: MetricSnapshot) -> None:
        self._cpu_hist.append(snapshot.cpu_percent)
        self._mem_hist.append(snapshot.memory_percent)
        self._commit_hist.append(snapshot.commit_percent)
        if snapshot.disk_updated_at != self._last_disk_ts:
            self._last_disk_ts = snapshot.disk_updated_at
            self._read_hist.append(snapshot.disk_read_bps)
            self._write_hist.append(snapshot.disk_write_bps)
        self._last_per_cpu = list(snapshot.per_cpu)

    def _draw_charts(self) -> None:
        self.cpu_curve.setData(list(self._cpu_hist))
        self.mem_curve.setData(list(self._mem_hist))
        commit_values = [
            float("nan") if value is None else value for value in self._commit_hist
        ]
        self.commit_curve.setData(commit_values)
        read_values = [value / 1024 / 1024 for value in self._read_hist]
        write_values = [value / 1024 / 1024 for value in self._write_hist]
        self.read_curve.setData(read_values)
        self.write_curve.setData(write_values)
        max_rate = max(max(read_values, default=0), max(write_values, default=0), 1.0)
        self.disk_plot.setYRange(0, max_rate * 1.15, padding=0)
        self._draw_cores(self._last_per_cpu)

    def _draw_cores(self, values: list[float]) -> None:
        values = values or [0.0]
        if self._core_bar is not None:
            self.core_plot.removeItem(self._core_bar)
            self._core_bar = None
        xs = list(range(len(values)))
        colors = [
            "#ff6b6b"
            if value >= 90
            else "#ffb74d"
            if value >= 75
            else "#4cc9f0"
            for value in values
        ]
        self._core_bar = pg.BarGraphItem(
            x=xs,
            height=values,
            width=0.72,
            brushes=[pg.mkBrush(color) for color in colors],
        )
        self.core_plot.addItem(self._core_bar)
        ticks = [(index, f"C{index}") for index in xs]
        if len(ticks) > 20:
            ticks = [tick for tick in ticks if tick[0] % 2 == 0]
        self.core_plot.getAxis("bottom").setTicks([ticks])
        self.core_plot.setXRange(-0.5, len(values) - 0.5, padding=0)

    # ------------------------------------------------------------- process
    def _sort_by(self, column: int) -> None:
        self._scroll_hold_until = 0.0
        self._render_timer.stop()
        self.model.sort_by(column)
        self._update_sort_indicator()
        self._update_process_count()

    def _update_sort_indicator(self) -> None:
        self.table.horizontalHeader().setSortIndicator(
            self.model.sort_column,
            Qt.SortOrder.DescendingOrder
            if self.model.sort_reverse
            else Qt.SortOrder.AscendingOrder,
        )

    def _on_scroll(self, _value: int) -> None:
        if self._updating_table:
            return
        self._scroll_hold_until = time.monotonic() + 1.2
        self._render_timer.start(1200)

    def _render_processes(self, *, force: bool = False) -> None:
        if not force and time.monotonic() < self._scroll_hold_until:
            if not self._render_timer.isActive():
                self._render_timer.start(1200)
            return
        selected_pid = self._selected_pid()
        self._updating_table = True
        try:
            self.model.set_processes(self._processes, self._hot_pids)
        finally:
            self._updating_table = False
        if selected_pid is not None:
            row = self.model.row_for_pid(selected_pid)
            if row is not None:
                self.table.selectRow(row)
        self._update_process_count()

    def _update_process_count(self) -> None:
        count_text = f"{self.model.total} 个进程 · 显示 {self.model.rowCount()} 个"
        if self.process_count.text() != count_text:
            self.process_count.setText(count_text)

    def _selected_pid(self) -> int | None:
        index = self.table.currentIndex()
        if not index.isValid():
            return None
        return self.model.pid_at(index.row())

    def _context_menu(self, position: QPoint) -> None:
        row = self.table.rowAt(position.y())
        pid = self.model.pid_at(row)
        if pid is None:
            return
        process = self._by_pid.get(pid)
        if process is None:
            return
        self.table.selectRow(row)
        menu = QMenu(self)
        if process.is_system:
            action = menu.addAction("系统进程：不允许调整优先级")
            action.setEnabled(False)
        else:
            hot = "（持续高 CPU）" if pid in self._hot_pids else ""
            menu.addAction(f"降低优先级{hot}…", self._lower_selected_priority)
        menu.addSeparator()
        menu.addAction("复制 PID", lambda: QApplication.clipboard().setText(str(pid)))
        menu.addAction(
            "复制路径",
            lambda: QApplication.clipboard().setText(process.exe or ""),
        )
        menu.exec(self.table.viewport().mapToGlobal(position))

    def _lower_selected_priority(self) -> None:
        pid = self._selected_pid()
        if pid is None:
            return
        process = self._by_pid.get(pid)
        if process is None:
            return
        if process.is_system:
            QMessageBox.information(self, "受保护", "系统进程不允许调整优先级。")
            return
        text = (
            f"将把 PID {pid}（{process.name}）的优先级降为“低于正常”。\n\n"
            "影响：系统繁忙时该进程会更晚获得 CPU，可能变慢；不会终止进程。\n"
            "可在“回滚中心”恢复原优先级。\n\n继续？"
        )
        if QMessageBox.question(self, "确认降低优先级", text) != QMessageBox.StandardButton.Yes:
            return
        self.app.run_background(
            lambda: self.app.priority_manager.lower(pid, process.name),
            self._on_priority_done,
            status_message="正在调整进程优先级…",
        )

    def _on_priority_done(self, result: ActionResult) -> None:
        if result.ok:
            QMessageBox.information(self, "完成", result.message)
        else:
            QMessageBox.warning(self, "未能修改", result.message)
        self.app.refresh_operations()


class StartupWidget(QWidget):
    def __init__(self, app: "QtWinPulse") -> None:
        super().__init__()
        self.app = app
        self.items: dict[str, StartupItem] = {}
        self._scan_result: StartupScanResult | None = None
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        top = QHBoxLayout()
        title = QLabel("启动项管理")
        title.setObjectName("section")
        top.addWidget(title)
        top.addStretch(1)
        self.scan_button = QPushButton("扫描启动项")
        self.scan_button.clicked.connect(self.scan)
        top.addWidget(self.scan_button)
        self.toggle_button = QPushButton("启用 / 禁用选中")
        self.toggle_button.setEnabled(False)
        self.toggle_button.clicked.connect(self.toggle_selected)
        top.addWidget(self.toggle_button)
        layout.addLayout(top)
        self.summary = QLabel("尚未扫描。计划任务枚举可能需要几秒钟。")
        self.summary.setObjectName("muted")
        layout.addWidget(self.summary)

        self.tree = SortableTreeWidget()
        self.tree.setColumnCount(7)
        self.tree.setHeaderLabels(
            ["名称", "来源", "发布者", "状态", "保护", "建议", "命令 / 路径"]
        )
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        header.resizeSection(0, 190)
        header.resizeSection(1, 190)
        header.resizeSection(2, 150)
        self.tree.itemSelectionChanged.connect(self._on_select)
        layout.addWidget(self.tree, 1)
        self.detail = QLabel("选择一项查看详情。受保护项不会提供禁用操作。")
        self.detail.setWordWrap(True)
        self.detail.setObjectName("muted")
        layout.addWidget(self.detail)
        self.warnings = QLabel("")
        self.warnings.setWordWrap(True)
        self.warnings.setStyleSheet("color: #e0a84b;")
        layout.addWidget(self.warnings)

    def scan(self) -> None:
        if self.app.is_busy:
            QMessageBox.information(self, "请稍候", "已有后台任务正在执行。")
            return
        self.scan_button.setEnabled(False)
        self.summary.setText("正在枚举注册表、启动文件夹和登录计划任务…")
        started = self.app.run_background(
            self.app.startup.scan,
            self._on_scan_done,
            on_error=self._on_scan_error,
            status_message="正在扫描启动项…",
        )
        if not started:
            self.scan_button.setEnabled(True)

    def _on_scan_error(self, error: Exception) -> None:
        self.scan_button.setEnabled(True)
        self.summary.setText("扫描失败。")
        QMessageBox.critical(self, "扫描启动项失败", str(error))

    def _on_scan_done(self, result: StartupScanResult) -> None:
        self.scan_button.setEnabled(True)
        self._scan_result = result
        self.items = {item.item_id: item for item in result.items}
        self.tree.clear()
        for item in result.items:
            node = QTreeWidgetItem(
                [
                    item.name,
                    item.source,
                    item.publisher,
                    "启用" if item.enabled else "禁用",
                    "受保护" if item.protected else "可修改",
                    "建议禁用" if item.recommended_disable else "—",
                    shorten_path(item.command, 140),
                ]
            )
            node.setData(0, Qt.ItemDataRole.UserRole, item.item_id)
            color = None
            if item.protected:
                color = "#8b8b8b"
            elif item.recommended_disable:
                color = "#ffb74d"
            elif not item.enabled:
                color = "#8b8b8b"
            if color:
                for column in range(7):
                    node.setForeground(column, _brush(color))
            self.tree.addTopLevelItem(node)
        self.tree.apply_sort()
        protected = sum(1 for item in result.items if item.protected)
        recommended = sum(1 for item in result.items if item.recommended_disable)
        self.summary.setText(
            f"共 {len(result.items)} 项 · 受保护 {protected} 项 · "
            f"建议关注 {recommended} 项。禁用不会删除原始条目。"
        )
        self.warnings.setText("；".join(result.warnings) if result.warnings else "")
        self.toggle_button.setEnabled(False)
        self.detail.setText("选择一项查看详情。")
        self.app.refresh_health()

    def _current_item(self) -> StartupItem | None:
        current = self.tree.currentItem()
        if current is None:
            return None
        return self.items.get(str(current.data(0, Qt.ItemDataRole.UserRole)))

    def _on_select(self) -> None:
        item = self._current_item()
        if item is None:
            self.toggle_button.setEnabled(False)
            return
        note = "受保护，禁止修改" if item.protected else "可修改"
        if item.requires_admin and not self.app.admin:
            note += "；可能需要管理员权限"
        extra = ""
        if item.recommended_disable:
            extra = f"\n建议：{item.recommendation_reason}"
        if item.protection_reason:
            extra += f"\n保护原因：{item.protection_reason}"
        self.detail.setText(
            f"{item.name} · {item.source}\n"
            f"发布者：{item.publisher} · 状态：{'启用' if item.enabled else '禁用'} · {note}\n"
            f"目标：{item.target_path or '（无法解析）'}\n"
            f"命令：{item.command}{extra}"
        )
        self.toggle_button.setEnabled(not item.protected)
        self.toggle_button.setText("禁用选中项" if item.enabled else "启用选中项")

    def toggle_selected(self) -> None:
        item = self._current_item()
        if item is None:
            return
        if item.protected:
            QMessageBox.information(self, "受保护", f"该项不可修改：{item.protection_reason}")
            return
        if item.requires_admin and not self.app.admin:
            QMessageBox.information(
                self,
                "需要管理员权限",
                "该操作可能需要管理员权限。请使用右上角“以管理员身份重启”后再试。",
            )
            return
        target = not item.enabled
        method = (
            "通过任务计划程序修改该登录任务的状态。"
            if item.kind == "scheduled_task"
            else "修改 StartupApproved 审批位，不删除原始条目。"
        )
        text = (
            f"{'禁用' if not target else '启用'}“{item.name}”？\n\n"
            f"{method}\n"
            "操作会写入 SQLite 日志，并可在“回滚中心”恢复到修改前状态。"
        )
        if QMessageBox.question(self, "确认修改启动项", text) != QMessageBox.StandardButton.Yes:
            return
        self.toggle_button.setEnabled(False)
        self.app.run_background(
            lambda: self.app.startup.set_enabled(item, target),
            self._on_toggle_done,
            on_error=self._on_toggle_error,
            status_message="正在修改启动项…",
        )

    def _on_toggle_error(self, error: Exception) -> None:
        self.toggle_button.setEnabled(True)
        QMessageBox.critical(self, "修改启动项失败", str(error))

    def _on_toggle_done(self, result: ActionResult) -> None:
        if not result.ok:
            self.toggle_button.setEnabled(True)
            QMessageBox.warning(self, "未能修改", result.message)
            return
        item = self._current_item()
        current = self.tree.currentItem()
        if item is not None and current is not None and "enabled" in result.details:
            item.enabled = bool(result.details["enabled"])
            current.setText(3, "启用" if item.enabled else "禁用")
            self._on_select()
        self.app.refresh_operations()
        QMessageBox.information(self, "完成", result.message)


class CleanupWidget(QWidget):
    def __init__(self, app: "QtWinPulse") -> None:
        super().__init__()
        self.app = app
        self.scan_result: CleanupScan | None = None
        self._checks: dict[str, QCheckBox] = {}
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        top = QHBoxLayout()
        title = QLabel("磁盘清理")
        title.setObjectName("section")
        top.addWidget(title)
        top.addStretch(1)
        self.scan_button = QPushButton("扫描")
        self.scan_button.clicked.connect(self.scan)
        top.addWidget(self.scan_button)
        self.select_button = QPushButton("选择推荐项")
        self.select_button.clicked.connect(self.select_recommended)
        top.addWidget(self.select_button)
        self.clean_button = QPushButton("清理选中项…")
        self.clean_button.setObjectName("danger")
        self.clean_button.clicked.connect(self.execute_clean)
        top.addWidget(self.clean_button)
        layout.addLayout(top)

        options = QHBoxLayout()
        self.restore_check = QCheckBox(
            "清理前尝试创建系统还原点（需管理员；失败会中止清理）"
        )
        options.addWidget(self.restore_check)
        options.addStretch(1)
        self.selected_label = QLabel("尚未扫描")
        self.selected_label.setObjectName("muted")
        options.addWidget(self.selected_label)
        layout.addLayout(options)
        self.progress_label = QLabel("")
        self.progress_label.setStyleSheet("color: #8fb8d8;")
        layout.addWidget(self.progress_label)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.content = QWidget()
        self.content.setStyleSheet("background: #141414;")
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(4, 4, 4, 4)
        self.content_layout.setSpacing(4)
        self.content_layout.addStretch(1)
        self.scroll.setWidget(self.content)
        layout.addWidget(self.scroll, 1)

    def set_progress(self, message: str) -> None:
        self.progress_label.setText(message)

    def scan(self) -> None:
        if self.app.is_busy:
            QMessageBox.information(self, "请稍候", "已有后台任务正在执行。")
            return
        self.scan_button.setEnabled(False)
        self.clean_button.setEnabled(False)
        self.progress_label.setText("正在扫描缓存目录…")
        started = self.app.run_background(
            lambda: self.app.cleaner.scan(cancel_event=self.app.cancel_event),
            self._on_scan_done,
            on_error=self._on_scan_error,
            status_message="正在扫描磁盘缓存…",
        )
        if not started:
            self.scan_button.setEnabled(True)
            self.clean_button.setEnabled(True)

    def _on_scan_error(self, error: Exception) -> None:
        self.scan_button.setEnabled(True)
        self.clean_button.setEnabled(True)
        self.progress_label.setText("扫描失败。")
        QMessageBox.critical(self, "扫描失败", str(error))

    def _clear_rows(self) -> None:
        while self.content_layout.count() > 1:
            item = self.content_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._checks.clear()

    def _on_scan_done(self, result: CleanupScan) -> None:
        self.scan_result = result
        self.scan_button.setEnabled(True)
        self.clean_button.setEnabled(True)
        self.progress_label.setText("；".join(result.warnings) if result.warnings else "扫描完成。")
        self._clear_rows()
        for category in result.categories:
            self._add_row(category)
        self._update_summary()

    def _add_row(self, category: CleanupCategory) -> None:
        row = QFrame()
        row.setObjectName("cleanupRow")
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(10, 8, 12, 8)
        check = QCheckBox()
        check.setChecked(category.default_selected)
        check.stateChanged.connect(lambda _state: self._update_summary())
        row_layout.addWidget(check, 0, Qt.AlignmentFlag.AlignTop)
        text_layout = QVBoxLayout()
        text_layout.setSpacing(2)
        name = QLabel(category.name)
        name.setStyleSheet("font-size: 13px; font-weight: 700; color: #e8e8e8;")
        notes = QLabel(category.notes)
        notes.setWordWrap(True)
        notes.setObjectName("muted")
        path = QLabel(shorten_path(category.path_summary, 120))
        path.setStyleSheet("color: #6f6f6f; font-size: 10px;")
        text_layout.addWidget(name)
        text_layout.addWidget(notes)
        text_layout.addWidget(path)
        row_layout.addLayout(text_layout, 1)
        risk_color = {"低": "#4c9a6a", "中": "#b8862f", "高": "#b34b4b"}.get(
            category.risk, "#555555"
        )
        risk = QLabel(f"风险 {category.risk}")
        risk.setStyleSheet(
            f"background: {risk_color}; color: white; border-radius: 4px; padding: 2px 6px;"
        )
        row_layout.addWidget(risk, 0, Qt.AlignmentFlag.AlignTop)
        size = QLabel(format_bytes(category.total_bytes))
        size.setStyleSheet("font-size: 13px; font-weight: 700;")
        size.setMinimumWidth(80)
        size.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row_layout.addWidget(size, 0, Qt.AlignmentFlag.AlignTop)
        mode = QLabel(f"{category.mode_label}\n{category.file_count} 个文件")
        mode.setObjectName("muted")
        mode.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        mode.setMinimumWidth(150)
        row_layout.addWidget(mode, 0)
        self._checks[category.key] = check
        self.content_layout.insertWidget(self.content_layout.count() - 1, row)

    def select_recommended(self) -> None:
        if self.scan_result is None:
            return
        for category in self.scan_result.categories:
            check = self._checks.get(category.key)
            if check is not None:
                check.setChecked(category.default_selected)
        self._update_summary()

    def _selected_categories(self) -> list[CleanupCategory]:
        if self.scan_result is None:
            return []
        return [
            category
            for category in self.scan_result.categories
            if self._checks.get(category.key) is not None
            and self._checks[category.key].isChecked()
        ]

    def _update_summary(self) -> None:
        selected = self._selected_categories()
        total = sum(category.total_bytes for category in selected)
        self.selected_label.setText(
            f"已选 {len(selected)} 项 · 预计处理 {format_bytes(total)}"
        )

    def execute_clean(self) -> None:
        if self.scan_result is None:
            QMessageBox.information(self, "尚未扫描", "请先扫描磁盘缓存。")
            return
        selected = self._selected_categories()
        if not selected:
            QMessageBox.information(self, "未选择", "请至少选择一个清理类别。")
            return
        if self.app.is_busy:
            QMessageBox.information(self, "请稍候", "已有后台任务正在执行。")
            return
        if self.restore_check.isChecked() and not self.app.admin:
            QMessageBox.information(
                self,
                "需要管理员权限",
                "创建系统还原点需要管理员权限。请先以管理员身份重启，或取消该选项。",
            )
            return
        admin_categories = [
            category.name for category in selected if category.requires_admin
        ]
        if admin_categories and not self.app.admin:
            text = (
                "以下类别通常需要管理员权限：\n"
                + "\n".join(f"· {name}" for name in admin_categories)
                + "\n\n仍要尝试吗？失败的文件会被跳过并写入日志。"
            )
            if QMessageBox.question(self, "权限提示", text) != QMessageBox.StandardButton.Yes:
                return
        lines = [
            f"已选择 {len(selected)} 个类别，预计处理 {format_bytes(sum(c.total_bytes for c in selected))}：",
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
        if self.restore_check.isChecked():
            lines.append("· 将先尝试创建系统还原点；若失败，清理会中止。")
        if (
            QMessageBox.question(self, "确认清理", "\n".join(lines) + "\n\n继续执行？")
            != QMessageBox.StandardButton.Yes
        ):
            return
        keys = [category.key for category in selected]
        self.clean_button.setEnabled(False)
        self.scan_button.setEnabled(False)
        self.progress_label.setText("正在清理…")
        started = self.app.run_background(
            lambda: self.app.cleaner.clean(
                keys,
                create_restore_point=self.restore_check.isChecked(),
                progress=lambda message: self.app.progress_queue.put(message),
                cancel_event=self.app.cancel_event,
            ),
            self._on_clean_done,
            on_error=self._on_clean_error,
            status_message="正在清理磁盘缓存…",
        )
        if not started:
            self.clean_button.setEnabled(True)
            self.scan_button.setEnabled(True)

    def _on_clean_error(self, error: Exception) -> None:
        self.clean_button.setEnabled(True)
        self.scan_button.setEnabled(True)
        self.progress_label.setText("清理失败。")
        QMessageBox.critical(self, "清理失败", str(error))

    def _on_clean_done(self, report: CleanupReport) -> None:
        self.clean_button.setEnabled(True)
        self.scan_button.setEnabled(True)
        self.app.refresh_operations()
        self.progress_label.setText(report.message)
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
            QMessageBox.warning(self, "清理已取消", "\n".join(lines))
        elif report.ok:
            QMessageBox.information(self, "清理完成", "\n".join(lines))
        else:
            QMessageBox.warning(self, "清理有错误", "\n".join(lines))


class RollbackWidget(QWidget):
    def __init__(self, app: "QtWinPulse") -> None:
        super().__init__()
        self.app = app
        self.operations: dict[int, dict[str, Any]] = {}
        self._build()
        self.refresh()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        top = QHBoxLayout()
        title = QLabel("回滚中心")
        title.setObjectName("section")
        top.addWidget(title)
        top.addStretch(1)
        refresh_button = QPushButton("刷新")
        refresh_button.clicked.connect(self.refresh)
        top.addWidget(refresh_button)
        self.purge_button = QPushButton("彻底删除隔离区")
        self.purge_button.setObjectName("danger")
        self.purge_button.setEnabled(False)
        self.purge_button.clicked.connect(self.purge_selected)
        top.addWidget(self.purge_button)
        self.restore_button = QPushButton("还原选中")
        self.restore_button.setEnabled(False)
        self.restore_button.clicked.connect(self.restore_selected)
        top.addWidget(self.restore_button)
        layout.addLayout(top)
        self.info = QLabel(
            "只显示仍可还原的操作。启动项可恢复审批位，隔离区文件可移回原位置。"
        )
        self.info.setObjectName("muted")
        layout.addWidget(self.info)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("筛选操作或目标…")
        self.filter_edit.textChanged.connect(self._apply_filter)
        layout.addWidget(self.filter_edit)

        self.tree = SortableTreeWidget()
        self.tree.setColumnCount(6)
        self.tree.setHeaderLabels(["ID", "时间", "操作", "目标", "大小", "状态"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        header.resizeSection(1, 150)
        header.resizeSection(2, 140)
        header.resizeSection(4, 120)
        self.tree.itemSelectionChanged.connect(self._on_select)
        layout.addWidget(self.tree, 1)
        self.detail = QLabel("选择一条可还原操作。")
        self.detail.setWordWrap(True)
        self.detail.setObjectName("muted")
        layout.addWidget(self.detail)

    def refresh(self) -> None:
        try:
            operations = self.app.db.list_operations(
                limit=500, reversible_only=True, include_rolled_back=False
            )
        except Exception as exc:
            self.info.setText(f"读取日志失败：{exc}")
            return
        self.operations = {int(operation["id"]): operation for operation in operations}
        self.tree.clear()
        for operation in operations:
            item = QTreeWidgetItem(
                [
                    str(operation["id"]),
                    format_timestamp(operation["created_at"]),
                    action_label(operation["action"]),
                    shorten_path(str(operation["target"]), 85),
                    format_bytes(operation["size_bytes"]),
                    "可还原",
                ]
            )
            item.setData(0, Qt.ItemDataRole.UserRole, int(operation["id"]))
            if operation["action"] == "cleanup.quarantine":
                for column in range(6):
                    item.setForeground(column, _brush("#8fd3ff"))
            self.tree.addTopLevelItem(item)
        self.tree.apply_sort()
        self.info.setText(
            f"{len(operations)} 条可还原操作。启动项恢复审批位；隔离区文件移回原位置；"
            "进程优先级恢复到修改前。"
        )
        self.restore_button.setEnabled(False)
        self.purge_button.setEnabled(False)
        self.detail.setText("选择一条可还原操作。")
        self._apply_filter()

    def _apply_filter(self) -> None:
        query = self.filter_edit.text().strip().casefold()
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            text = " ".join(item.text(column) for column in range(6)).casefold()
            item.setHidden(bool(query and query not in text))

    def _current_operation(self) -> dict[str, Any] | None:
        item = self.tree.currentItem()
        if item is None:
            return None
        return self.operations.get(int(item.data(0, Qt.ItemDataRole.UserRole)))

    def _on_select(self) -> None:
        operation = self._current_operation()
        if operation is None:
            self.restore_button.setEnabled(False)
            self.purge_button.setEnabled(False)
            return
        quarantine = operation["action"] == "cleanup.quarantine"
        self.restore_button.setEnabled(True)
        self.purge_button.setEnabled(quarantine)
        detail = (
            f"{action_label(operation['action'])} · {operation['target']}\n"
            f"时间：{format_timestamp(operation['created_at'])} · "
            f"记录大小：{format_bytes(operation['size_bytes'])} · "
            f"状态：{operation['status']}\n"
            f"说明：{json.dumps(operation.get('details') or {}, ensure_ascii=False)[:900]}"
        )
        if quarantine:
            detail += "\n提示：还原后原位置若已存在同名文件，会保留在隔离区。"
        self.detail.setText(detail)

    def restore_selected(self) -> None:
        operation = self._current_operation()
        if operation is None:
            return
        if (
            QMessageBox.question(
                self,
                "确认还原",
                f"还原“{action_label(operation['action'])}”对“{operation['target']}”的修改？",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        self.restore_button.setEnabled(False)
        self.app.run_background(
            lambda: self.app.rollback_operation(operation),
            self._on_restore_done,
            on_error=self._on_restore_error,
            status_message="正在还原操作…",
        )

    def _on_restore_error(self, error: Exception) -> None:
        self.restore_button.setEnabled(True)
        QMessageBox.critical(self, "还原失败", str(error))

    def _on_restore_done(self, result: ActionResult) -> None:
        self.refresh()
        self.app.refresh_operations()
        if result.ok:
            QMessageBox.information(self, "还原完成", result.message)
        else:
            QMessageBox.warning(self, "未能完全还原", result.message)

    def purge_selected(self) -> None:
        operation = self._current_operation()
        if operation is None or operation["action"] != "cleanup.quarantine":
            return
        if (
            QMessageBox.question(
                self,
                "彻底删除隔离区",
                "这会永久删除隔离区中的文件，释放磁盘空间，且无法再还原。\n\n确定继续？",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        self.purge_button.setEnabled(False)
        self.restore_button.setEnabled(False)
        self.app.run_background(
            lambda: self.app.purge_quarantine_operation(operation),
            self._on_purge_done,
            on_error=self._on_purge_error,
            status_message="正在清除隔离区…",
        )

    def _on_purge_error(self, error: Exception) -> None:
        self.purge_button.setEnabled(True)
        QMessageBox.critical(self, "清除失败", str(error))

    def _on_purge_done(self, result: ActionResult) -> None:
        self.refresh()
        self.app.refresh_operations()
        if result.ok:
            freed = result.details.get("freed_bytes", 0)
            QMessageBox.information(
                self, "已清除", f"{result.message}\n释放：{format_bytes(freed)}"
            )
        else:
            QMessageBox.warning(self, "清除有错误", result.message)


class LogWidget(QWidget):
    def __init__(self, app: "QtWinPulse") -> None:
        super().__init__()
        self.app = app
        self.operations: dict[int, dict[str, Any]] = {}
        self._build()
        self.refresh()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        top = QHBoxLayout()
        title = QLabel("操作日志")
        title.setObjectName("section")
        top.addWidget(title)
        top.addStretch(1)
        refresh_button = QPushButton("刷新")
        refresh_button.clicked.connect(self.refresh)
        top.addWidget(refresh_button)
        csv_button = QPushButton("导出 CSV")
        csv_button.clicked.connect(lambda: self.export("csv"))
        top.addWidget(csv_button)
        json_button = QPushButton("导出 JSON")
        json_button.clicked.connect(lambda: self.export("json"))
        top.addWidget(json_button)
        layout.addLayout(top)
        self.info = QLabel("")
        self.info.setObjectName("muted")
        layout.addWidget(self.info)

        splitter = QSplitter(Qt.Orientation.Vertical)
        self.tree = SortableTreeWidget()
        self.tree.setColumnCount(8)
        self.tree.setHeaderLabels(
            ["ID", "时间", "操作", "目标", "状态", "处理", "释放", "可回滚"]
        )
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        header = self.tree.header()
        for column in (0, 4, 5, 6, 7):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.resizeSection(1, 150)
        header.resizeSection(2, 130)
        self.tree.itemSelectionChanged.connect(self._on_select)
        splitter.addWidget(self.tree)
        self.details = QTextEdit()
        self.details.setReadOnly(True)
        self.details.setFont(QFont("Consolas", 9))
        self.details.setPlainText("选择一条日志查看详情。")
        splitter.addWidget(self.details)
        splitter.setSizes([360, 220])
        layout.addWidget(splitter, 1)

    def refresh(self) -> None:
        try:
            operations = self.app.db.list_operations(limit=1000)
        except Exception as exc:
            self.info.setText(f"读取日志失败：{exc}")
            return
        self.operations = {int(operation["id"]): operation for operation in operations}
        self.tree.clear()
        for operation in operations:
            item = QTreeWidgetItem(
                [
                    str(operation["id"]),
                    format_timestamp(operation["created_at"]),
                    action_label(operation["action"]),
                    shorten_path(str(operation["target"]), 80),
                    operation["status"],
                    format_bytes(operation["size_bytes"]),
                    format_bytes(operation["freed_bytes"]),
                    "是" if operation["recoverable"] else "否",
                ]
            )
            item.setData(0, Qt.ItemDataRole.UserRole, int(operation["id"]))
            self.tree.addTopLevelItem(item)
        self.tree.apply_sort()
        reversible = sum(1 for operation in operations if operation["recoverable"])
        self.info.setText(
            f"共 {len(operations)} 条操作 · 可回滚 {reversible} 条 · 数据文件：{DB_PATH}"
        )

    def _on_select(self) -> None:
        item = self.tree.currentItem()
        if item is None:
            return
        operation = self.operations.get(int(item.data(0, Qt.ItemDataRole.UserRole)))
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
        self.details.setPlainText(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str)
        )

    def export(self, fmt: str) -> None:
        extension = ".csv" if fmt == "csv" else ".json"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出操作日志",
            f"winpulse-operations-{time.strftime('%Y%m%d-%H%M%S')}{extension}",
            "CSV (*.csv)" if fmt == "csv" else "JSON (*.json)",
        )
        if not path:
            return
        self.app.run_background(
            lambda: self.app.db.export_operations(path, fmt),
            lambda count: QMessageBox.information(
                self, "导出完成", f"已导出 {count} 条日志到：\n{path}"
            ),
            status_message="正在导出操作日志…",
        )


class SettingsDialog(QDialog):
    def __init__(self, app: "QtWinPulse") -> None:
        super().__init__(app)
        self.app = app
        self.setWindowTitle("设置")
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        title = QLabel("监控与建议阈值")
        title.setObjectName("section")
        layout.addWidget(title)
        form = QFormLayout()
        self.memory_threshold = QDoubleSpinBox()
        self.memory_threshold.setRange(10, 99)
        self.memory_threshold.setSuffix(" %")
        self.memory_threshold.setValue(app.config.memory_threshold_percent)
        form.addRow("内存建议阈值", self.memory_threshold)
        self.sustain = QDoubleSpinBox()
        self.sustain.setRange(5, 3600)
        self.sustain.setSuffix(" 秒")
        self.sustain.setValue(app.config.memory_sustain_seconds)
        form.addRow("持续高于阈值的时间", self.sustain)
        self.process_threshold = QDoubleSpinBox()
        self.process_threshold.setRange(1, 100)
        self.process_threshold.setSuffix(" %")
        self.process_threshold.setValue(app.config.process_cpu_threshold)
        form.addRow("进程高 CPU 阈值", self.process_threshold)
        self.process_samples = QSpinBox()
        self.process_samples.setRange(2, 60)
        self.process_samples.setValue(app.config.process_cpu_samples)
        form.addRow("进程连续采样次数", self.process_samples)
        self.history_interval = QSpinBox()
        self.history_interval.setRange(5, 300)
        self.history_interval.setSuffix(" 秒")
        self.history_interval.setValue(app.config.history_sample_seconds)
        form.addRow("历史采样间隔", self.history_interval)
        self.retention = QSpinBox()
        self.retention.setRange(1, 365)
        self.retention.setSuffix(" 天")
        self.retention.setValue(app.config.history_retention_days)
        form.addRow("历史保留天数", self.retention)
        self.max_rows = QSpinBox()
        self.max_rows.setRange(20, 500)
        self.max_rows.setValue(app.config.max_process_rows)
        form.addRow("进程表最大显示行数", self.max_rows)
        self.alert_enabled = QCheckBox("启用只读告警提示")
        self.alert_enabled.setChecked(app.alert_engine.rules.enabled)
        form.addRow("告警", self.alert_enabled)
        self.alert_cpu = QDoubleSpinBox()
        self.alert_cpu.setRange(1, 100)
        self.alert_cpu.setSuffix(" %")
        self.alert_cpu.setValue(app.alert_engine.rules.cpu_percent)
        form.addRow("CPU 告警阈值", self.alert_cpu)
        self.alert_memory = QDoubleSpinBox()
        self.alert_memory.setRange(1, 100)
        self.alert_memory.setSuffix(" %")
        self.alert_memory.setValue(app.alert_engine.rules.memory_percent)
        form.addRow("内存告警阈值", self.alert_memory)
        self.alert_disk = QDoubleSpinBox()
        self.alert_disk.setRange(1, 50)
        self.alert_disk.setSuffix(" % 剩余")
        self.alert_disk.setValue(app.alert_engine.rules.disk_free_percent)
        form.addRow("磁盘低空间告警", self.alert_disk)
        self.alert_temp = QDoubleSpinBox()
        self.alert_temp.setRange(30, 120)
        self.alert_temp.setSuffix(" °C")
        self.alert_temp.setValue(app.alert_engine.rules.gpu_temp_c)
        form.addRow("GPU 温度告警", self.alert_temp)
        layout.addLayout(form)
        note = QLabel(
            "提示：内存建议只是提示，不会自动操作。\n"
            "历史采样间隔与保留天数在下次启动时完全生效。"
        )
        note.setObjectName("muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        save = QPushButton("保存")
        save.setObjectName("primary")
        save.clicked.connect(self.save)
        buttons.addWidget(save)
        layout.addLayout(buttons)

    def save(self) -> None:
        try:
            config = AppConfig(
                memory_threshold_percent=self.memory_threshold.value(),
                memory_sustain_seconds=self.sustain.value(),
                process_cpu_threshold=self.process_threshold.value(),
                process_cpu_samples=self.process_samples.value(),
                history_sample_seconds=self.history_interval.value(),
                history_retention_days=self.retention.value(),
                max_process_rows=self.max_rows.value(),
            )
            config.validate()
            config.save()
        except OSError as exc:
            QMessageBox.critical(self, "保存失败", str(exc))
            return
        self.app.config = config
        self.app.advisor.set_threshold(
            config.memory_threshold_percent, config.memory_sustain_seconds
        )
        self.app.cpu_tracker.set_threshold(
            config.process_cpu_threshold, config.process_cpu_samples
        )
        self.app.history.interval_seconds = config.history_sample_seconds
        rules = self.app.alert_engine.rules
        rules.enabled = self.alert_enabled.isChecked()
        rules.cpu_percent = self.alert_cpu.value()
        rules.memory_percent = self.alert_memory.value()
        rules.disk_free_percent = self.alert_disk.value()
        rules.gpu_temp_c = self.alert_temp.value()
        rules.validate()
        try:
            self.app.alert_engine.save()
        except OSError as exc:
            QMessageBox.critical(self, "告警设置保存失败", str(exc))
        self.app.dashboard._render_processes(force=True)
        QMessageBox.information(
            self, "已保存", "设置已保存。部分历史设置将在下次启动时完全生效。"
        )
        self.accept()


class HealthSummaryCard(QFrame):
    """Aggregate-only health strip.  It contains no score and no logic."""

    def __init__(self, app: "QtWinPulse", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.app = app
        self.setObjectName("healthSummary")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        title = QLabel("健康摘要（只读）")
        title.setObjectName("healthTitle")
        layout.addWidget(title)
        self._last_signature: tuple[Any, ...] | None = None
        self._button_list: list[QPushButton] = []
        for index in range(8):
            button = QPushButton("—")
            button.setMinimumWidth(92)
            button.setToolTip("对应模块数据尚未就绪")
            button.setProperty("segment", "last" if index == 7 else "true")
            divider = "" if index == 7 else "border-right: 1px solid #4a4a4a;"
            button.setStyleSheet(
                "QPushButton { background: #242424; color: #888888; "
                "border: 0; " + divider + " border-radius: 0; "
                "margin: 0; padding: 7px 8px; }"
                "QPushButton:hover { background: #3a3a3a; }"
            )
            layout.addWidget(button, 1)
            self._button_list.append(button)

    def update_items(self, items: list[HealthItem]) -> None:
        signature = tuple(
            (item.key, item.label, item.value, item.status, item.severity, item.target)
            for item in items
        )
        if signature == self._last_signature:
            return
        self._last_signature = signature
        for index, (button, item) in enumerate(zip(self._button_list, items)):
            text = f"{item.label} {item.value}"
            if item.status != "正常" and item.status not in text:
                text += f" · {item.status}"
            button.setText(text)
            button.setToolTip(item.detail or item.status)
            color = {
                SEVERITY_NONE: "#2f6b46",
                SEVERITY_YELLOW: "#8a6a1a",
                SEVERITY_RED: "#8a3b3b",
                SEVERITY_GRAY: "#333333",
            }.get(item.severity, "#333333")
            text_color = "#e0e0e0" if item.severity != SEVERITY_GRAY else "#888888"
            divider = "" if index == len(items) - 1 else "border-right: 1px solid #4a4a4a;"
            button.setStyleSheet(
                f"QPushButton {{ background: {color}; color: {text_color}; "
                f"border: 0; {divider} border-radius: 0; margin: 0; padding: 7px 8px; }}"
                "QPushButton:hover { background: #3a3a3a; }"
            )
            try:
                button.clicked.disconnect()
            except TypeError:
                pass
            button.clicked.connect(
                lambda _checked=False, target=item.target: self.app.on_health_target(target)
            )


class ServiceWidget(QWidget):
    def __init__(self, app: "QtWinPulse") -> None:
        super().__init__()
        self.app = app
        self.items: dict[str, ServiceItem] = {}
        self.scan_result: ServiceScanResult | None = None
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        top = QHBoxLayout()
        title = QLabel("服务（只读视图 + 逐项启动类型）")
        title.setObjectName("section")
        top.addWidget(title)
        top.addStretch(1)
        self.scan_button = QPushButton("扫描服务")
        self.scan_button.clicked.connect(self.scan)
        top.addWidget(self.scan_button)
        self.dependency_button = QPushButton("查看依赖")
        self.dependency_button.setEnabled(False)
        self.dependency_button.clicked.connect(self.show_dependencies)
        top.addWidget(self.dependency_button)
        self.modify_button = QPushButton("改为手动…")
        self.modify_button.setObjectName("danger")
        self.modify_button.setEnabled(False)
        self.modify_button.clicked.connect(self.modify_selected)
        top.addWidget(self.modify_button)
        layout.addLayout(top)
        self.summary = QLabel(
            "仅列出非 Microsoft 发布者、当前运行且启动类型为自动/手动的服务。"
            "默认不选中任何服务，不提供批量操作；不会停止或启动服务。"
        )
        self.summary.setObjectName("muted")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        self.tree = SortableTreeWidget()
        self.tree.setColumnCount(7)
        self.tree.setHeaderLabels(
            ["服务名", "显示名", "发布者", "启动类型", "状态", "建议", "路径"]
        )
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.tree.header()
        for column in (0, 1, 2, 3, 4, 5):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        header.resizeSection(0, 200)
        header.resizeSection(1, 220)
        header.resizeSection(2, 150)
        header.resizeSection(3, 80)
        header.resizeSection(4, 70)
        header.resizeSection(5, 140)
        self.tree.itemSelectionChanged.connect(self._on_select)
        layout.addWidget(self.tree, 1)
        self.detail = QLabel("选择一项查看详情；修改前会再次确认。")
        self.detail.setWordWrap(True)
        self.detail.setObjectName("muted")
        layout.addWidget(self.detail)

    def scan(self) -> None:
        if self.app.is_busy:
            QMessageBox.information(self, "请稍候", "已有后台任务正在执行。")
            return
        self.scan_button.setEnabled(False)
        self.summary.setText("正在读取服务配置和发布者信息…")
        started = self.app.run_background(
            self.app.service_manager.scan,
            self._on_scan_done,
            on_error=self._on_scan_error,
            status_message="正在扫描服务…",
        )
        if not started:
            self.scan_button.setEnabled(True)

    def _on_scan_error(self, error: Exception) -> None:
        self.scan_button.setEnabled(True)
        QMessageBox.critical(self, "服务扫描失败", str(error))

    def _on_scan_done(self, result: ServiceScanResult) -> None:
        self.scan_button.setEnabled(True)
        self.scan_result = result
        self.items = {item.name: item for item in result.items}
        self.tree.clear()
        for item in result.items:
            node = QTreeWidgetItem(
                [
                    item.name,
                    item.display_name,
                    item.publisher,
                    "自动" if item.start_type == "automatic" else "手动",
                    "运行中",
                    item.suggestion,
                    shorten_path(item.binpath, 110),
                ]
            )
            node.setData(0, Qt.ItemDataRole.UserRole, item.name)
            color = None
            if item.suggestion == PROTECT:
                color = "#ffb74d"
            elif item.suggestion == MANUAL:
                color = "#8fd3ff"
            if color:
                for column in range(7):
                    node.setForeground(column, _brush(color))
            self.tree.addTopLevelItem(node)
        self.tree.apply_sort()
        manuallable = sum(
            1
            for item in result.items
            if item.suggestion == MANUAL and item.start_type == "automatic"
        )
        self.summary.setText(
            f"共 {len(result.items)} 项 · 建议改为手动 {manuallable} 项 · "
            "默认无选择；不会停止/启动服务。"
        )
        self.modify_button.setEnabled(False)
        self.dependency_button.setEnabled(False)
        self.detail.setText("选择一项查看详情；修改前会再次确认。")
        self.app.refresh_health()

    def _current_item(self) -> ServiceItem | None:
        current = self.tree.currentItem()
        if current is None:
            return None
        return self.items.get(str(current.data(0, Qt.ItemDataRole.UserRole)))

    def _on_select(self) -> None:
        item = self._current_item()
        if item is None:
            self.modify_button.setEnabled(False)
            return
        self.detail.setText(
            f"{item.display_name}（{item.name}）\n"
            f"发布者：{item.publisher} · 当前：{'自动' if item.start_type == 'automatic' else '手动'} · 运行中\n"
            f"建议：{item.suggestion}" + (f"（{item.reason}）" if item.reason else "")
            + f"\n路径：{item.binpath}"
        )
        self.modify_button.setEnabled(item.start_type == "automatic")
        self.modify_button.setText("改为手动…" if item.start_type == "automatic" else "已是手动")
        self.dependency_button.setEnabled(True)

    def show_dependencies(self) -> None:
        item = self._current_item()
        if item is None:
            return
        if self.app.is_busy:
            QMessageBox.information(self, "请稍候", "已有后台任务正在执行。")
            return
        self.detail.setText("正在读取服务依赖关系…")
        self.app.run_background(
            lambda: query_dependencies(item.name),
            self._on_dependencies,
            on_error=lambda error: self.detail.setText(f"依赖读取失败：{error}"),
            status_message="正在读取服务依赖…",
        )

    def _on_dependencies(self, deps: ServiceDependencies) -> None:
        if not deps.available:
            self.detail.setText(f"依赖读取失败：{deps.error}")
            return
        required = "、".join(deps.required) or "无"
        dependents = "、".join(deps.dependents) or "无"
        self.detail.setText(
            f"{deps.display_name}（{deps.name}）· {deps.status}\n"
            f"依赖的服务：{required}\n"
            f"依赖此服务的服务：{dependents}\n"
            "以上为只读关系；不会停止或修改任何服务。"
        )

    def modify_selected(self) -> None:
        item = self._current_item()
        if item is None or item.start_type != "automatic":
            return
        if not self.app.admin:
            QMessageBox.information(
                self,
                "需要管理员权限",
                "修改服务启动类型需要管理员权限。请先以管理员身份重启。",
            )
            return
        first = (
            f"将把“{item.display_name}”（{item.name}）从自动改为手动。\n\n"
            "不会停止或重启该服务；下次系统启动时才应用新启动类型。\n"
            "操作会写入日志，可在回滚中心恢复原启动类型。\n\n继续？"
        )
        if QMessageBox.question(self, "确认修改服务", first) != QMessageBox.StandardButton.Yes:
            return
        if item.suggestion == PROTECT:
            second = (
                f"该服务被标记为“{PROTECT}”：{item.reason or '可能影响系统功能'}。\n\n"
                "把它改为手动可能导致音频、网络、安全或其他依赖功能异常。\n"
                "确定仍要修改吗？"
            )
            if (
                QMessageBox.warning(
                    self, "高风险确认", second,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                != QMessageBox.StandardButton.Yes
            ):
                return
        self.modify_button.setEnabled(False)
        self.app.run_background(
            lambda: self.app.service_manager.set_to_manual(item),
            self._on_modify_done,
            on_error=self._on_modify_error,
            status_message="正在修改服务启动类型…",
        )

    def _on_modify_error(self, error: Exception) -> None:
        self.modify_button.setEnabled(True)
        QMessageBox.critical(self, "修改服务失败", str(error))

    def _on_modify_done(self, result: ActionResult) -> None:
        if not result.ok:
            self.modify_button.setEnabled(True)
            QMessageBox.warning(self, "未能修改", result.message)
            return
        item = self._current_item()
        current = self.tree.currentItem()
        if item is not None and current is not None:
            item.start_type = "manual"
            current.setText(3, "手动")
            self._on_select()
        self.app.refresh_operations()
        self.app.refresh_health()
        QMessageBox.information(self, "完成", result.message)


class TaskViewWidget(QWidget):
    def __init__(self, app: "QtWinPulse") -> None:
        super().__init__()
        self.app = app
        self.items: dict[str, Any] = {}
        self.scan_result: ScheduledTaskScan | None = None
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        top = QHBoxLayout()
        title = QLabel("计划任务（只读）")
        title.setObjectName("section")
        top.addWidget(title)
        top.addStretch(1)
        scan = QPushButton("扫描计划任务")
        scan.clicked.connect(self.scan)
        top.addWidget(scan)
        open_button = QPushButton("在任务计划程序中打开")
        open_button.clicked.connect(self.open_scheduler)
        top.addWidget(open_button)
        layout.addLayout(top)
        self.summary = QLabel(
            "只展示登录时、系统启动时或空闲时触发的任务；不提供启用、禁用或删除操作。"
        )
        self.summary.setObjectName("muted")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        self.tree = SortableTreeWidget()
        self.tree.setColumnCount(7)
        self.tree.setHeaderLabels(
            ["任务名", "路径", "发布者", "触发器", "上次运行", "上次结果", "状态"]
        )
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        header = self.tree.header()
        for column in (0, 1, 2, 3, 4, 5, 6):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
        header.resizeSection(0, 300)
        header.resizeSection(1, 160)
        header.resizeSection(2, 150)
        header.resizeSection(3, 130)
        header.resizeSection(4, 150)
        header.resizeSection(5, 150)
        header.resizeSection(6, 80)
        layout.addWidget(self.tree, 1)
        note = QLabel(
            "任务计划程序会打开系统 MMC 管理单元；本页仅提供只读查询和跳转，不修改任务。"
        )
        note.setObjectName("muted")
        note.setWordWrap(True)
        layout.addWidget(note)

    def scan(self) -> None:
        if self.app.is_busy:
            QMessageBox.information(self, "请稍候", "已有后台任务正在执行。")
            return
        self.summary.setText("正在读取计划任务、触发器和上次运行结果…")
        started = self.app.run_background(
            self.app.task_manager.scan,
            self._on_scan_done,
            on_error=self._on_scan_error,
            status_message="正在扫描计划任务…",
        )
        if not started:
            self.summary.setText("扫描未启动。")

    def _on_scan_error(self, error: Exception) -> None:
        QMessageBox.critical(self, "计划任务扫描失败", str(error))

    def _on_scan_done(self, result: ScheduledTaskScan) -> None:
        self.scan_result = result
        self.tree.clear()
        self.items.clear()
        for item in result.items:
            key = f"{item.path}{item.name}"
            self.items[key] = item
            node = QTreeWidgetItem(
                [
                    item.name,
                    item.path,
                    item.publisher,
                    item.trigger_label,
                    item.last_run_label,
                    item.result_label,
                    item.state_label,
                ]
            )
            node.setData(0, Qt.ItemDataRole.UserRole, key)
            if item.is_microsoft:
                for column in range(7):
                    node.setForeground(column, _brush("#8b8b8b"))
            self.tree.addTopLevelItem(node)
        self.tree.apply_sort()
        warnings = "；".join(result.warnings)
        self.summary.setText(
            f"共 {len(result.items)} 项；只读。"
            + (f" 警告：{warnings}" if warnings else "")
        )
        self.app.refresh_health()

    def open_scheduler(self) -> None:
        ok, message = open_task_scheduler()
        if not ok:
            QMessageBox.warning(self, "无法打开", message)


class SensorsWidget(QWidget):
    def __init__(self, app: "QtWinPulse") -> None:
        super().__init__()
        self.app = app
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        top = QHBoxLayout()
        title = QLabel("温度 / 风扇 / 电池（只读）")
        title.setObjectName("section")
        top.addWidget(title)
        top.addStretch(1)
        layout.addLayout(top)
        self.note = QLabel(
            "本工具不提供风扇控制，温度数据依赖硬件传感器，部分机器可能不可用。"
            "CPU/主板/风扇传感器首版未启用；GPU 温度复用显存模块的 NVML/ADLX。"
        )
        self.note.setObjectName("muted")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)

        temp_card = QFrame()
        temp_card.setObjectName("card")
        grid = QGridLayout(temp_card)
        grid.setContentsMargins(14, 10, 14, 10)
        self.cpu_temp = self._sensor_row(grid, 0, "CPU 温度")
        self.gpu_temp = self._sensor_row(grid, 1, "GPU 温度")
        self.board_temp = self._sensor_row(grid, 2, "主板温度")
        self.disk_temp = self._sensor_row(grid, 3, "磁盘温度")
        self.fan_rpm = self._sensor_row(grid, 4, "风扇转速")
        layout.addWidget(temp_card)

        self.battery_card = QFrame()
        self.battery_card.setObjectName("card")
        battery_layout = QGridLayout(self.battery_card)
        battery_layout.setContentsMargins(14, 10, 14, 10)
        battery_title = QLabel("电池")
        battery_title.setStyleSheet("font-size: 14px; font-weight: 700;")
        battery_layout.addWidget(battery_title, 0, 0, 1, 2)
        self.battery_state = self._sensor_label(battery_layout, 1, "当前状态")
        self.battery_remaining = self._sensor_label(battery_layout, 2, "剩余时间")
        self.battery_health = self._sensor_label(battery_layout, 3, "健康度")
        self.battery_cycles = self._sensor_label(battery_layout, 4, "循环次数")
        self.battery_power = self._sensor_label(battery_layout, 5, "放电功率")
        self.battery_capacity = self._sensor_label(battery_layout, 6, "容量（满充 / 设计）")
        self.battery_source = self._sensor_label(battery_layout, 7, "数据来源")
        self.battery_card.setVisible(False)
        layout.addWidget(self.battery_card)
        layout.addStretch(1)
        self.source = QLabel("等待传感器采样…")
        self.source.setObjectName("muted")
        layout.addWidget(self.source)

    @staticmethod
    def _sensor_row(grid: QGridLayout, row: int, title: str) -> QLabel:
        label = QLabel(title)
        label.setObjectName("muted")
        value = QLabel("不可用")
        value.setStyleSheet("font-size: 14px; font-weight: 600;")
        grid.addWidget(label, row, 0)
        grid.addWidget(value, row, 1)
        grid.setColumnStretch(1, 1)
        return value

    @staticmethod
    def _sensor_label(grid: QGridLayout, row: int, title: str) -> QLabel:
        label = QLabel(title)
        label.setObjectName("muted")
        value = QLabel("不可用")
        grid.addWidget(label, row, 0)
        grid.addWidget(value, row, 1)
        grid.setColumnStretch(1, 1)
        return value

    @staticmethod
    def _temp_text(value: float | None) -> str:
        return f"{value:.0f} °C" if value is not None else "不可用"

    def update_sample(self, sample: SensorSample | None) -> None:
        if sample is None:
            return
        self.cpu_temp.setText(self._temp_text(sample.cpu_temp_c))
        self.gpu_temp.setText(self._temp_text(sample.gpu_temp_c))
        self.board_temp.setText(self._temp_text(sample.motherboard_temp_c))
        self.disk_temp.setText(self._temp_text(sample.disk_temp_c))
        self.fan_rpm.setText(f"{sample.fan_rpm} RPM" if sample.fan_rpm is not None else "不可用")
        battery = sample.battery
        if battery.present:
            self.battery_card.setVisible(True)
            plug = "接通电源" if battery.plugged else "电池供电"
            percent = f"{battery.percent:.0f}%" if battery.percent is not None else "未知"
            self.battery_state.setText(f"{percent} · {plug}")
            if battery.plugged:
                remaining = "接通电源"
            elif battery.seconds_left is None:
                remaining = "未知"
            else:
                hours, remainder = divmod(max(0, battery.seconds_left), 3600)
                minutes = remainder // 60
                remaining = f"{hours} 小时 {minutes} 分"
            self.battery_remaining.setText(remaining)
            if battery.health_percent is None:
                self.battery_health.setText("设计容量不可用")
            else:
                self.battery_health.setText(f"{battery.health_percent:.1f}%")
            self.battery_cycles.setText(
                f"{battery.cycle_count} 次" if battery.cycle_count is not None else "不可用"
            )
            self.battery_power.setText(
                f"{battery.discharge_w:.1f} W"
                if battery.discharge_w is not None
                else "不可用"
            )
            full = (
                f"{battery.full_charge_mwh:.0f} mWh"
                if battery.full_charge_mwh is not None
                else "不可用"
            )
            design = (
                f"{battery.design_mwh:.0f} mWh"
                if battery.design_mwh is not None
                else "不可用"
            )
            self.battery_capacity.setText(f"{full} / {design}")
            self.battery_source.setText(battery.source)
        else:
            self.battery_card.setVisible(False)
        errors = "；".join(sample.errors)
        self.source.setText("数据源：" + sample.source + (f" · {errors}" if errors else ""))


class NetworkWidget(QWidget):
    def __init__(self, app: "QtWinPulse") -> None:
        super().__init__()
        self.app = app
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        top = QHBoxLayout()
        title = QLabel("网络诊断（只读）")
        title.setObjectName("section")
        top.addWidget(title)
        top.addStretch(1)
        refresh = QPushButton("刷新连接")
        refresh.clicked.connect(self.refresh_connections)
        top.addWidget(refresh)
        latency = QPushButton("测试延迟")
        latency.clicked.connect(self.test_latency)
        top.addWidget(latency)
        layout.addLayout(top)
        self.info = QLabel(
            "仅展示连接、DNS 和网关延迟，不修改网络配置，不承诺改善网络性能。"
            "部分进程名需要管理员权限；连接仍会显示。"
        )
        self.info.setObjectName("muted")
        self.info.setWordWrap(True)
        layout.addWidget(self.info)

        splitter = QSplitter(Qt.Orientation.Vertical)
        connections_box = QWidget()
        connections_layout = QVBoxLayout(connections_box)
        connections_layout.setContentsMargins(0, 0, 0, 0)
        self.connections_summary = QLabel("尚未读取连接。")
        self.connections_summary.setObjectName("muted")
        connections_layout.addWidget(self.connections_summary)
        self.tree = SortableTreeWidget()
        self.tree.setColumnCount(6)
        self.tree.setHeaderLabels(
            ["协议", "本地地址:端口", "远端地址:端口", "状态", "PID", "进程名"]
        )
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        header = self.tree.header()
        for column in (0, 3, 4):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for column in (1, 2, 5):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
        header.resizeSection(1, 220)
        header.resizeSection(2, 220)
        header.resizeSection(5, 180)
        connections_layout.addWidget(self.tree, 1)
        splitter.addWidget(connections_box)

        latency_box = QWidget()
        latency_layout = QVBoxLayout(latency_box)
        latency_layout.setContentsMargins(0, 0, 0, 0)
        self.latency_summary = QLabel("尚未测试延迟。")
        self.latency_summary.setObjectName("muted")
        latency_layout.addWidget(self.latency_summary)
        self.latency_tree = SortableTreeWidget()
        self.latency_tree.setColumnCount(5)
        self.latency_tree.setHeaderLabels(["类型", "目标", "状态", "延迟", "丢包"])
        self.latency_tree.setRootIsDecorated(False)
        self.latency_tree.setUniformRowHeights(True)
        self.latency_tree.setAlternatingRowColors(True)
        latency_header = self.latency_tree.header()
        latency_header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        latency_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        latency_header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        latency_header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        latency_header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        latency_header.resizeSection(1, 200)
        latency_layout.addWidget(self.latency_tree, 1)
        splitter.addWidget(latency_box)
        splitter.setSizes([480, 200])
        layout.addWidget(splitter, 1)

    def refresh_connections(self) -> None:
        if self.app.is_busy:
            QMessageBox.information(self, "请稍候", "已有后台任务正在执行。")
            return
        self.connections_summary.setText("正在读取系统连接…")
        if not self.app.run_background(
            self.app.network_diag.list_connections,
            self._on_connections,
            on_error=self._on_error,
            status_message="正在读取网络连接…",
        ):
            self.connections_summary.setText("连接读取未启动。")

    def _on_error(self, error: Exception) -> None:
        self.connections_summary.setText(f"网络诊断失败：{error}")
        self.latency_summary.setText("延迟测试未执行。")

    def _on_connections(self, scan: ConnectionScan) -> None:
        self.tree.clear()
        for item in scan.items:
            node = QTreeWidgetItem(
                [
                    item.protocol,
                    item.local,
                    item.remote,
                    item.status,
                    str(item.pid) if item.pid is not None else "—",
                    item.process_name,
                ]
            )
            if item.process_name in ("需要更高权限", "进程已退出"):
                for column in range(6):
                    node.setForeground(column, _brush("#ffb74d"))
            self.tree.addTopLevelItem(node)
        self.tree.ensure_sort(5, Qt.SortOrder.AscendingOrder)
        warnings = "；".join(scan.warnings)
        self.connections_summary.setText(
            f"共 {len(scan.items)} 条连接，按进程名分组。"
            + (f" 提示：{warnings}" if warnings else "")
        )

    def test_latency(self) -> None:
        if self.app.is_busy:
            QMessageBox.information(self, "请稍候", "已有后台任务正在执行。")
            return
        self.latency_summary.setText("正在测试网关和 DNS 延迟（每项超时 5 秒）…")
        if not self.app.run_background(
            self.app.network_diag.measure_latency,
            self._on_latency,
            on_error=self._on_error,
            status_message="正在测试网络延迟…",
        ):
            self.latency_summary.setText("延迟测试未启动。")

    def _on_latency(self, report: NetworkLatencyReport) -> None:
        self.latency_tree.clear()
        for result in report.results:
            node = QTreeWidgetItem(
                [
                    result.kind,
                    result.target,
                    result.status,
                    f"{result.latency_ms:.1f} ms"
                    if result.latency_ms is not None
                    else "—",
                    f"{result.loss_percent:.0f}%"
                    if result.loss_percent is not None
                    else "—",
                ]
            )
            if result.status == "超时":
                for column in range(5):
                    node.setForeground(column, _brush("#ffb74d"))
            self.latency_tree.addTopLevelItem(node)
        self.latency_tree.ensure_sort(0, Qt.SortOrder.AscendingOrder)
        gateway = report.gateway or "未找到"
        warnings = "；".join(report.warnings)
        self.latency_summary.setText(
            f"默认网关：{gateway} · 只展示结果，不自动推荐 DNS。"
            + (f" 提示：{warnings}" if warnings else "")
        )


class EventLogWidget(QWidget):
    def __init__(self, app: "QtWinPulse") -> None:
        super().__init__()
        self.app = app
        self.scan_result: EventLogScan | None = None
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        top = QHBoxLayout()
        title = QLabel("崩溃事件摘要（只读）")
        title.setObjectName("section")
        top.addWidget(title)
        top.addStretch(1)
        top.addWidget(QLabel("最近"))
        self.days_spin = QSpinBox()
        self.days_spin.setRange(1, 365)
        self.days_spin.setValue(30)
        self.days_spin.setSuffix(" 天")
        top.addWidget(self.days_spin)
        scan = QPushButton("扫描事件")
        scan.clicked.connect(self.scan)
        top.addWidget(scan)
        layout.addLayout(top)
        self.info = QLabel(
            "只汇总 System 日志中 41 / 1001 / 6008（以及可选 1074）事件。"
            "不解析 MEMORY.DMP 或 minidump，不能确定崩溃根因。"
        )
        self.info.setObjectName("muted")
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.tree = SortableTreeWidget()
        self.tree.setColumnCount(6)
        self.tree.setHeaderLabels(
            ["时间", "Event ID", "来源", "级别", "推断类型", "详情"]
        )
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        header.resizeSection(0, 160)
        header.resizeSection(2, 150)
        layout.addWidget(self.tree, 1)
        self.footer = QLabel("尚未扫描。")
        self.footer.setObjectName("muted")
        layout.addWidget(self.footer)

    def scan(self) -> None:
        if self.app.is_busy:
            QMessageBox.information(self, "请稍候", "已有后台任务正在执行。")
            return
        self.footer.setText("正在读取 System 事件日志…")
        if not self.app.run_background(
            lambda: self.app.event_scanner.scan(self.days_spin.value()),
            self._on_scan_done,
            on_error=self._on_error,
            status_message="正在读取崩溃相关事件…",
        ):
            self.footer.setText("事件扫描未启动。")

    def _on_error(self, error: Exception) -> None:
        self.footer.setText(f"事件日志读取失败：{error}")
        self.app.refresh_health()

    def _on_scan_done(self, result: EventLogScan) -> None:
        self.scan_result = result
        self.tree.clear()
        for event in result.items:
            node = QTreeWidgetItem(
                [
                    event.time_text,
                    str(event.event_id),
                    event.source,
                    event.level,
                    event.inferred,
                    event.message[:240],
                ]
            )
            if event.event_id in (41, 1001, 6008):
                for column in range(6):
                    node.setForeground(column, _brush("#ffb74d"))
            self.tree.addTopLevelItem(node)
        self.tree.ensure_sort(0, Qt.SortOrder.DescendingOrder)
        warnings = "；".join(result.warnings)
        self.footer.setText(
            f"最近 {result.days} 天：{len(result.items)} 条相关事件；只读。"
            + (f" 警告：{warnings}" if warnings else "")
        )
        self.app.refresh_health()


class ProcessIOWidget(QWidget):
    def __init__(self, app: "QtWinPulse") -> None:
        super().__init__()
        self.app = app
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        top = QHBoxLayout()
        title = QLabel("进程磁盘 I/O（只读）")
        title.setObjectName("section")
        top.addWidget(title)
        top.addStretch(1)
        sample = QPushButton("采样一次")
        sample.clicked.connect(self.sample)
        top.addWidget(sample)
        layout.addLayout(top)
        self.info = QLabel(
            "仅在你点击时读取一次进程 I/O 计数器；不结束进程，不调整优先级。"
            "部分系统进程可能需要更高权限。"
        )
        self.info.setObjectName("muted")
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.tree = SortableTreeWidget()
        self.tree.setColumnCount(6)
        self.tree.setHeaderLabels(["PID", "进程", "累计读取", "累计写入", "读取速率", "写入速率"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        for column in (2, 3, 4, 5):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.resizeSection(1, 240)
        layout.addWidget(self.tree, 1)

    def sample(self) -> None:
        if self.app.is_busy:
            QMessageBox.information(self, "请稍候", "已有后台任务正在执行。")
            return
        self.info.setText("正在读取进程 I/O…")
        if not self.app.run_background(
            self.app.process_io.sample,
            self._on_sample,
            on_error=lambda error: self.info.setText(f"进程 I/O 读取失败：{error}"),
            status_message="正在读取进程磁盘 I/O…",
        ):
            self.info.setText("采样未启动。")

    def _on_sample(self, sample: ProcessIOSample) -> None:
        self.tree.clear()
        for item in sample.items:
            node = QTreeWidgetItem(
                [
                    str(item.pid),
                    item.name,
                    format_bytes(item.read_bytes),
                    format_bytes(item.write_bytes),
                    format_bytes(item.read_rate, per_second=True) if item.read_rate is not None else "首次采样",
                    format_bytes(item.write_rate, per_second=True) if item.write_rate is not None else "首次采样",
                ]
            )
            self.tree.addTopLevelItem(node)
        self.tree.ensure_sort(2, Qt.SortOrder.DescendingOrder)
        warning = "；".join(sample.warnings)
        self.info.setText(
            f"共 {len(sample.items)} 个进程有 I/O 记录。首次采样只显示累计值；再次采样才计算速率。"
            + (f" 提示：{warning}" if warning else "")
        )


class DiagnosticsWidget(QWidget):
    def __init__(self, app: "QtWinPulse") -> None:
        super().__init__()
        self.app = app
        self.base_dir = Path(DB_PATH).parent / "diagnostics"
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.baseline_path = self.base_dir / "baseline.json"
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        top = QHBoxLayout()
        title = QLabel("诊断快照与对比（只读）")
        title.setObjectName("section")
        top.addWidget(title)
        top.addStretch(1)
        save = QPushButton("保存快照")
        save.clicked.connect(self.save_current)
        top.addWidget(save)
        baseline = QPushButton("保存为基线")
        baseline.clicked.connect(self.save_baseline)
        top.addWidget(baseline)
        compare_base = QPushButton("与基线对比")
        compare_base.clicked.connect(self.compare_baseline)
        top.addWidget(compare_base)
        compare_files = QPushButton("对比两个快照")
        compare_files.clicked.connect(self.compare_files)
        top.addWidget(compare_files)
        layout.addLayout(top)
        self.info = QLabel(
            "快照只包含本工具已经采集到的状态，不修改系统；基线用于发现启动项、服务、计划任务的变化。"
        )
        self.info.setObjectName("muted")
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.tree = SortableTreeWidget()
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(["类别", "项目", "变化", "说明"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.resizeSection(1, 260)
        layout.addWidget(self.tree, 1)

    def _payload(self) -> dict[str, Any]:
        snapshot = self.app._last_snapshot
        startup = self.app.startup_tab._scan_result
        services = self.app.service_tab.scan_result
        tasks = self.app.task_tab.scan_result
        events = self.app.event_tab.scan_result
        power = self.app.power_tab.scan
        sensor = self.app._last_sensor_sample
        disks = []
        if snapshot is not None:
            disks = [
                {"mountpoint": disk.mountpoint, "percent": disk.percent, "free": disk.free}
                for disk in snapshot.disks
            ]
        return {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "system": {
                "cpu_percent": snapshot.cpu_percent if snapshot else None,
                "memory_percent": snapshot.memory_percent if snapshot else None,
                "disks": disks,
            },
            "startup": [
                {
                    "key": item.item_id,
                    "name": item.name,
                    "source": item.source,
                    "enabled": item.enabled,
                    "protected": item.protected,
                }
                for item in (startup.items if startup else [])
            ],
            "services": [
                {
                    "name": item.name,
                    "display_name": item.display_name,
                    "start_type": item.start_type,
                    "status": item.status,
                    "suggestion": item.suggestion,
                }
                for item in (services.items if services else [])
            ],
            "tasks": [
                {
                    "key": f"{item.path}{item.name}",
                    "name": item.name,
                    "path": item.path,
                    "state": item.state,
                    "triggers": item.trigger_label,
                    "last_result": item.last_result,
                }
                for item in (tasks.items if tasks else [])
            ],
            "events": [
                {"event_id": item.event_id, "time": item.time_text, "inferred": item.inferred}
                for item in (events.items if events else [])
            ],
            "power": {
                "active": power.active_plan.name if power and power.active_plan else None,
                "count": len(power.plans) if power else None,
            },
            "sensors": {
                "gpu_temp": sensor.gpu_temp_c if sensor else None,
                "battery_percent": sensor.battery.percent if sensor else None,
                "battery_health": sensor.battery.health_percent if sensor else None,
            },
        }

    def save_current(self) -> None:
        name = f"snapshot-{time.strftime('%Y%m%d-%H%M%S')}.json"
        path = self.base_dir / name
        try:
            save_snapshot(path, self._payload())
        except OSError as exc:
            QMessageBox.critical(self, "保存失败", str(exc))
            return
        self.info.setText(f"已保存快照：{path}")

    def save_baseline(self) -> None:
        try:
            save_snapshot(self.baseline_path, self._payload())
        except OSError as exc:
            QMessageBox.critical(self, "保存基线失败", str(exc))
            return
        self.info.setText(f"基线已保存：{self.baseline_path}")

    def compare_baseline(self) -> None:
        if not self.baseline_path.exists():
            QMessageBox.information(self, "没有基线", "请先保存一个基线快照。")
            return
        try:
            old = load_snapshot(self.baseline_path)
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, "读取基线失败", str(exc))
            return
        self._show_changes(compare_snapshots(old, self._payload()), "基线")

    def compare_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择两个诊断快照", str(self.base_dir), "JSON (*.json)"
        )
        if len(paths) != 2:
            if paths:
                QMessageBox.information(self, "请选择两个文件", "对比需要恰好两个 JSON 快照。")
            return
        try:
            old = load_snapshot(paths[0])
            new = load_snapshot(paths[1])
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, "读取快照失败", str(exc))
            return
        self._show_changes(compare_snapshots(old, new), "两个快照")

    def _show_changes(self, changes: list[DiagnosticChange], source: str) -> None:
        self.tree.clear()
        for change in changes:
            node = QTreeWidgetItem(
                [change.category, change.item, change.change, change.detail]
            )
            if change.change == "新增":
                for column in range(4):
                    node.setForeground(column, _brush("#ffb74d"))
            self.tree.addTopLevelItem(node)
        self.tree.ensure_sort(0, Qt.SortOrder.AscendingOrder)
        self.info.setText(
            f"对比来源：{source} · 变化 {len(changes)} 项。"
            "只展示差异，不自动修改任何启动项、服务或任务。"
        )


class HistoryWidget(QWidget):
    def __init__(self, app: "QtWinPulse") -> None:
        super().__init__()
        self.app = app
        self._loaded = False
        self._metrics: list[dict[str, Any]] = []
        self._extended: list[dict[str, Any]] = []
        self._retry_timer = QTimer(self)
        self._retry_timer.setSingleShot(True)
        self._retry_timer.timeout.connect(self.refresh)
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        top = QHBoxLayout()
        title = QLabel("历史趋势（只读）")
        title.setObjectName("section")
        top.addWidget(title)
        top.addStretch(1)
        self.range_combo = QComboBox()
        for label, hours in (("最近 1 小时", 1), ("最近 24 小时", 24), ("最近 7 天", 168), ("最近 30 天", 720)):
            self.range_combo.addItem(label, hours)
        self.range_combo.setCurrentIndex(1)
        top.addWidget(self.range_combo)
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self.refresh)
        top.addWidget(refresh)
        export = QPushButton("导出 CSV")
        export.clicked.connect(self.export_csv)
        top.addWidget(export)
        layout.addLayout(top)
        self.info = QLabel("历史数据来自 SQLite；只读，不执行任何优化。")
        self.info.setObjectName("muted")
        self.info.setWordWrap(True)
        layout.addWidget(self.info)

        grid = QGridLayout()
        grid.setSpacing(6)
        self.cpu_plot = self._plot("CPU / 内存（%）")
        _add_plot_legend(self.cpu_plot)
        self.cpu_curve = self.cpu_plot.plot(pen=pg.mkPen("#4cc9f0", width=2), name="CPU %")
        self.mem_curve = self.cpu_plot.plot(pen=pg.mkPen("#80ed99", width=2), name="内存 %")
        self.gpu_plot = self._plot("GPU 温度 / 显存（°C / MB）")
        _add_plot_legend(self.gpu_plot)
        self.gpu_temp_curve = self.gpu_plot.plot(pen=pg.mkPen("#f4a261", width=2), name="GPU 温度 °C")
        self.gpu_used_curve = self.gpu_plot.plot(pen=pg.mkPen("#b8b8ff", width=1.5), name="显存 MB")
        self.disk_plot = self._plot("磁盘 I/O（MB/s）")
        _add_plot_legend(self.disk_plot)
        self.read_curve = self.disk_plot.plot(pen=pg.mkPen("#ffd166", width=2), name="读取 MB/s")
        self.write_curve = self.disk_plot.plot(pen=pg.mkPen("#f4a261", width=2), name="写入 MB/s")
        self.battery_plot = self._plot("电池（%）")
        _add_plot_legend(self.battery_plot)
        self.battery_curve = self.battery_plot.plot(pen=pg.mkPen("#80ed99", width=2), name="电量 %")
        self.battery_health_curve = self.battery_plot.plot(pen=pg.mkPen("#b8b8ff", width=1.5), name="健康度 %")
        for plot in (self.cpu_plot, self.gpu_plot, self.disk_plot, self.battery_plot):
            plot.setLabel("bottom", "分钟")
        self.cpu_plot.setLabel("left", "%")
        self.disk_plot.setLabel("left", "MB/s")
        self.battery_plot.setLabel("left", "%")
        grid.addWidget(self.cpu_plot, 0, 0)
        grid.addWidget(self.gpu_plot, 0, 1)
        grid.addWidget(self.disk_plot, 1, 0)
        grid.addWidget(self.battery_plot, 1, 1)
        layout.addLayout(grid, 1)
        self.note = QLabel("尚无历史采样。")
        self.note.setObjectName("muted")
        layout.addWidget(self.note)

    @staticmethod
    def _plot(title: str) -> pg.PlotWidget:
        plot = pg.PlotWidget()
        plot.setBackground("#181818")
        plot.setTitle(title, color="#c9c9c9", size="8pt")
        plot.showGrid(x=True, y=True, alpha=0.18)
        plot.setMenuEnabled(False)
        plot.setMouseEnabled(False, False)
        plot.getPlotItem().hideButtons()
        plot.getAxis("left").setTextPen("#9a9a9a")
        plot.getAxis("bottom").setTextPen("#9a9a9a")
        plot.getAxis("left").setPen("#333333")
        plot.getAxis("bottom").setPen("#333333")
        plot.setMinimumHeight(160)
        return plot

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().showEvent(event)
        if not self._loaded:
            self._loaded = True
            QTimer.singleShot(100, self.refresh)

    def refresh(self) -> None:
        if self.app.is_busy:
            self.info.setText("后台任务运行中，稍后自动刷新历史。")
            if self.isVisible() and not self._retry_timer.isActive():
                self._retry_timer.start(1500)
            return
        self._retry_timer.stop()
        hours = int(self.range_combo.currentData() or 24)
        self.info.setText("正在读取历史数据…")
        if not self.app.run_background(
            lambda: self.app.history_store.query(hours),
            self._on_data,
            on_error=self._on_error,
            status_message="正在读取历史数据…",
        ):
            self.info.setText("历史读取未启动。")

    def _on_error(self, error: Exception) -> None:
        self.info.setText(f"历史读取失败：{error}")

    def _on_data(self, data: tuple[list[dict[str, Any]], list[dict[str, Any]]]) -> None:
        self._metrics, self._extended = data
        if not self._metrics and not self._extended:
            self.info.setText("所选范围没有历史采样。")
            self.note.setText("没有可绘制数据。")
            for curve in (
                self.cpu_curve, self.mem_curve, self.gpu_temp_curve,
                self.gpu_used_curve, self.read_curve, self.write_curve,
                self.battery_curve,
                self.battery_health_curve,
            ):
                curve.setData([], [])
            return
        metric_rows = self._downsample(self._metrics)
        extended_rows = self._downsample(self._extended)
        stamps = [self._stamp(row.get("sampled_at")) for row in metric_rows]
        start = min(stamps) if stamps else 0.0
        x = [(stamp - start) / 60.0 for stamp in stamps]
        self.cpu_curve.setData(x, [row.get("cpu_percent") or 0 for row in metric_rows])
        self.mem_curve.setData(x, [row.get("memory_percent") or 0 for row in metric_rows])
        self.read_curve.setData(
            x, [(row.get("disk_read_bps") or 0) / 1024 / 1024 for row in metric_rows]
        )
        self.write_curve.setData(
            x, [(row.get("disk_write_bps") or 0) / 1024 / 1024 for row in metric_rows]
        )
        ext_stamps = [self._stamp(row.get("sampled_at")) for row in extended_rows]
        if ext_stamps:
            start = min(start, min(ext_stamps))
            ex = [(stamp - start) / 60.0 for stamp in ext_stamps]
            self.gpu_temp_curve.setData(
                ex, [row.get("gpu_temp_c") if row.get("gpu_temp_c") is not None else float("nan") for row in extended_rows]
            )
            self.gpu_used_curve.setData(
                ex, [row.get("gpu_used_mb") if row.get("gpu_used_mb") is not None else float("nan") for row in extended_rows]
            )
            self.battery_curve.setData(
                ex, [row.get("battery_percent") if row.get("battery_percent") is not None else float("nan") for row in extended_rows]
            )
            self.battery_health_curve.setData(
                ex, [row.get("battery_health") if row.get("battery_health") is not None else float("nan") for row in extended_rows]
            )
        else:
            self.gpu_temp_curve.setData([], [])
            self.gpu_used_curve.setData([], [])
            self.battery_curve.setData([], [])
        self.info.setText(
            f"范围：{self.range_combo.currentText()} · "
            f"基础采样 {len(self._metrics)} 条 · 扩展采样 {len(self._extended)} 条"
        )
        self.note.setText("横轴为相对分钟；空段表示该时刻没有采样。只读展示。")

    @staticmethod
    def _downsample(rows: list[dict[str, Any]], maximum: int = 800) -> list[dict[str, Any]]:
        if len(rows) <= maximum:
            return rows
        step = max(1, len(rows) // maximum)
        return rows[::step]

    @staticmethod
    def _stamp(value: Any) -> float:
        try:
            return datetime.fromisoformat(str(value)).timestamp()
        except (TypeError, ValueError, OverflowError):
            return 0.0

    def export_csv(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出历史趋势",
            f"winpulse-history-{time.strftime('%Y%m%d-%H%M%S')}.csv",
            "CSV (*.csv)",
        )
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(["type", "sampled_at", "cpu", "memory", "disk_read", "disk_write", "gpu_temp", "gpu_used_mb", "battery_percent"])
                for row in self._metrics:
                    writer.writerow(["base", row.get("sampled_at"), row.get("cpu_percent"), row.get("memory_percent"), row.get("disk_read_bps"), row.get("disk_write_bps"), "", "", ""])
                for row in self._extended:
                    writer.writerow(["extended", row.get("sampled_at"), "", "", "", "", row.get("gpu_temp_c"), row.get("gpu_used_mb"), row.get("battery_percent")])
        except OSError as exc:
            QMessageBox.critical(self, "导出失败", str(exc))
            return
        QMessageBox.information(self, "导出完成", f"已导出到：\n{path}")


class PowerPlanWidget(QWidget):
    def __init__(self, app: "QtWinPulse") -> None:
        super().__init__()
        self.app = app
        self.scan: PowerPlanScan | None = None
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        top = QHBoxLayout()
        title = QLabel("电源计划（只切换现有计划）")
        title.setObjectName("section")
        top.addWidget(title)
        top.addStretch(1)
        self.current_label = QLabel("当前计划：尚未读取")
        self.current_label.setObjectName("muted")
        top.addWidget(self.current_label)
        layout.addLayout(top)

        row = QHBoxLayout()
        self.combo = QComboBox()
        self.combo.setMinimumWidth(320)
        self.combo.setMaximumWidth(520)
        self.combo.currentIndexChanged.connect(self._on_combo_changed)
        row.addWidget(self.combo, 0)
        row.addStretch(1)
        action_group = QFrame()
        action_group.setObjectName("segmentGroup")
        action_layout = QHBoxLayout(action_group)
        action_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.setSpacing(0)
        refresh = QPushButton("刷新列表")
        refresh.clicked.connect(self.refresh_plans)
        mark_segment(refresh)
        action_layout.addWidget(refresh)
        self.switch_button = QPushButton("切换到所选计划")
        self.switch_button.setObjectName("primary")
        self.switch_button.setEnabled(False)
        self.switch_button.clicked.connect(self.switch_selected)
        mark_segment(self.switch_button, last=True)
        action_layout.addWidget(self.switch_button)
        row.addWidget(action_group)
        layout.addLayout(row)

        self.note = QLabel(
            "本工具只切换现有计划，不修改计划内部设置，不自动切换，不保证性能提升。"
        )
        self.note.setObjectName("muted")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.detail = QLabel("未读取计划列表。")
        self.detail.setObjectName("muted")
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)
        layout.addStretch(1)

    def refresh_plans(self) -> None:
        if self.app.is_busy:
            QMessageBox.information(self, "请稍候", "已有后台任务正在执行。")
            return
        self.note.setText("正在读取电源计划列表…")
        if not self.app.run_background(
            self.app.power_manager.list_plans,
            self._on_plans_loaded,
            on_error=self._on_error,
            status_message="正在读取电源计划列表…",
        ):
            self.note.setText("电源计划列表读取未启动。")

    def _on_error(self, error: Exception) -> None:
        self.note.setText(f"无法读取电源计划列表：{error}")
        self.combo.setEnabled(False)
        self.switch_button.setEnabled(False)

    def _on_plans_loaded(self, scan: PowerPlanScan) -> None:
        self.scan = scan
        self.combo.blockSignals(True)
        self.combo.clear()
        if not scan.available:
            self.combo.blockSignals(False)
            self.combo.setEnabled(False)
            self.switch_button.setEnabled(False)
            self.current_label.setText("当前计划：无法读取")
            warnings = "；".join(scan.warnings)
            self.note.setText(f"无法读取电源计划列表。{warnings}")
            self.detail.setText("模块已降级，其他监控功能不受影响。")
            return
        active_index = 0
        for index, plan in enumerate(scan.plans):
            label = f"{plan.name}（当前）" if plan.active else plan.name
            self.combo.addItem(label, plan.guid)
            if plan.active:
                active_index = index
        self.combo.setCurrentIndex(active_index)
        self.combo.setEnabled(True)
        self.combo.blockSignals(False)
        active = scan.active_plan
        self.current_label.setText(
            f"当前计划：{active.name}" if active else "当前计划：未找到活动标记"
        )
        if len(scan.plans) == 1:
            self.note.setText(
                "当前只检测到一个电源计划。部分计划可能被系统隐藏，"
                "本工具不会自动解锁隐藏计划。"
            )
        else:
            self.note.setText(
                "本工具只切换现有计划，不修改计划内部设置，不自动切换，不保证性能提升。"
            )
        self.detail.setText(
            f"共 {len(scan.plans)} 个已注册计划。切换前会记录当前计划，"
            "成功后可在回滚中心恢复。"
        )
        self.app.dashboard.update_power(scan)
        self._on_combo_changed()

    def _on_combo_changed(self) -> None:
        if self.scan is None:
            self.switch_button.setEnabled(False)
            return
        target_guid = self.combo.currentData()
        active = self.scan.active_plan
        self.switch_button.setEnabled(
            bool(target_guid) and active is not None and target_guid != active.guid
        )

    def switch_selected(self) -> None:
        if self.scan is None:
            return
        guid = self.combo.currentData()
        target = next(
            (plan for plan in self.scan.plans if plan.guid == guid),
            None,
        )
        if target is None:
            return
        if is_high_performance(target):
            battery = (
                self.app._last_sensor_sample.battery
                if self.app._last_sensor_sample is not None
                else None
            )
            if battery is not None and battery.on_battery:
                answer = QMessageBox.question(
                    self,
                    "电池供电提示",
                    "当前为电池供电，高性能计划会显著增加耗电。是否继续？",
                )
                if answer != QMessageBox.StandardButton.Yes:
                    return
        self.switch_button.setEnabled(False)
        if not self.app.run_background(
            lambda: self.app.power_manager.set_active(target),
            self._on_switch_done,
            on_error=self._on_switch_error,
            status_message="正在切换电源计划…",
        ):
            self.switch_button.setEnabled(True)

    def _on_switch_error(self, error: Exception) -> None:
        self.switch_button.setEnabled(True)
        QMessageBox.critical(self, "切换电源计划失败", str(error))

    def _on_switch_done(self, result: ActionResult) -> None:
        self.app.refresh_operations()
        if result.ok:
            QMessageBox.information(self, "电源计划", result.message)
            self.refresh_plans()
            return
        self.switch_button.setEnabled(True)
        if result.details.get("permission"):
            QMessageBox.warning(
                self,
                "需要管理员权限",
                "切换电源计划需要管理员权限，请以管理员身份运行本工具后重试。",
            )
        else:
            QMessageBox.warning(self, "未能切换", result.message)


class QtWinPulse(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        ensure_data_dirs()
        self.config = AppConfig.load()
        self.config.validate()
        self.db = Database(retention_days=self.config.history_retention_days)
        self.history = HistoryRecorder(self.db, self.config.history_sample_seconds)
        self.history_store = HistoryStore()
        self.alert_engine = AlertEngine()
        self.monitor = MonitorService()
        self.startup = StartupManager(self.db)
        self.cleaner = Cleaner(self.db)
        self.memory_optimizer = MemoryOptimizer(self.db)
        self.priority_manager = ProcessPriorityManager(self.db)
        self.service_manager = ServiceManager(self.db)
        self.task_manager = ScheduledTaskManager()
        self.network_diag = NetworkDiagnostics()
        self.process_io = ProcessIOMonitor()
        self.event_scanner = EventLogScanner(days=30)
        self.power_manager = PowerPlanManager(self.db)
        self.vram_monitor = VRAMMonitor(interval=2.0)
        self.vram_advisor = VRAMAdvisor(threshold_percent=85.0, sustain_seconds=30.0)
        self.sensor_monitor = SensorMonitor(self.vram_monitor, interval=5.0)
        self.temp_advisor = TemperatureAdvisor(threshold_c=90.0, sustain_seconds=60.0)
        self.health_summary = HealthSummary()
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
        self._results_queue: queue.Queue[
            tuple[Any, Any, Exception | None, Any]
        ] = queue.Queue()
        self._busy_count = 0
        self._closing = False
        self._settings_open = False
        self._last_snapshot: MetricSnapshot | None = None
        self._last_hot_pids: frozenset[int] = frozenset()
        self._last_vram_sample: VRAMSample | None = None
        self._last_sensor_sample: SensorSample | None = None
        self._vram_suggestion_base: str | None = None
        self._pending_dashboard: tuple[MetricSnapshot, frozenset[int]] | None = None
        self._auto_scan_started = False
        self._window_interacting = False
        self.cancel_event = threading.Event()
        self._interact_timer = QTimer(self)
        self._interact_timer.setSingleShot(True)
        self._interact_timer.timeout.connect(self._end_window_interaction)
        self._build_ui()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(100)
        self._history_timer = QTimer(self)
        self._history_timer.timeout.connect(self._record_extended_history)
        self._history_timer.start(10000)
        self.history.start()
        QTimer.singleShot(120, self.monitor.start)
        QTimer.singleShot(180, self.vram_monitor.start)
        QTimer.singleShot(900, self.sensor_monitor.start)
        QTimer.singleShot(1600, self.auto_scan_all)
        QTimer.singleShot(300, self._bring_to_front)

    # ------------------------------------------------------------------ ui
    def _build_ui(self) -> None:
        self.setWindowTitle(APP_TITLE)
        screen = self.screen()
        available = screen.availableGeometry() if screen else None
        if available is not None:
            width = min(1440, max(1040, available.width() - 80))
            height = min(860, max(680, available.height() - 80))
        else:
            width, height = 1360, 820
        self.resize(width, height)
        self.setMinimumSize(1040, 680)
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(8)

        header = QHBoxLayout()
        brand = QVBoxLayout()
        brand.setSpacing(0)
        title = QLabel("WinPulse")
        title.setObjectName("title")
        subtitle = QLabel("可解释的 Windows 监控与清理 · 不承诺提升性能")
        subtitle.setObjectName("subtitle")
        brand.addWidget(title)
        brand.addWidget(subtitle)
        header.addLayout(brand)
        header.addStretch(1)
        self.busy_label = QLabel("")
        self.busy_label.setStyleSheet("color: #8fb8d8;")
        header.addWidget(self.busy_label)
        action_group = QFrame()
        action_group.setObjectName("segmentGroup")
        action_layout = QHBoxLayout(action_group)
        action_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.setSpacing(0)
        admin_badge = QLabel("管理员" if self.admin else "标准用户")
        admin_badge.setObjectName("badge")
        admin_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        admin_badge.setStyleSheet(
            f"background: {'#2f6b46' if self.admin else '#333333'};"
            "border: 0; border-right: 1px solid #4a4a4a;"
            "border-radius: 0; padding: 7px 12px; color: white;"
        )
        action_layout.addWidget(admin_badge)
        settings = QPushButton("设置")
        settings.clicked.connect(self.open_settings)
        mark_segment(settings)
        action_layout.addWidget(settings)
        if not self.admin:
            elevate = QPushButton("以管理员身份重启")
            elevate.clicked.connect(self.restart_as_admin)
            mark_segment(elevate)
            action_layout.addWidget(elevate)
        quit_button = QPushButton("退出")
        quit_button.setObjectName("danger")
        quit_button.clicked.connect(self.close)
        mark_segment(quit_button, last=True)
        action_layout.addWidget(quit_button)
        header.addWidget(action_group)
        layout.addLayout(header)

        self.banner = QFrame()
        self.banner.setObjectName("banner")
        banner_layout = QHBoxLayout(self.banner)
        banner_layout.setContentsMargins(10, 6, 10, 6)
        self.banner_label = QLabel("")
        self.banner_label.setWordWrap(True)
        self.banner_label.setStyleSheet("color: #f0d28a;")
        banner_layout.addWidget(self.banner_label, 1)
        details = QPushButton("说明")
        details.clicked.connect(self.show_memory_details)
        banner_layout.addWidget(details)
        ignore = QPushButton("忽略")
        ignore.clicked.connect(self.dismiss_banner)
        banner_layout.addWidget(ignore)
        self.banner.setVisible(False)
        layout.addWidget(self.banner)

        self.temp_banner = QFrame()
        self.temp_banner.setObjectName("banner")
        temp_layout = QHBoxLayout(self.temp_banner)
        temp_layout.setContentsMargins(10, 6, 10, 6)
        self.temp_banner_label = QLabel("")
        self.temp_banner_label.setWordWrap(True)
        self.temp_banner_label.setStyleSheet("color: #f0d28a;")
        temp_layout.addWidget(self.temp_banner_label, 1)
        temp_ignore = QPushButton("忽略本次")
        temp_ignore.clicked.connect(self.dismiss_temp_banner)
        temp_layout.addWidget(temp_ignore)
        self.temp_banner.setVisible(False)
        layout.addWidget(self.temp_banner)

        self.alert_banner = QFrame()
        self.alert_banner.setObjectName("banner")
        alert_layout = QHBoxLayout(self.alert_banner)
        alert_layout.setContentsMargins(10, 6, 10, 6)
        self.alert_label = QLabel("")
        self.alert_label.setWordWrap(True)
        self.alert_label.setStyleSheet("color: #f0d28a;")
        alert_layout.addWidget(self.alert_label, 1)
        alert_close = QPushButton("知道了")
        alert_close.clicked.connect(self.dismiss_alert_banner)
        alert_layout.addWidget(alert_close)
        self.alert_banner.setVisible(False)
        layout.addWidget(self.alert_banner)

        self.tabs = SidebarNav()
        self.dashboard = DashboardWidget(self)
        self.history_tab = HistoryWidget(self)
        self.diagnostics_tab = DiagnosticsWidget(self)
        self.startup_tab = StartupWidget(self)
        self.service_tab = ServiceWidget(self)
        self.task_tab = TaskViewWidget(self)
        self.cleanup_tab = CleanupWidget(self)
        self.sensors_tab = SensorsWidget(self)
        self.process_io_tab = ProcessIOWidget(self)
        self.power_tab = PowerPlanWidget(self)
        self.network_tab = NetworkWidget(self)
        self.event_tab = EventLogWidget(self)
        self.rollback_tab = RollbackWidget(self)
        self.log_tab = LogWidget(self)
        self.tabs.addTab(self.dashboard, "主页", "主页", "首")
        self.tabs.addTab(self.history_tab, "历史", "分析", "历")
        self.tabs.addTab(self.diagnostics_tab, "诊断", "分析", "诊")
        self.tabs.addTab(self.startup_tab, "启动项", "系统", "启")
        self.tabs.addTab(self.service_tab, "服务", "系统", "服")
        self.tabs.addTab(self.task_tab, "计划任务", "系统", "任")
        self.tabs.addTab(self.power_tab, "电源计划", "系统", "电")
        self.tabs.addTab(self.cleanup_tab, "磁盘清理", "系统", "清")
        self.tabs.addTab(self.sensors_tab, "传感器", "监控", "感")
        self.tabs.addTab(self.process_io_tab, "进程 I/O", "监控", "IO")
        self.tabs.addTab(self.network_tab, "网络", "监控", "网")
        self.tabs.addTab(self.event_tab, "崩溃事件", "监控", "崩")
        self.tabs.addTab(self.rollback_tab, "回滚中心", "操作", "滚")
        self.tabs.addTab(self.log_tab, "操作日志", "操作", "志")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        layout.addWidget(self.tabs, 1)

        footer = QHBoxLayout()
        self.status_label = QLabel("正在启动监控…")
        self.status_label.setObjectName("muted")
        footer.addWidget(self.status_label)
        footer.addStretch(1)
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
        render_mode = "OpenGL" if _USE_OPENGL else "软件渲染"
        db_label = QLabel(
            f"v{APP_VERSION} · 图表 {render_mode} · "
            f"本地 SQLite：{shorten_path(str(DB_PATH), 46)}{source_note}"
        )
        db_label.setObjectName("muted")
        footer.addWidget(db_label)
        layout.addLayout(footer)
        self.refresh_operations()

    def _bring_to_front(self) -> None:
        if self._closing:
            return
        self.show()
        self.raise_()
        self.activateWindow()

    # -------------------------------------------------------------- polling
    def _record_extended_history(self) -> None:
        if self._closing:
            return
        plan = None
        if self.power_tab.scan is not None and self.power_tab.scan.active_plan is not None:
            plan = self.power_tab.scan.active_plan.name
        try:
            self.history_store.record(
                self._last_vram_sample, self._last_sensor_sample, plan
            )
        except Exception:
            # History is diagnostic only; never break monitoring for it.
            pass

    def _tick(self) -> None:
        if self._closing:
            return
        latest: MetricSnapshot | None = None
        while True:
            try:
                snapshot = self.monitor.queue.get_nowait()
            except queue.Empty:
                break
            self.history.offer(snapshot)
            latest = snapshot
        if latest is not None:
            self._on_snapshot(latest)
        latest_vram: VRAMSample | None = None
        while True:
            try:
                latest_vram = self.vram_monitor.queue.get_nowait()
            except queue.Empty:
                break
        if latest_vram is not None:
            self._on_vram_sample(latest_vram)
        latest_sensor: SensorSample | None = None
        while True:
            try:
                latest_sensor = self.sensor_monitor.queue.get_nowait()
            except queue.Empty:
                break
        if latest_sensor is not None:
            self._on_sensor_sample(latest_sensor)
        self._check_alerts()
        self.refresh_health()
        self._handle_results()
        self._handle_progress()

    def _on_vram_sample(self, sample: VRAMSample) -> None:
        self._last_vram_sample = sample
        self.dashboard.update_vram(sample)
        suggestion = self.vram_advisor.observe(sample)
        if suggestion is not None:
            self._vram_suggestion_base = suggestion.message
            self.dashboard.vram_banner_label.setText(
                suggestion.message + self._battery_note()
            )
            self.dashboard.vram_banner.setVisible(True)
        elif not self.vram_advisor.active:
            self._vram_suggestion_base = None
            self.dashboard.vram_banner.setVisible(False)
        self.refresh_health()

    def _on_sensor_sample(self, sample: SensorSample) -> None:
        self._last_sensor_sample = sample
        self.sensors_tab.update_sample(sample)
        self.dashboard.update_sensors(sample)
        suggestion = self.temp_advisor.observe(sample)
        if suggestion is not None:
            self.temp_banner_label.setText(suggestion.message)
            self.temp_banner.setVisible(True)
        elif not self.temp_advisor.active:
            self.temp_banner.setVisible(False)
        if self.advisor.active and self.banner.isVisible():
            self.banner_label.setText(self._memory_banner_text())
        if self.dashboard.vram_banner.isVisible() and self._vram_suggestion_base:
            self.dashboard.vram_banner_label.setText(
                self._vram_suggestion_base + self._battery_note()
            )
        self.refresh_health()

    def _battery_note(self) -> str:
        battery = (
            self._last_sensor_sample.battery
            if self._last_sensor_sample is not None
            else None
        )
        return battery_banner_suffix(battery)

    def _memory_banner_text(self) -> str:
        return self.advisor.suggestion_text + self._battery_note()

    def dismiss_vram_banner(self) -> None:
        self.vram_advisor.dismiss()
        self.dashboard.vram_banner.setVisible(False)

    def dismiss_temp_banner(self) -> None:
        self.temp_advisor.dismiss()
        self.temp_banner.setVisible(False)

    def _check_alerts(self) -> None:
        if self._closing:
            return
        events = self.alert_engine.evaluate(self._last_snapshot, self._last_sensor_sample)
        if not events:
            return
        self.alert_label.setText("；".join(event.message for event in events))
        self.alert_banner.setVisible(True)

    def dismiss_alert_banner(self) -> None:
        self.alert_engine.dismiss()
        self.alert_banner.setVisible(False)

    def _on_snapshot(self, snapshot: MetricSnapshot) -> None:
        self._last_snapshot = snapshot
        active = self.advisor.observe(snapshot.memory_percent)
        if active:
            self.banner_label.setText(self._memory_banner_text())
            self.banner.setVisible(True)
        else:
            self.banner.setVisible(False)
        hot = self.cpu_tracker.observe(
            snapshot.processes, snapshot.process_updated_at
        )
        self._last_hot_pids = hot
        if self._dashboard_visible():
            if self._window_interacting:
                self._pending_dashboard = (snapshot, hot)
            else:
                self.dashboard.update_snapshot(snapshot, hot)
        if not self._window_interacting:
            self._set_sample_status(snapshot)

    def _set_sample_status(self, snapshot: MetricSnapshot) -> None:
        text = (
            f"采样 {time.strftime('%H:%M:%S')} · CPU {snapshot.cpu_percent:.1f}% · "
            f"内存 {snapshot.memory_percent:.1f}% · 采集间隔 1s/2s/5s"
        )
        if self.status_label.text() != text:
            self.status_label.setText(text)

    def auto_scan_all(self) -> None:
        """Populate startup, services and tasks once after launch.

        Manual scan buttons remain available; this only removes the
        "unavailable" state from the health summary without user action.
        """

        if self._closing or self._auto_scan_started:
            return
        if self.is_busy:
            QTimer.singleShot(1200, self.auto_scan_all)
            return
        self._auto_scan_started = True
        started = self.run_background(
            self._auto_scan_worker,
            self._on_auto_scan_done,
            on_error=self._on_auto_scan_error,
            status_message="正在自动扫描启动项、服务、计划任务、崩溃事件和电源计划…",
        )
        if not started:
            self._auto_scan_started = False
            if not self._closing:
                QTimer.singleShot(1500, self.auto_scan_all)

    def _auto_scan_worker(self) -> tuple[Any, Any, Any, Any, Any]:
        return (
            self.startup.scan(),
            self.service_manager.scan(),
            self.task_manager.scan(),
            self.event_scanner.scan(30),
            self.power_manager.list_plans(),
        )

    def _on_auto_scan_done(self, result: tuple[Any, Any, Any, Any, Any]) -> None:
        startup_result, service_result, task_result, event_result, power_result = result
        self.startup_tab._on_scan_done(startup_result)
        self.service_tab._on_scan_done(service_result)
        self.task_tab._on_scan_done(task_result)
        self.event_tab._on_scan_done(event_result)
        self.power_tab._on_plans_loaded(power_result)
        self.status_label.setText("自动扫描完成 · 监控仍在运行")

    def _on_auto_scan_error(self, error: Exception) -> None:
        # Automatic scanning must never interrupt monitoring with a modal dialog.
        self.status_label.setText(f"自动扫描失败，可手动重试：{error}")

    def refresh_health(self) -> None:
        startup_scan = self.startup_tab._scan_result
        if startup_scan is None:
            startup_count = None
        else:
            startup_count = sum(
                1
                for item in startup_scan.items
                if item.enabled
                and not item.protected
                and not item.publisher.casefold().startswith("microsoft")
            )
        service_scan = self.service_tab.scan_result
        if service_scan is None:
            service_count = None
        else:
            service_count = sum(
                1
                for item in service_scan.items
                if item.suggestion == MANUAL and item.start_type == "automatic"
            )
        task_scan = self.task_tab.scan_result
        if task_scan is None:
            task_count = None
        else:
            task_count = sum(
                1
                for item in task_scan.items
                if not item.is_microsoft
                and ("logon" in item.triggers or "boot" in item.triggers)
            )
        snapshot = self._last_snapshot
        disk_low = (
            any(disk.percent >= 90.0 for disk in snapshot.disks)
            if snapshot is not None and snapshot.disks
            else None
        )
        memory_attention = (
            self.advisor.active if snapshot is not None else None
        )
        vram_attention = (
            self.vram_advisor.active
            if self._last_vram_sample is not None
            and self._last_vram_sample.available
            else None
        )
        sensor = self._last_sensor_sample
        temp_attention = (
            self.temp_advisor.active
            if sensor is not None and sensor.max_temp_c is not None
            else None
        )
        event_scan = self.event_tab.scan_result
        crash_events = (
            event_scan.crash_count(7)
            if event_scan is not None and event_scan.available
            else None
        )
        items = self.health_summary.evaluate(
            HealthInputs(
                startup_enabled_third_party=startup_count,
                services_suggest_manual=service_count,
                scheduled_third_party=task_count,
                disk_low=disk_low,
                memory_attention=memory_attention,
                vram_attention=vram_attention,
                temperature_attention=temp_attention,
                crash_events_7d=crash_events,
            )
        )
        self.dashboard.health_card.update_items(items)

    def on_health_target(self, target: str) -> None:
        mapping = {
            "startup": self.startup_tab,
            "services": self.service_tab,
            "tasks": self.task_tab,
            "cleanup": self.cleanup_tab,
            "memory": self.dashboard,
            "vram": self.dashboard,
            "temperature": self.sensors_tab,
            "events": self.event_tab,
        }
        widget = mapping.get(target)
        if widget is None:
            return
        index = self.tabs.indexOf(widget)
        if index >= 0:
            self.tabs.setCurrentIndex(index)

    def _dashboard_visible(self) -> bool:
        return self.tabs.currentWidget() is self.dashboard

    def _on_tab_changed(self, index: int) -> None:
        if self._dashboard_visible():
            if self._last_snapshot is not None and not self._window_interacting:
                self.dashboard.update_snapshot(
                    self._last_snapshot, self._last_hot_pids, force=True
                )
            self._pending_dashboard = None

    def _handle_results(self) -> None:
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
                        QMessageBox.critical(self, "后台任务失败", str(callback_error))
                else:
                    QMessageBox.critical(self, "后台任务失败", str(error))
            elif callback is not None:
                try:
                    callback(result)
                except Exception as callback_error:
                    QMessageBox.critical(self, "处理结果失败", str(callback_error))
            if self._busy_count == 0:
                self.status_label.setText("就绪 · 监控仍在运行")

    def _handle_progress(self) -> None:
        while True:
            try:
                message = self.progress_queue.get_nowait()
            except queue.Empty:
                break
            self.status_label.setText(message)
            if hasattr(self, "cleanup_tab"):
                self.cleanup_tab.set_progress(message)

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
            QMessageBox.information(self, "请稍候", "已有后台任务正在执行，请等待完成。")
            return False
        self._busy_count += 1
        self._set_busy_ui(True)
        self.status_label.setText(status_message)

        def worker() -> None:
            try:
                result = function()
            except Exception as exc:
                self._results_queue.put((on_success, None, exc, on_error))
            else:
                self._results_queue.put((on_success, result, None, None))

        threading.Thread(
            target=worker, name="WinPulse-Operation", daemon=True
        ).start()
        return True

    def _set_busy_ui(self, busy: bool) -> None:
        self.busy_label.setText("后台任务运行中…" if busy else "")
        if hasattr(self, "dashboard"):
            self.dashboard.memory_button.setEnabled(not busy)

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
        elif action == "service.set_start_type":
            result = self.service_manager.restore(backup)
        elif action == "power.set_active":
            result = self.power_manager.restore(backup)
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
            QMessageBox.information(self, "请稍候", "已有后台任务正在执行。")
            return
        text = (
            "将请求 Windows 压缩内存占用超过 100 MB 的非系统后台进程工作集。\n\n"
            "可能的副作用：相关程序会短暂卡顿，系统随后会逐步重新缓存；提交内存不一定下降。\n"
            "本工具不会清理系统备用列表，不会终止进程，也不会自动执行。\n\n继续？"
        )
        if QMessageBox.question(self, "内存优化说明", text) != QMessageBox.StandardButton.Yes:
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
            QMessageBox.warning(self, "操作已取消", text)
        else:
            QMessageBox.information(self, "内存清理完成", text)
        self.refresh_operations()

    def show_memory_details(self) -> None:
        snapshot = self._last_snapshot
        current = f"{snapshot.memory_percent:.1f}%" if snapshot is not None else "未知"
        text = (
            f"当前物理内存使用率：{current}\n"
            f"建议阈值：{self.advisor.threshold_percent:.0f}%，"
            f"持续 {self.advisor.sustain_seconds:.0f} 秒\n\n"
            "建议不是自动执行：\n"
            "· 可点击仪表盘“执行内存清理”，请求压缩后台进程工作集；\n"
            "· 可右击持续高 CPU 的非系统进程，降低其优先级；\n"
            "· 本工具不提供“清理备用列表”功能（需要未文档化系统调用，风险较高）。\n\n"
            "压缩工作集可能导致程序短暂卡顿，系统会重新缓存。效果因机器状态而异。"
        )
        QMessageBox.information(self, "内存建议", text)

    def dismiss_banner(self) -> None:
        self.advisor.dismiss()
        self.banner.setVisible(False)

    def open_settings(self) -> None:
        if self._settings_open:
            return
        self._settings_open = True
        dialog = SettingsDialog(self)
        dialog.exec()
        self._settings_open = False

    def restart_as_admin(self) -> None:
        if self.admin:
            QMessageBox.information(self, "已是管理员", "当前进程已具有管理员权限。")
            return
        if (
            QMessageBox.question(
                self,
                "以管理员身份重启",
                "Windows 会显示 UAC 提示。当前窗口将关闭，新窗口会重新开始监控。\n\n继续？",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        ok, message = relaunch_as_admin(app_entry_path())
        if ok:
            QMessageBox.information(self, "已请求提权", "新实例启动后，当前窗口会关闭。")
            self._force_close()
        else:
            QMessageBox.warning(self, "提权失败", message)

    # ----------------------------------------------------------------- events
    def moveEvent(self, event: QEvent) -> None:
        super().moveEvent(event)
        self._mark_interacting()

    def resizeEvent(self, event: QEvent) -> None:
        super().resizeEvent(event)
        self._mark_interacting()

    def _mark_interacting(self) -> None:
        if self._closing or not hasattr(self, "dashboard"):
            return
        self._window_interacting = True
        self._interact_timer.start(260)

    def _end_window_interaction(self) -> None:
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

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._busy_count > 0:
            answer = QMessageBox.question(
                self,
                "后台任务进行中",
                "仍有后台任务在执行。退出会中断任务，可能留下部分已处理文件。\n\n确定退出？",
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        self._force_close()
        event.accept()

    def _force_close(self) -> None:
        if self._closing:
            return
        self._closing = True
        self.cancel_event.set()
        self._interact_timer.stop()
        if hasattr(self, "_timer"):
            self._timer.stop()
        try:
            self.monitor.stop(timeout=3.0)
        except Exception:
            pass
        try:
            self.sensor_monitor.stop(timeout=5.0)
        except Exception:
            pass
        try:
            self.vram_monitor.stop(timeout=4.0)
        except Exception:
            pass
        try:
            self.history.stop(timeout=2.0)
            if self._busy_count == 0:
                self.history.drain()
        except Exception:
            pass
        try:
            self._history_timer.stop()
            self.history_store.close()
        except Exception:
            pass
        if self._busy_count == 0:
            try:
                self.db.close()
            except Exception:
                pass
        self.close()


def _opengl_available() -> bool:
    try:
        fmt = QSurfaceFormat()
        fmt.setRenderableType(QSurfaceFormat.RenderableType.OpenGL)
        fmt.setVersion(2, 1)
        context = QOpenGLContext()
        context.setFormat(fmt)
        return bool(context.create())
    except Exception:
        return False


def run() -> int:
    if not IS_WINDOWS:
        print("WinPulse 的监控和系统操作仅支持 Windows。", file=sys.stderr)
        return 1
    app = QApplication(sys.argv)
    app.setApplicationName("WinPulse")
    app.setStyle("Fusion")
    global _USE_OPENGL
    if _USE_OPENGL:
        _USE_OPENGL = _opengl_available()
    pg.setConfigOptions(
        useOpenGL=_USE_OPENGL,
        antialias=False,
        background="#181818",
        foreground="#c8c8c8",
    )
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor("#0f0f0f"))
    palette.setColor(QPalette.ColorRole.WindowText, QColor("#d8d8d8"))
    palette.setColor(QPalette.ColorRole.Base, QColor("#181818"))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor("#1c1c1c"))
    palette.setColor(QPalette.ColorRole.Text, QColor("#d8d8d8"))
    palette.setColor(QPalette.ColorRole.Button, QColor("#2d2d2d"))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor("#e0e0e0"))
    palette.setColor(QPalette.ColorRole.Highlight, QColor("#1f6aa5"))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    app.setPalette(palette)
    app.setFont(QFont("Microsoft YaHei UI", 9))
    app.setStyleSheet(QSS)
    icon_path = Path(__file__).resolve().parent.parent / "WinPulse.ico"
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))
    window = QtWinPulse()
    window.setWindowOpacity(0.0)
    window.show()
    fade = QPropertyAnimation(window, b"windowOpacity", window)
    fade.setDuration(260)
    fade.setStartValue(0.0)
    fade.setEndValue(1.0)
    fade.setEasingCurve(QEasingCurve.Type.OutCubic)
    window._fade_animation = fade
    fade.start()
    return app.exec()


def main() -> int:
    return run()


if __name__ == "__main__":
    raise SystemExit(run())
