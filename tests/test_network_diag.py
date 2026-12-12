from __future__ import annotations

import unittest
from types import SimpleNamespace

from winpulse.network_diag import (
    ConnectionScan,
    LatencyResult,
    _endpoint,
    _process_name,
)


class NetworkDiagnosticsTests(unittest.TestCase):
    def test_endpoint_formats_ipv4_and_ipv6(self) -> None:
        self.assertEqual(_endpoint(None), "—")
        self.assertEqual(
            _endpoint(SimpleNamespace(ip="127.0.0.1", port=8080)),
            "127.0.0.1:8080",
        )
        self.assertEqual(
            _endpoint(SimpleNamespace(ip="::1", port=443)),
            "[::1]:443",
        )

    def test_unknown_process_is_placeholder(self) -> None:
        self.assertEqual(_process_name(None), "系统/未知")
        self.assertIn(_process_name(99999999), ("进程已退出", "需要更高权限", "未知"))

    def test_scan_defaults(self) -> None:
        scan = ConnectionScan()
        self.assertEqual(scan.items, [])
        self.assertEqual(scan.warnings, [])
        result = LatencyResult("网关", "192.168.1.1", "正常", 12.0, 0.0)
        self.assertEqual(result.status, "正常")


if __name__ == "__main__":
    unittest.main()
