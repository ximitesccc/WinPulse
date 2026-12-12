from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from winpulse.cleaner import Cleaner, CleanupCategory, _WalkStats
from winpulse.logger import Database


class CleanerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "files"
        self.root.mkdir()
        data_dir = Path(self.temp.name) / "data"
        data_dir.mkdir()
        self.db = Database(data_dir / "test.sqlite3")
        self.cleaner = Cleaner(self.db)

    def tearDown(self) -> None:
        self.db.close()
        self.temp.cleanup()

    def test_iter_files_does_not_include_directories(self) -> None:
        nested = self.root / "a" / "b"
        nested.mkdir(parents=True)
        (nested / "one.txt").write_text("x", encoding="utf-8")
        (self.root / "two.txt").write_text("y", encoding="utf-8")
        stats = _WalkStats()
        found = {
            Path(path).name
            for path in self.cleaner._iter_files(str(self.root), (), stats)
        }
        self.assertEqual(found, {"one.txt", "two.txt"})
        self.assertEqual(stats.errors, 0)

    def test_restore_quarantine(self) -> None:
        quarantine = self.root / "quarantine"
        quarantine.mkdir()
        original = self.root / "original" / "note.txt"
        original.parent.mkdir()
        original.write_text("hello", encoding="utf-8")
        run_dir = quarantine / "run1"
        run_dir.mkdir()
        stored = run_dir / "000001_note.txt"
        shutil.move(str(original), stored)
        manifest = run_dir / "manifest.jsonl"
        manifest.write_text(
            json.dumps({"original": str(original), "stored": str(stored), "size": 5})
            + "\n",
            encoding="utf-8",
        )
        with patch("winpulse.cleaner.QUARANTINE_DIR", quarantine):
            result = self.cleaner.restore(
                {
                    "kind": "quarantine",
                    "run_dir": str(run_dir),
                    "manifest": str(manifest),
                }
            )
        self.assertTrue(result.ok, result.message)
        self.assertTrue(original.exists())
        self.assertFalse(run_dir.exists())

    def test_clean_quarantine_roundtrip(self) -> None:
        source_dir = self.root / "cache"
        source_dir.mkdir()
        files = {
            source_dir / "a.tmp": b"a" * 10,
            source_dir / "b.tmp": b"b" * 20,
        }
        for path, data in files.items():
            path.write_bytes(data)
        category = CleanupCategory(
            key="test_cache",
            name="测试缓存",
            mode="quarantine",
            risk="低",
            requires_admin=False,
            recoverable=True,
            default_selected=True,
            path_summary=str(source_dir),
            notes="test",
            roots=(str(source_dir),),
        )
        quarantine = self.root / "quarantine"
        with patch("winpulse.cleaner.QUARANTINE_DIR", quarantine), patch.object(
            Cleaner, "_build_specs", return_value=[category]
        ):
            report = self.cleaner.clean(["test_cache"])
            self.assertTrue(report.ok, report.message)
            self.assertEqual(report.files_processed, 2)
            self.assertFalse((source_dir / "a.tmp").exists())
            self.assertEqual(len(report.operation_ids), 1)
            operation = self.db.get_operation(report.operation_ids[0])
            self.assertIsNotNone(operation)
            self.assertTrue(operation["recoverable"])
            restore = self.cleaner.restore(operation["backup"])
            self.assertTrue(restore.ok, restore.message)
        self.assertEqual((source_dir / "a.tmp").read_bytes(), b"a" * 10)
        self.assertEqual((source_dir / "b.tmp").read_bytes(), b"b" * 20)

    def test_purge_quarantine_logs_freed_bytes(self) -> None:
        quarantine = self.root / "quarantine"
        run_dir = quarantine / "run2"
        run_dir.mkdir(parents=True)
        (run_dir / "000001_data.bin").write_bytes(b"x" * 100)
        (run_dir / "manifest.jsonl").write_text("{}\n", encoding="utf-8")
        with patch("winpulse.cleaner.QUARANTINE_DIR", quarantine):
            result = self.cleaner.purge_quarantine(
                {"kind": "quarantine", "run_dir": str(run_dir)}
            )
        self.assertTrue(result.ok, result.message)
        self.assertFalse(run_dir.exists())
        operations = self.db.list_operations(limit=10)
        self.assertEqual(operations[0]["action"], "cleanup.purge_quarantine")
        self.assertGreater(operations[0]["freed_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
