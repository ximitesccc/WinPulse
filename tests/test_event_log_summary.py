from __future__ import annotations

import time
import unittest

from winpulse.event_log_summary import (
    CrashEvent,
    EventLogScan,
    EventLogScanner,
    _extract_dump_path,
    infer_event_type,
)


def event(event_id: int, timestamp: float) -> CrashEvent:
    return CrashEvent(
        timestamp=timestamp,
        time_text="",
        event_id=event_id,
        source="test",
        level="Error",
        message="",
        bugcheck_code=None,
        dump_path=None,
        inferred="",
    )


class EventInferenceTests(unittest.TestCase):
    def test_event_41_with_bugcheck(self) -> None:
        self.assertIn("Bugcheck 0x9F", infer_event_type(41, 159, ""))

    def test_event_41_without_bugcheck(self) -> None:
        text = infer_event_type(41, 0, "")
        self.assertIn("非正常关机", text)
        self.assertNotIn("驱动", text)

    def test_event_6008(self) -> None:
        self.assertEqual(infer_event_type(6008, None, ""), "上次关机是意外的")

    def test_event_1001_dump_path(self) -> None:
        message = "The computer has rebooted from a bugcheck. Dump file: C:\\Windows\\MEMORY.DMP"
        text = infer_event_type(1001, None, message)
        self.assertIn("MEMORY.DMP", text)
        self.assertIn("BugCheck", text)

    def test_event_1074(self) -> None:
        self.assertIn("正常关机", infer_event_type(1074, None, ""))

    def test_extract_dump_path(self) -> None:
        self.assertEqual(
            _extract_dump_path("dump: C:\\Windows\\Minidump\\010124-01.dmp."),
            "C:\\Windows\\Minidump\\010124-01.dmp",
        )


class EventScanTests(unittest.TestCase):
    def test_recent_crash_count_excludes_1074_and_old(self) -> None:
        now = time.time()
        scan = EventLogScan(
            items=[
                event(41, now - 3600),
                event(1001, now - 86400),
                event(6008, now - 8 * 86400),
                event(1074, now - 60),
            ],
            days=30,
        )
        self.assertEqual(scan.crash_count(7), 2)
        self.assertTrue(scan.available)

    def test_warning_marks_unavailable(self) -> None:
        scan = EventLogScan(warnings=["Access denied"])
        self.assertFalse(scan.available)


class EventScannerConfigTests(unittest.TestCase):
    def test_days_clamped(self) -> None:
        self.assertEqual(EventLogScanner(days=0).days, 1)
        self.assertEqual(EventLogScanner(days=9999).days, 365)


if __name__ == "__main__":
    unittest.main()
