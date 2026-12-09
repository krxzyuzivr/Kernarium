#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check Apple builder preflight failures without requiring an Apple host."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock


sys.dont_write_bytecode = True
SOURCE = Path(__file__).resolve().parents[3] / "tools" / "gaming" / "check_apple_builder.py"
SPEC = importlib.util.spec_from_file_location("apple_builder", SOURCE)
assert SPEC is not None and SPEC.loader is not None
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


def tool_result(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
    output = {
        ("xcodebuild", "-version"): "Xcode 27.0\nBuild version synthetic\n",
        ("xcrun", "--sdk", "macosx", "--show-sdk-version"): "27.0\n",
        ("xcrun", "--sdk", "iphoneos", "--show-sdk-version"): "26.0\n",
        ("cmake", "--version"): "cmake version 3.27.0\n\nCMake suite\n",
        ("ninja", "--version"): "1.13.0\n",
    }[tuple(command)]
    return subprocess.CompletedProcess(command, 0, stdout=output)


@mock.patch.object(builder.platform, "machine", return_value="arm64")
@mock.patch.object(builder.platform, "system", return_value="Darwin")
class AppleBuilderTests(unittest.TestCase):
    @mock.patch.object(builder.subprocess, "run", side_effect=tool_result)
    def test_compatible_toolchain_does_not_claim_a_build(
        self, run: mock.MagicMock, _system: mock.MagicMock, _machine: mock.MagicMock
    ) -> None:
        report = builder.collect()
        self.assertTrue(report["toolchain_ready"])
        self.assertEqual(report["checks"]["cmake"]["version"], "3.27.0")
        for call in run.call_args_list:
            self.assertEqual(call.kwargs["timeout"], 10)
            self.assertEqual(call.kwargs["stdin"], subprocess.DEVNULL)
            self.assertEqual(call.kwargs["stderr"], subprocess.DEVNULL)

    @mock.patch.object(builder.subprocess, "run", side_effect=FileNotFoundError("sensitive path"))
    def test_missing_tools_fail_without_exposing_error(
        self, _run: mock.MagicMock, _system: mock.MagicMock, _machine: mock.MagicMock
    ) -> None:
        report = builder.collect()
        self.assertFalse(report["toolchain_ready"])
        self.assertEqual(report["checks"]["xcode"], {"status": "missing"})
        self.assertNotIn("sensitive path", str(report))

    @mock.patch.object(builder.subprocess, "run")
    def test_old_sdk_fails(
        self, run: mock.MagicMock, _system: mock.MagicMock, _machine: mock.MagicMock
    ) -> None:
        def old_sdk(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            if command == ["xcrun", "--sdk", "macosx", "--show-sdk-version"]:
                return subprocess.CompletedProcess(command, 0, stdout="26.4\n")
            return tool_result(command, **kwargs)

        run.side_effect = old_sdk
        report = builder.collect()
        self.assertFalse(report["toolchain_ready"])
        self.assertEqual(report["checks"]["macos_sdk"]["status"], "too_old")

    @mock.patch.object(builder.subprocess, "run")
    def test_missing_iphoneos_sdk_fails(
        self, run: mock.MagicMock, _system: mock.MagicMock, _machine: mock.MagicMock
    ) -> None:
        def missing_sdk(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            if command == ["xcrun", "--sdk", "iphoneos", "--show-sdk-version"]:
                return subprocess.CompletedProcess(command, 1, stdout="", stderr="sensitive path")
            return tool_result(command, **kwargs)

        run.side_effect = missing_sdk
        report = builder.collect()
        self.assertFalse(report["toolchain_ready"])
        self.assertEqual(report["checks"]["iphoneos_sdk"], {"status": "failed", "exit_code": 1})

    @mock.patch.object(builder.subprocess, "run", side_effect=subprocess.TimeoutExpired("xcrun", 10))
    def test_timeout_fails(
        self, _run: mock.MagicMock, _system: mock.MagicMock, _machine: mock.MagicMock
    ) -> None:
        report = builder.collect()
        self.assertFalse(report["toolchain_ready"])
        self.assertEqual(report["checks"]["macos_sdk"]["status"], "timed_out")

    @mock.patch.object(builder.subprocess, "run")
    def test_windows_runs_no_build_commands(
        self, run: mock.MagicMock, system: mock.MagicMock, _machine: mock.MagicMock
    ) -> None:
        system.return_value = "Windows"
        report = builder.collect()
        self.assertFalse(report["toolchain_ready"])
        self.assertEqual(report["checks"]["darwin"]["status"], "unsupported_host")
        run.assert_not_called()

    @mock.patch.object(builder.subprocess, "run")
    def test_x86_mac_runs_no_build_commands(
        self, run: mock.MagicMock, _system: mock.MagicMock, machine: mock.MagicMock
    ) -> None:
        machine.return_value = "x86_64"
        report = builder.collect()
        self.assertFalse(report["toolchain_ready"])
        self.assertEqual(report["checks"]["arm64"]["status"], "unsupported_architecture")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
