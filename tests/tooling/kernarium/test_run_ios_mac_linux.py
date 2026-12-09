#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the Linux macOS launcher with bounded fixture tools and storage."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = Path("Kernarium/scripts/run-ios-mac.sh")
SHELL = shutil.which("sh") or shutil.which("bash")

MOCK_TOOL = r'''
import json
import os
from pathlib import Path
import sys

tool, *args = sys.argv[1:]
with open(os.environ["FIXTURE_LOG"], "a", encoding="utf-8") as log:
    environment = {key: value for key, value in os.environ.items()
                   if key.startswith("TEST_RUNNER_")}
    log.write(json.dumps({"tool": tool, "args": args, "env": environment}) + "\n")
if tool == "python3":
    if args[0] == "-B":
        args.pop(0)
    script, *parameters = args
    if script == "-":
        sys.stdin.read()
        if parameters[0].endswith("images.json"):
            print("fixture/rootfs.erofs")
        else:
            print(os.environ["FIXTURE_CONTAINER"])
    elif Path(script).name == "run_chromium_webgl.py":
        payload = Path(parameters[parameters.index("--kernarium-payload") + 1])
        payload.write_text("fixture Aquarium payload\n")
    elif Path(script).name not in ("check-no-fexcore.py", "check-no-aot-diagnostics.py"):
        sys.exit("unexpected Python helper")
elif tool not in ("cmake", "xcodebuild", "package"):
    sys.exit("unexpected command")
'''


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


class Fixture:
    def __init__(self, root, inputs=True):
        self.root = root
        self.checkout = root / "checkout"
        self.container = root / "container"
        self.container.mkdir()
        self.log = root / "calls.jsonl"
        self.bin = root / "bin"
        self.bin.mkdir()
        self.helper = root / "mock_tool.py"
        write(self.helper, MOCK_TOOL)
        write(self.checkout / SCRIPT, (ROOT / SCRIPT).read_text(encoding="utf-8"))
        for tool in ("cmake", "xcodebuild", "python3"):
            self.executable(self.bin / tool, tool)
        self.executable(self.checkout / "Kernarium/scripts/package-ios-frameworks.sh", "package")
        self.initramfs = self.bin / "uml-initramfs"
        self.executable(self.initramfs, "initramfs")
        if inputs:
            write(self.checkout / "kernel/mainline-6.18/artifacts/accepted-4k.env",
                  "UML_KERNEL_ARTIFACT_DIRECTORY_NAME='fixture'\n")
            (self.checkout / ".build/kernel/artifacts/fixture").mkdir(parents=True)
            write(self.checkout / ".build/rootfs/fixture/rootfs.erofs", "fixture Linux image\n")

    def executable(self, path, tool):
        write(path, f'#!/bin/sh\nexec "$FIXTURE_PYTHON" "$FIXTURE_HELPER" {tool} "$@"\n')
        path.chmod(0o755)

    def run(self, *args):
        environment = {
            **os.environ,
            "PATH": str(self.bin) + os.pathsep + os.environ.get("PATH", ""),
            "FIXTURE_PYTHON": Path(sys.executable).as_posix(),
            "FIXTURE_HELPER": self.helper.as_posix(),
            "FIXTURE_LOG": str(self.log),
            "FIXTURE_CONTAINER": self.container.as_posix(),
        }
        environment.pop("UML_MAINLINE_618_KERNEL_ARTIFACT_DIR", None)
        return subprocess.run([SHELL, str(self.checkout / SCRIPT), *args],
                              env=environment, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=30, check=False)

    def calls(self, tool=None):
        rows = [json.loads(line) for line in self.log.read_text().splitlines()]
        return rows if tool is None else [row for row in rows if row["tool"] == tool]


