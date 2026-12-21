#!/usr/bin/env python3
"""Smoke test: import modules and render frames without a physical display."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from layout import render_calibration_frame, render_orientation_frame
from shared import W, H
from system_resource import (
    SystemResourceScreen,
    fmt_rate,
    fmt_size,
    fmt_uptime,
    render_resources_frame,
)

SAMPLE = {
    "hostname": "homelab",
    "ip": "192.168.0.10",
    "cpu": 37.0,
    "cores": 4,
    "load": (0.52, 0.40, 0.33),
    "mem_pct": 82.0,
    "mem_used": 12.7e9,
    "mem_total": 15.5e9,
    "temp": 58.0,
    "disks": [("root", 53.0, 466e9), ("media", 93.0, 466e9), ("sdc", None, 1000e9)],
    "uptime": 8 * 86400 + 4 * 3600,
    "cpu_hist": [10 + (i * 7) % 60 for i in range(90)],
    "rx_hist": [1e6 * ((i * 3) % 10) for i in range(90)],
    "tx_hist": [2e5 * ((i * 5) % 10) for i in range(90)],
}


class RenderSmokeTests(unittest.TestCase):
    def test_resources_frame_size(self):
        self.assertEqual(render_resources_frame(SAMPLE).size, (W, H))

    def test_resources_frame_empty_stats(self):
        self.assertEqual(render_resources_frame({}).size, (W, H))

    def test_screen_render_live(self):
        screen = SystemResourceScreen()
        screen.render()
        self.assertEqual(screen.render().size, (W, H))

    def test_calibration_frame_size(self):
        self.assertEqual(render_calibration_frame().size, (W, H))

    def test_orientation_frame_size(self):
        self.assertEqual(render_orientation_frame().size, (W, H))

    def test_formatters(self):
        self.assertEqual(fmt_rate(1_500_000), "1.5 MB/s")
        self.assertEqual(fmt_size(466e9), "466G")
        self.assertEqual(fmt_uptime(3 * 3600 + 5 * 60), "3h 05m")

    def test_import_modules(self):
        import screen  # noqa: F401


if __name__ == "__main__":
    unittest.main()
