from __future__ import annotations

import unittest

from winpulse.power_plan_manager import (
    PowerPlan,
    PowerPlanScan,
    is_high_performance,
    parse_power_plan_list,
)

SAMPLE = """现有电源使用方案 (* Active)
-----------------------------------
电源方案 GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (平衡) *
电源方案 GUID: 8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c  (高性能)
"""


class PowerPlanParsingTests(unittest.TestCase):
    def test_parse_active_and_names(self) -> None:
        plans = parse_power_plan_list(SAMPLE)
        self.assertEqual(len(plans), 2)
        self.assertEqual(plans[0].guid, "381b4222-f694-41f0-9685-ff5bb260df2e")
        self.assertEqual(plans[0].name, "平衡")
        self.assertTrue(plans[0].active)
        self.assertEqual(plans[1].name, "高性能")
        self.assertFalse(plans[1].active)

    def test_guid_only_is_still_valid(self) -> None:
        plans = parse_power_plan_list(
            "Power Scheme GUID: 8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c\n"
        )
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0].name, plans[0].guid)

    def test_scan_active_plan(self) -> None:
        scan = PowerPlanScan(plans=parse_power_plan_list(SAMPLE))
        self.assertTrue(scan.available)
        self.assertIsNotNone(scan.active_plan)
        assert scan.active_plan is not None
        self.assertEqual(scan.active_plan.name, "平衡")

    def test_high_performance_by_name_not_guid(self) -> None:
        self.assertTrue(is_high_performance(PowerPlan("x", "高性能")))
        self.assertTrue(is_high_performance(PowerPlan("x", "High performance")))
        self.assertFalse(is_high_performance(PowerPlan("x", "平衡")))


if __name__ == "__main__":
    unittest.main()
