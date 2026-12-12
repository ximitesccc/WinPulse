from __future__ import annotations

import unittest

from winpulse.memory_advisor import MemoryAdvisor


class MemoryAdvisorTests(unittest.TestCase):
    def test_requires_sustained_high_usage(self) -> None:
        advisor = MemoryAdvisor(threshold_percent=60, sustain_seconds=30)
        self.assertFalse(advisor.observe(65, now=0.0))
        self.assertFalse(advisor.observe(66, now=29.9))
        self.assertTrue(advisor.observe(65, now=30.0))
        self.assertTrue(advisor.observe(70, now=31.0))

    def test_drop_below_threshold_resets_timer(self) -> None:
        advisor = MemoryAdvisor(threshold_percent=60, sustain_seconds=30)
        advisor.observe(65, now=0.0)
        self.assertFalse(advisor.observe(59, now=10.0))
        self.assertFalse(advisor.observe(65, now=20.0))
        self.assertFalse(advisor.observe(65, now=49.0))
        self.assertTrue(advisor.observe(65, now=50.0))

    def test_dismiss_until_memory_drops(self) -> None:
        advisor = MemoryAdvisor(threshold_percent=60, sustain_seconds=1)
        self.assertFalse(advisor.observe(80, now=0.0))
        self.assertTrue(advisor.observe(80, now=1.0))
        advisor.dismiss()
        self.assertFalse(advisor.observe(80, now=2.0))
        self.assertFalse(advisor.observe(40, now=3.0))
        self.assertFalse(advisor.observe(80, now=4.0))
        self.assertTrue(advisor.observe(80, now=5.0))

    def test_threshold_change_resets_state(self) -> None:
        advisor = MemoryAdvisor(threshold_percent=60, sustain_seconds=30)
        advisor.observe(70, now=0.0)
        advisor.set_threshold(80, 10)
        self.assertFalse(advisor.observe(85, now=5.0))
        self.assertTrue(advisor.observe(85, now=15.0))


if __name__ == "__main__":
    unittest.main()
