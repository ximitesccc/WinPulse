from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from winpulse.diagnostics import compare_snapshots, load_snapshot, save_snapshot


class DiagnosticsTests(unittest.TestCase):
    def test_compare_added_removed_changed(self) -> None:
        old = {
            "startup": [
                {"key": "a", "enabled": True, "source": "Run"},
                {"key": "b", "enabled": True, "source": "Run"},
            ],
            "services": [{"name": "SvcA", "start_type": "automatic"}],
            "tasks": [],
        }
        new = {
            "startup": [
                {"key": "a", "enabled": False, "source": "Run"},
                {"key": "c", "enabled": True, "source": "Run"},
            ],
            "services": [{"name": "SvcA", "start_type": "manual"}],
            "tasks": [{"key": "T", "state": "Ready"}],
        }
        changes = compare_snapshots(old, new)
        self.assertTrue(any(c.item == "c" and c.change == "新增" for c in changes))
        self.assertTrue(any(c.item == "b" and c.change == "移除" for c in changes))
        self.assertTrue(any(c.item == "a" and c.change == "变化" for c in changes))
        self.assertTrue(any(c.item == "SvcA" and c.change == "变化" for c in changes))

    def test_save_and_load_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snap.json"
            save_snapshot(path, {"startup": [], "value": 1})
            loaded = load_snapshot(path)
            self.assertEqual(loaded["value"], 1)


if __name__ == "__main__":
    unittest.main()
