from __future__ import annotations

import queue
import unittest

from winpulse.vram_monitor import VRAM_OK, VRAM_UNAVAILABLE, VRAMMonitor, VRAMSample


class VRAMMonitorTests(unittest.TestCase):
    def test_sample_once_returns_structured_unavailable_or_exact(self) -> None:
        monitor = VRAMMonitor()
        try:
            sample = monitor.sample_once()
        finally:
            monitor.stop()
        self.assertIsInstance(sample, VRAMSample)
        self.assertIn(sample.status, (VRAM_OK, VRAM_UNAVAILABLE))
        self.assertIn(sample.source_confidence, ("exact", "estimated", "unavailable"))
        if sample.status == VRAM_UNAVAILABLE:
            self.assertFalse(sample.available)
        else:
            self.assertIsNotNone(sample.vendor)
            self.assertIsNotNone(sample.dedicated_used_mb)

    def test_thread_stops_without_leaking(self) -> None:
        monitor = VRAMMonitor(interval=2.0)
        monitor.start()
        try:
            sample = monitor.queue.get(timeout=5.0)
            self.assertIsInstance(sample, VRAMSample)
        except queue.Empty:
            self.fail("VRAM monitor did not produce a sample")
        finally:
            stopped = monitor.stop(timeout=5.0)
        self.assertTrue(stopped)
        self.assertFalse(monitor.is_running)


if __name__ == "__main__":
    unittest.main()
