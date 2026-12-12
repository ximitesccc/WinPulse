from __future__ import annotations

import csv
import json
import tempfile
import unittest
from pathlib import Path

from winpulse.logger import Database


class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "test.sqlite3")

    def tearDown(self) -> None:
        self.db.close()
        self.temp.cleanup()

    def test_operation_and_rollback_mark(self) -> None:
        op_id = self.db.log_operation(
            "startup.disable",
            "Test App",
            details={"source": "test"},
            backup={"kind": "test"},
            recoverable=True,
        )
        operations = self.db.list_operations(reversible_only=True)
        self.assertEqual(len(operations), 1)
        self.assertEqual(operations[0]["id"], op_id)
        self.assertTrue(operations[0]["recoverable"])
        self.assertEqual(operations[0]["backup"], {"kind": "test"})
        self.assertTrue(self.db.mark_rolled_back(op_id, "restored"))
        self.assertEqual(
            self.db.list_operations(reversible_only=True, include_rolled_back=False),
            [],
        )
        fetched = self.db.get_operation(op_id)
        self.assertIsNotNone(fetched)
        self.assertTrue(fetched["rolled_back"])
        self.assertEqual(fetched["status"], "rolled_back")

    def test_metric_history_and_export(self) -> None:
        for index in range(3):
            self.db.record_metric(
                cpu_percent=10 + index,
                memory_percent=20 + index,
                commit_percent=None,
                disk_read_bps=1000,
                disk_write_bps=2000,
            )
        self.assertEqual(self.db.metric_count(), 3)
        self.assertEqual(len(self.db.recent_metrics(2)), 2)
        self.db.log_operation("cleanup.delete", "C:/Temp", size_bytes=100, freed_bytes=100)
        csv_path = Path(self.temp.name) / "ops.csv"
        json_path = Path(self.temp.name) / "ops.json"
        self.assertEqual(self.db.export_operations(csv_path, "csv"), 1)
        self.assertEqual(self.db.export_operations(json_path, "json"), 1)
        with csv_path.open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(rows[0]["action"], "cleanup.delete")
        payload = json.loads(json_path.read_text(encoding="utf-8"))
        self.assertEqual(payload[0]["freed_bytes"], 100)

    def test_details_with_non_json_values(self) -> None:
        op_id = self.db.log_operation(
            "cleanup.delete",
            "C:/Temp",
            details={"bytes": 10, "paths": Path("C:/Temp/a")},
        )
        operation = self.db.get_operation(op_id)
        self.assertIsNotNone(operation)
        self.assertEqual(operation["details"]["bytes"], 10)


if __name__ == "__main__":
    unittest.main()
