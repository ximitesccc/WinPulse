"""WinPulse - a small, explainable Windows monitoring and cleanup utility.

The package is intentionally split into three layers:

* collection: :mod:`winpulse.monitor` (no GUI imports)
* operations: :mod:`winpulse.startup_manager`, :mod:`winpulse.cleaner`,
  :mod:`winpulse.memory_advisor`, :mod:`winpulse.windows_ops`
* presentation: :mod:`winpulse.qt_gui` (PyQt6) with the legacy
  :mod:`winpulse.gui` CustomTkinter UI kept optional

Only Windows is supported for the operational parts.  The monitoring layer can
be exercised with a fake psutil module on any platform.
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "1.0.0"
