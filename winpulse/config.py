"""Application paths and persisted user preferences.

Only a small JSON file is used for preferences.  SQLite is reserved for metric
history and operation logs, as required by the project brief.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import asdict, dataclass, fields
from pathlib import Path

APP_NAME = "WinPulse"
APP_TITLE = "WinPulse · Windows 系统观察台"
APP_VERSION = "1.0.0"

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PACKAGE_ROOT = Path(__file__).resolve().parent


def _is_inside_package(path: Path) -> bool:
    try:
        path = path.resolve()
        package = PACKAGE_ROOT.resolve()
        return path == package or package in path.parents
    except OSError:
        return False


def _local_appdata() -> Path:
    value = os.environ.get("LOCALAPPDATA")
    if value:
        return Path(value)
    return Path.home() / "AppData" / "Local"


def _is_writable_directory(path: Path) -> bool:
    probe = path / f".winpulse-write-test-{os.getpid()}-{time.time_ns()}"
    try:
        path.mkdir(parents=True, exist_ok=True)
        with probe.open("w", encoding="utf-8") as handle:
            handle.write("ok")
        probe.unlink()
        return True
    except OSError:
        try:
            probe.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def _select_data_dir() -> tuple[Path, str]:
    """Choose a writable local data directory.

    ``%LOCALAPPDATA%`` is preferred, but some heavily managed machines (or a
    process launched under a restricted token) deny writes there.  Falling back
    to the user profile / project directory keeps the app usable instead of
    dying at the first SQLite open.  The chosen path is shown in the UI footer.
    """

    override = os.environ.get("WINPULSE_DATA_DIR")
    if override:
        path = Path(os.path.expandvars(override)).expanduser()
        if not _is_inside_package(path) and _is_writable_directory(path):
            return path, "WINPULSE_DATA_DIR"

    candidates = (
        (Path(_local_appdata()) / APP_NAME, "local_app_data"),
        (Path(os.environ.get("USERPROFILE", Path.home())) / "WinPulseData", "user_profile"),
        (Path(tempfile.gettempdir()) / APP_NAME, "temp"),
        (PROJECT_ROOT / ".winpulse-data", "project_fallback"),
    )
    for path, source in candidates:
        if not _is_inside_package(path) and _is_writable_directory(path):
            return path, source
    # Let the normal error path produce a useful diagnostic.
    return candidates[-1][0], "project_fallback"


DATA_DIR, DATA_DIR_SOURCE = _select_data_dir()
DB_PATH = DATA_DIR / "winpulse.sqlite3"
CONFIG_PATH = DATA_DIR / "config.json"
QUARANTINE_DIR = DATA_DIR / "quarantine"
LOG_DIR = DATA_DIR / "logs"


def ensure_data_dirs() -> None:
    for path in (DATA_DIR, QUARANTINE_DIR, LOG_DIR):
        path.mkdir(parents=True, exist_ok=True)


@dataclass(slots=True)
class AppConfig:
    """User-editable values.  Defaults are deliberately conservative."""

    memory_threshold_percent: float = 60.0
    memory_sustain_seconds: float = 30.0
    process_cpu_threshold: float = 15.0
    process_cpu_samples: int = 5
    history_sample_seconds: int = 10
    history_retention_days: int = 7
    max_process_rows: int = 80

    @classmethod
    def load(cls, path: Path | None = None) -> "AppConfig":
        path = path or CONFIG_PATH
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return cls()
        if not isinstance(raw, dict):
            return cls()
        known = {item.name for item in fields(cls)}
        values = {key: value for key, value in raw.items() if key in known}
        try:
            config = cls(**values)
        except (TypeError, ValueError):
            return cls()
        config.validate()
        return config

    def validate(self) -> None:
        self.memory_threshold_percent = float(
            min(99.0, max(10.0, self.memory_threshold_percent))
        )
        self.memory_sustain_seconds = float(
            min(3600.0, max(5.0, self.memory_sustain_seconds))
        )
        self.process_cpu_threshold = float(
            min(100.0, max(1.0, self.process_cpu_threshold))
        )
        self.process_cpu_samples = int(min(60, max(2, self.process_cpu_samples)))
        self.history_sample_seconds = int(
            min(300, max(5, self.history_sample_seconds))
        )
        self.history_retention_days = int(
            min(365, max(1, self.history_retention_days))
        )
        self.max_process_rows = int(min(500, max(20, self.max_process_rows)))

    def save(self, path: Path | None = None) -> None:
        path = path or CONFIG_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = asdict(self)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temporary, path)


def app_entry_path() -> str:
    """Best-effort path used when relaunching the app elevated.

    The GUI passes this to :func:`winpulse.windows_ops.relaunch_as_admin`.
    """

    import sys

    if getattr(sys, "frozen", False):
        return sys.executable
    script = os.path.abspath(sys.argv[0])
    if os.path.basename(script).lower() in ("__main__.py", "-m"):
        candidate = Path(__file__).resolve().parent.parent / "app.py"
        if candidate.exists():
            return str(candidate)
    return script
