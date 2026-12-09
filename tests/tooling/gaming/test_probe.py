#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the gaming host probe's parsers and bounded Vulkan observation."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock


sys.dont_write_bytecode = True

SOURCE = Path(__file__).resolve().parents[3] / "tools" / "gaming" / "probe.py"
SPEC = importlib.util.spec_from_file_location("gaming_probe", SOURCE)
assert SPEC is not None and SPEC.loader is not None
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)


class ProbeTests(unittest.TestCase):
    def test_os_release_does_not_execute_or_keep_unselected_values(self) -> None:
        parsed = probe.parse_os_release(
            "ID=arch\nPRETTY_NAME=\"Arch Linux ARM\"\nSECRET=$(bad)\n"
        )
        self.assertEqual(parsed, {"ID": "arch", "PRETTY_NAME": "Arch Linux ARM"})

    def test_cpu_features_are_intersection_across_reported_cpu_records(self) -> None:
        parsed = probe.parse_cpuinfo(
            "processor : 0\nmodel name : ARMv8 CPU\nFeatures : fp asimd aes\n\n"
            "processor : 1\nmodel name : ARMv8 CPU\nFeatures : fp asimd\n"
        )
        self.assertEqual(parsed["models"], ["ARMv8 CPU"])
        self.assertEqual(parsed["common_features"], ["asimd", "fp"])

    def test_cpu_serial_is_omitted(self) -> None:
        parsed = probe.parse_cpuinfo(
            "Serial : synthetic-identifier\nHardware : Example SoC\n"
        )
        self.assertEqual(parsed, {"models": ["Example SoC"], "common_features": []})

    def test_vulkan_parser_labels_lavapipe_as_software(self) -> None:
        devices = probe.parse_vulkan_summary(
            "GPU0:\n deviceType = PHYSICAL_DEVICE_TYPE_CPU\n"
            " deviceName = llvmpipe (LLVM 20.0)\n driverName = llvmpipe\n"
            " apiVersion = 1.4.0\n"
            "GPU1:\n deviceType = PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU\n"
            " deviceName = Example GPU\n driverName = example\n"
            " deviceUUID = synthetic-identifier\n"
        )
        self.assertEqual(devices[0]["renderer_kind"], "software")
        self.assertEqual(devices[1]["renderer_kind"], "hardware")
        self.assertEqual(devices[1]["name"], "Example GPU")
        self.assertNotIn("deviceUUID", devices[1])

    def test_virtual_and_unclassified_vulkan_devices_are_not_hardware(self) -> None:
        devices = probe.parse_vulkan_summary(
            "GPU0:\n deviceType = PHYSICAL_DEVICE_TYPE_VIRTUAL_GPU\n"
            " deviceName = Guest GPU\nGPU1:\n deviceName = Unclassified\n"
        )
        self.assertEqual(devices[0]["renderer_kind"], "virtual")
        self.assertEqual(devices[1]["renderer_kind"], "unknown")

    @mock.patch.object(probe, "sys")
    def test_non_linux_is_rejected(self, mocked_sys: mock.MagicMock) -> None:
        mocked_sys.platform = "win32"
        with self.assertRaisesRegex(RuntimeError, "only supports a running Linux"):
            probe.collect()

    @mock.patch.object(probe, "shutil")
    @mock.patch.object(probe.subprocess, "run", side_effect=subprocess.TimeoutExpired("vulkaninfo", 15))
    def test_vulkan_timeout_is_bounded_and_reports_no_success(
        self, run: mock.MagicMock, mocked_shutil: mock.MagicMock
    ) -> None:
        mocked_shutil.which.return_value = "/unreported/path/vulkaninfo"
        result = probe._vulkan_observation()
        run.assert_called_once()
        self.assertEqual(run.call_args.kwargs["timeout"], 15)
        self.assertEqual(result["status"], "timed_out")
        self.assertFalse(result["hardware_rendering_proven"])

    @mock.patch.object(probe.shutil, "which", return_value="/unreported/path/vulkaninfo")
    @mock.patch.object(probe.subprocess, "run")
    def test_failed_vulkan_does_not_claim_rendering_success(
        self, run: mock.MagicMock, _which: mock.MagicMock
    ) -> None:
        run.return_value = subprocess.CompletedProcess(
            ["vulkaninfo", "--summary"], 1,
            stdout="GPU0:\n deviceName = Example GPU\n deviceType = PHYSICAL_DEVICE_TYPE_DISCRETE_GPU\n",
            stderr="sensitive raw diagnostic",
        )
        result = probe._vulkan_observation()
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["hardware_rendering_proven"])
        self.assertNotIn("stderr", result)
        self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(run.call_args.kwargs["stderr"], subprocess.DEVNULL)

    def test_memtotal_is_bytes_and_missing_data_stays_unknown(self) -> None:
        self.assertEqual(probe.parse_meminfo("MemTotal: 2048 kB\n"), 2 * 1024 * 1024)
        self.assertIsNone(probe.parse_meminfo("MemFree: 42 kB\n"))


if __name__ == "__main__":
    unittest.main()
