from __future__ import annotations

import unittest

from winpulse.vram_advisor import VRAMAdvisor, annotate_process
from winpulse.vram_monitor import (
    CONFIDENCE_EXACT,
    VRAM_OK,
    VRAM_UNAVAILABLE,
    VRAMProcess,
    VRAMSample,
)


def make_sample(
    used: float | None,
    total: float | None,
    *,
    processes: tuple[VRAMProcess, ...] = (),
    process_usage_available: bool = False,
    status: str = VRAM_OK,
    confidence: str = CONFIDENCE_EXACT,
) -> VRAMSample:
    return VRAMSample(
        timestamp=0.0,
        vendor="NVIDIA",
        device_name="Test GPU",
        dedicated_used_mb=used,
        dedicated_total_mb=total,
        shared_used_mb=None,
        shared_total_mb=None,
        source_confidence=confidence,
        processes=processes,
        process_usage_available=process_usage_available,
        status=status,
        source="nvml",
    )


class VRAMAdvisorTests(unittest.TestCase):
    def test_requires_thirty_seconds(self) -> None:
        advisor = VRAMAdvisor(threshold_percent=85, sustain_seconds=30)
        sample = make_sample(90, 100)
        self.assertIsNone(advisor.observe(sample, now=0.0))
        self.assertIsNone(advisor.observe(sample, now=29.9))
        suggestion = advisor.observe(sample, now=30.0)
        self.assertIsNotNone(suggestion)
        assert suggestion is not None
        self.assertAlmostEqual(suggestion.usage_percent, 90.0)
        self.assertEqual(suggestion.top_processes, ())
        self.assertIn("仅显示设备级总量", suggestion.message)
        self.assertNotIn("清理显存", suggestion.message)
        self.assertNotIn("释放显存", suggestion.message)

    def test_suggestion_is_emitted_once_per_episode(self) -> None:
        advisor = VRAMAdvisor(threshold_percent=85, sustain_seconds=30)
        sample = make_sample(90, 100)
        advisor.observe(sample, now=0.0)
        self.assertIsNotNone(advisor.observe(sample, now=30.0))
        self.assertIsNone(advisor.observe(sample, now=40.0))
        self.assertIsNone(advisor.observe(make_sample(50, 100), now=41.0))
        advisor.observe(sample, now=50.0)
        self.assertIsNotNone(advisor.observe(sample, now=80.0))

    def test_dismiss_until_below_threshold(self) -> None:
        advisor = VRAMAdvisor(threshold_percent=85, sustain_seconds=1)
        sample = make_sample(90, 100)
        advisor.observe(sample, now=0.0)
        self.assertIsNotNone(advisor.observe(sample, now=1.0))
        advisor.dismiss()
        self.assertIsNone(advisor.observe(sample, now=2.0))
        self.assertTrue(advisor.active)
        self.assertIsNone(advisor.observe(make_sample(50, 100), now=3.0))
        self.assertFalse(advisor.active)
        advisor.observe(sample, now=4.0)
        self.assertIsNotNone(advisor.observe(sample, now=5.0))

    def test_no_total_or_unavailable_does_not_advise(self) -> None:
        advisor = VRAMAdvisor(threshold_percent=85, sustain_seconds=1)
        self.assertIsNone(advisor.observe(make_sample(900, None), now=0.0))
        unavailable = VRAMSample.unavailable("no GPU")
        self.assertIsNone(advisor.observe(unavailable, now=1.0))
        self.assertFalse(advisor.active)

    def test_top_process_annotations(self) -> None:
        advisor = VRAMAdvisor(threshold_percent=85, sustain_seconds=1)
        processes = (
            VRAMProcess(1, "dwm.exe", 700),
            VRAMProcess(2, "chrome.exe", 500),
            VRAMProcess(3, "blender.exe", 400),
            VRAMProcess(4, "unknown.exe", 300),
        )
        sample = make_sample(
            900,
            1000,
            processes=processes,
            process_usage_available=True,
        )
        advisor.observe(sample, now=0.0)
        suggestion = advisor.observe(sample, now=1.0)
        self.assertIsNotNone(suggestion)
        assert suggestion is not None
        notes = {item.name: item.note for item in suggestion.top_processes}
        self.assertIn("不建议操作", notes["dwm.exe"])
        self.assertIn("关闭闲置标签页", notes["chrome.exe"])
        self.assertIn("高显存应用", notes["blender.exe"])
        self.assertEqual(len(suggestion.top_processes), 3)

    def test_annotate_unknown_process(self) -> None:
        self.assertEqual(annotate_process(VRAMProcess(1, "mystery.exe", 1)), "")


class VRAMSampleTests(unittest.TestCase):
    def test_unavailable_factory(self) -> None:
        sample = VRAMSample.unavailable("driver missing")
        self.assertEqual(sample.status, VRAM_UNAVAILABLE)
        self.assertFalse(sample.available)
        self.assertIsNone(sample.dedicated_percent)
        self.assertIn("driver missing", sample.as_dict()["error"])

    def test_percentages(self) -> None:
        sample = make_sample(90, 100)
        self.assertEqual(sample.dedicated_percent, 90.0)
        sample.shared_used_mb = 50
        sample.shared_total_mb = 200
        self.assertEqual(sample.shared_percent, 25.0)


if __name__ == "__main__":
    unittest.main()
