from __future__ import annotations

import unittest

from winpulse.startup_manager import _approval_enabled, extract_executable


class StartupHelperTests(unittest.TestCase):
    def test_extract_quoted_command(self) -> None:
        self.assertEqual(
            extract_executable('"C:\\Program Files\\App\\app.exe" --startup'),
            "C:\\Program Files\\App\\app.exe",
        )

    def test_extract_unquoted_command_with_arguments(self) -> None:
        self.assertEqual(
            extract_executable(r"C:\Windows\System32\rundll32.exe shell32.dll,Control_RunDLL"),
            r"C:\Windows\System32\rundll32.exe",
        )

    def test_extract_bare_name(self) -> None:
        self.assertEqual(extract_executable("app.exe -start"), "app.exe")

    def test_startup_approved_bytes(self) -> None:
        self.assertTrue(_approval_enabled(False, None))
        self.assertTrue(_approval_enabled(True, b"\x02" + b"\x00" * 11))
        self.assertFalse(_approval_enabled(True, b"\x03" + b"\x00" * 11))
        self.assertFalse(_approval_enabled(True, b"\x06" + b"\x00" * 11))
        self.assertTrue(_approval_enabled(True, b"\x01" + b"\x00" * 11))


if __name__ == "__main__":
    unittest.main()
