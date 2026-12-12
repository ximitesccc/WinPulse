from __future__ import annotations

import unittest

from winpulse.sensors_monitor import (
    BatteryInfo,
    SensorSample,
    TemperatureAdvisor,
    battery_banner_suffix,
)


def sample(cpu: float | None = None, gpu: float | None = None) -> SensorSample:
    return SensorSample(timestamp=0.0, cpu_temp_c=cpu, gpu_temp_c=gpu)


class TemperatureAdvisorTests(unittest.TestCase):
    def test_requires_sixty_seconds_above_ninety(self) -> None:
        advisor = TemperatureAdvisor(threshold_c=90, sustain_seconds=60)
        self.assertIsNone(advisor.observe(sample(gpu=91), now=0.0))
        self.assertIsNone(advisor.observe(sample(gpu=91), now=59.9))
        suggestion = advisor.observe(sample(gpu=91), now=60.0)
        self.assertIsNotNone(suggestion)
        assert suggestion is not None
        self.assertIn("建议检查散热或降低负载", suggestion.message)
        self.assertNotIn("风扇控制", suggestion.message)
        self.assertIsNone(advisor.observe(sample(gpu=91), now=70.0))
        self.assertIsNone(advisor.observe(sample(gpu=80), now=71.0))
        self.assertFalse(advisor.active)

    def test_dismiss_until_below_threshold(self) -> None:
        advisor = TemperatureAdvisor(threshold_c=90, sustain_seconds=1)
        advisor.observe(sample(cpu=95), now=0.0)
        self.assertIsNotNone(advisor.observe(sample(cpu=95), now=1.0))
        advisor.dismiss()
        self.assertIsNone(advisor.observe(sample(cpu=95), now=2.0))
        self.assertTrue(advisor.active)
        self.assertIsNone(advisor.observe(sample(cpu=80), now=3.0))
        self.assertFalse(advisor.active)

    def test_unavailable_sample_resets(self) -> None:
        advisor = TemperatureAdvisor()
        self.assertIsNone(advisor.observe(sample(), now=0.0))
        self.assertFalse(advisor.active)

    def test_battery_banner_suffix(self) -> None:
        on_battery = BatteryInfo(present=True, plugged=False)
        on_ac = BatteryInfo(present=True, plugged=True)
        self.assertIn("电池供电", battery_banner_suffix(on_battery))
        self.assertEqual(battery_banner_suffix(on_ac), "")
        self.assertEqual(battery_banner_suffix(None), "")


if __name__ == "__main__":
    unittest.main()
