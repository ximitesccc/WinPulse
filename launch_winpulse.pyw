"""GUI launcher used by the desktop shortcut.

``pythonw.exe`` has no console, so an import or startup failure would otherwise
be completely silent.  This launcher catches it, writes a local traceback and
shows a MessageBox so a double-click never fails with no feedback.

It also uses a session-local named mutex so an accidental second double-click
does not open a second SQLite connection.  Instead, the existing window is
brought to the foreground.
"""

from __future__ import annotations

import ctypes
import os
import sys
import tempfile
import time
import traceback
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOCAL_APPDATA = Path(
    os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")
)
LOG_PATH = LOCAL_APPDATA / "WinPulse" / "startup-error.log"
MUTEX_NAME = "Local\\WinPulse.SingleInstance.v1"
_MUTEX_HANDLE: int | None = None


def _write_log(text: str) -> Path | None:
    candidates = (
        LOG_PATH,
        Path.home() / "WinPulseData" / "startup-error.log",
        ROOT / ".winpulse-data" / "startup-error.log",
        Path(tempfile.gettempdir()) / "WinPulse-startup-error.log",
        ROOT / "WinPulse-startup-error.log",
        ROOT / "startup-error.log",
    )
    for path in candidates:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(
                    f"\n[{datetime.now().isoformat(timespec='seconds')}]\n{text}\n"
                )
            return path
        except OSError:
            continue
    return None


def _show_error(message: str) -> None:
    log_path = _write_log(message)
    suffix = f"\n\n日志：{log_path}" if log_path else "\n\n日志写入失败。"
    try:
        if sys.stderr is not None:
            print(message + suffix, file=sys.stderr)
    except Exception:
        pass
    try:
        ctypes.windll.user32.MessageBoxW(
            None,
            (message + suffix)[-3500:],
            "WinPulse 启动失败",
            0x00000010,  # MB_ICONERROR
        )
    except Exception:
        pass


def _activate_existing_window() -> None:
    try:
        from winpulse.config import APP_TITLE
    except Exception:
        APP_TITLE = "WinPulse · Windows 系统观察台"
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        for _ in range(10):
            window = user32.FindWindowW(None, APP_TITLE)
            if window:
                user32.ShowWindow(window, 9)  # SW_RESTORE
                user32.SetForegroundWindow(window)
                return
            time.sleep(0.2)
    except Exception:
        pass


def _acquire_single_instance() -> bool:
    """Return False if another launcher already owns the session mutex."""

    global _MUTEX_HANDLE
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [
            wintypes.LPVOID,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        ]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        _MUTEX_HANDLE = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if not _MUTEX_HANDLE:
            return True
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            _activate_existing_window()
            return False
        return True
    except Exception:
        return True


def _release_mutex() -> None:
    global _MUTEX_HANDLE
    if not _MUTEX_HANDLE:
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle(_MUTEX_HANDLE)
    except Exception:
        pass
    _MUTEX_HANDLE = None


def main() -> None:
    if sys.platform != "win32":
        _show_error("WinPulse 仅支持 Windows。")
        return
    if not _acquire_single_instance():
        # The existing instance was asked to come to the foreground.
        return
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        os.chdir(ROOT)
        from winpulse.qt_gui import run

        run()
    except Exception:
        _release_mutex()
        _show_error("WinPulse 启动时发生错误。\n\n" + traceback.format_exc())
        raise SystemExit(1)
    else:
        _release_mutex()


if __name__ == "__main__":
    main()
