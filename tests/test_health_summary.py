from __future__ import annotations

import unittest

from winpulse.health_summary import (
    HealthInputs,
    HealthSummary,
    SEVERITY_RED,
    SEVERITY_YELLOW,
    STATUS_ATTENTION,
    STATUS_NORMAL,
    STATUS_UNAVAILABLE,
)


class HealthSummaryTests(unittest.TestCase):
    def test_all_normal(self) -> None:
        items = HealthSummary().evaluate(
            HealthInputs(
                startup_enabled_third_party=2,
                services_suggest_manual=0,
                scheduled_third_party=0,
                disk_low=False,
                memory_attention=False,
                vram_attention=False,
                temperature_attention=False,
                crash_events_7d=0,
            )
        )
        self.assertEqual(len(items), 8)
        self.assertTrue(all(item.status == STATUS_NORMAL for item in items))
        self.assertNotIn("score", " ".join(item.label for item in items).casefold())

    def test_thresholds_and_unavailable(self) -> None:
        items = HealthSummary().evaluate(
            HealthInputs(
                startup_enabled_third_party=9,
                services_suggest_manual=2,
                scheduled_third_party=3,
                disk_low=True,
                memory_attention=True,
                vram_attention=None,
                temperature_attention=True,
                crash_events_7d=2,
            )
        )
        by_key = {item.key: item for item in items}
        self.assertEqual(by_key["startup"].status, STATUS_ATTENTION)
        self.assertEqual(by_key["startup"].severity, SEVERITY_YELLOW)
        self.assertEqual(by_key["services"].status, STATUS_ATTENTION)
        self.assertEqual(by_key["tasks"].status, STATUS_ATTENTION)
        self.assertEqual(by_key["disk"].status, STATUS_ATTENTION)
        self.assertEqual(by_key["disk"].severity, SEVERITY_RED)
        self.assertEqual(by_key["memory"].status, STATUS_ATTENTION)
        self.assertEqual(by_key["vram"].status, STATUS_UNAVAILABLE)
        self.assertEqual(by_key["temperature"].status, STATUS_ATTENTION)
        self.assertEqual(by_key["crash"].status, STATUS_ATTENTION)

    def test_unavailable_not_normal(self) -> None:
        items = HealthSummary().evaluate(HealthInputs())
        self.assertTrue(all(item.status == STATUS_UNAVAILABLE for item in items))

    def test_startup_threshold_boundary(self) -> None:
        items = HealthSummary().evaluate(HealthInputs(startup_enabled_third_party=8))
        by_key = {item.key: item for item in items}
        self.assertEqual(by_key["startup"].status, STATUS_NORMAL)


if __name__ == "__main__":
    unittest.main()
