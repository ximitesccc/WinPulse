from __future__ import annotations

import unittest

from winpulse.service_manager import MANUAL, PROTECT, UNKNOWN, ServiceManager


class ServiceSuggestionTests(unittest.TestCase):
    def test_critical_service(self) -> None:
        level, reason = ServiceManager._suggest(
            "Audiosrv", r"C:\Windows\System32\Audiosrv.exe", "Microsoft Corporation", "automatic"
        )
        self.assertEqual(level, PROTECT)
        self.assertIn("Microsoft", reason)

    def test_third_party_audio_protected_by_name(self) -> None:
        level, _ = ServiceManager._suggest(
            "RtkAudUService", r"C:\Program Files\Realtek\RtkAudUService.exe", "Realtek", "automatic"
        )
        self.assertEqual(level, PROTECT)

    def test_whitelist_manual(self) -> None:
        level, _ = ServiceManager._suggest(
            "gupdate", r"C:\Program Files\Google\Update\GoogleUpdate.exe", "Google LLC", "automatic"
        )
        self.assertEqual(level, MANUAL)

    def test_unknown(self) -> None:
        level, _ = ServiceManager._suggest(
            "VendorHelper", r"C:\Program Files\Vendor\helper.exe", "Vendor", "automatic"
        )
        self.assertEqual(level, UNKNOWN)


if __name__ == "__main__":
    unittest.main()