@unittest.skipUnless(SHELL, "a POSIX shell is required")
class LinuxLauncherTests(unittest.TestCase):
    def fixture(self, **kwargs):
        scratch = tempfile.TemporaryDirectory(prefix="linux-launcher.")
        self.addCleanup(scratch.cleanup)
        return Fixture(Path(scratch.name), **kwargs)

    def assertSuccess(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_android_options_fail_before_reading_artifact_or_running_tools(self):
        for option in ("--guest-bundle", "--android-automation"):
            with self.subTest(option=option):
                fixture = self.fixture(inputs=False)
                result = fixture.run(option)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("use Andarium", result.stderr)
                self.assertIn(option, result.stderr)
                self.assertFalse(fixture.log.exists())

    def test_help_needs_no_artifact_and_offers_linux_options(self):
        fixture = self.fixture(inputs=False)
        result = fixture.run("--help")
        self.assertSuccess(result)
        self.assertIn("--rootfs", result.stdout)
        self.assertIn("--aquarium", result.stdout)
        self.assertNotIn("--guest-bundle", result.stdout)
        self.assertNotIn("--android-automation", result.stdout)
        self.assertFalse(fixture.log.exists())

    def test_default_build_uses_only_linux_runtime_and_packages_linux(self):
        fixture = self.fixture()
        self.assertSuccess(fixture.run())
        builds = fixture.calls("cmake")
        self.assertEqual(len(builds), 2)
        self.assertEqual(builds[0]["args"][:2], ["--preset", "kernarium-ios-device"])
        self.assertEqual(builds[1]["args"][:3], ["--build", "--preset", "kernarium-ios-device"])
        self.assertEqual(fixture.calls("package")[0]["args"], ["--runtimes", "linux"])
        self.assertNotIn("android", json.dumps(fixture.calls()).lower())
        image = fixture.container / "Documents/rootfs.erofs"
        self.assertEqual(image.read_text(), "fixture Linux image\n")
        launch = fixture.calls("xcodebuild")[-1]
        self.assertEqual(launch["args"][-1], "test")
        self.assertEqual(launch["env"]["TEST_RUNNER_KERNARIUM_ROOTFS"], image.name)

    def test_aquarium_keeps_automation_payload_and_linux_selection(self):
        fixture = self.fixture()
        self.assertSuccess(fixture.run("--aquarium", "--initramfs-tool", fixture.initramfs.as_posix()))
        self.assertEqual(fixture.calls("cmake")[0]["args"][:2],
                         ["--preset", "kernarium-ios-device-automation"])
        self.assertEqual(fixture.calls("package")[0]["args"],
                         ["--runtimes", "linux", "--automation"])
        self.assertTrue((fixture.container / "Documents/kernarium-aquarium-payload.cpio").is_file())
        environment = fixture.calls("xcodebuild")[-1]["env"]
        self.assertEqual(environment["TEST_RUNNER_KERNARIUM_BOOT_PAYLOAD"], "kernarium-aquarium-payload.cpio")
        self.assertEqual(environment["TEST_RUNNER_KERNARIUM_SYSTEMD_UNIT"], "uml-aquarium.target")

    def test_explicit_rootfs_and_no_build_preserve_launch_environment(self):
        fixture = self.fixture()
        image = fixture.root / "custom.ext4"
        write(image, "custom Linux image\n")
        self.assertSuccess(fixture.run("--rootfs", image.as_posix(), "--no-build",
                                       "--test-env", "FIXTURE_VALUE=two words",
                                       "--only-testing", "KernariumTests/SelectedTest"))
        self.assertFalse(fixture.calls("cmake"))
        self.assertFalse(fixture.calls("package"))
        self.assertEqual((fixture.container / "Documents/custom.ext4").read_text(), "custom Linux image\n")
        launch = fixture.calls("xcodebuild")[-1]
        self.assertEqual(launch["env"]["TEST_RUNNER_KERNARIUM_ROOTFS"], image.name)
        self.assertEqual(launch["env"]["TEST_RUNNER_FIXTURE_VALUE"], "two words")
        self.assertIn("-only-testing:KernariumTests/SelectedTest", launch["args"])


if __name__ == "__main__":
    unittest.main()
