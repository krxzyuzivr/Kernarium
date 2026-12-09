#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Run the framework packager against build trees and mocked Apple tools.

These fixtures check runtime selection, required inputs and publication. The
adjacent signature test owns validation against real Apple binaries and tools.
"""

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
SCRIPT = Path("Kernarium/scripts/package-ios-frameworks.sh")
LINUX = "KRuntime_6_18_4K"
ANDROID = "KRuntime_Android_6_18_4K"
AOT = "UmlArm64Aot"
CAPABILITIES = {"HostBattery", "HostVideoEncoder"}
GPU = {"MesaEGL", "MesaGallium", "KosmicKrisp"}
TOOLS = ("xcodebuild", "cmake", "otool", "nm", "strip", "python3", "dsymutil", "codesign")
CHECKERS = (
    "check-host-name.py", "check-no-aot-diagnostics.py", "check-no-fexcore.py",
    "check-privacy-manifests.py", "check-software-renderer.py",
)

# One process per external tool, as in a real packaging run. Framework and
# archive contents identify their platform so otool answers from its input.
MOCK_TOOL = r'''
import json
import os
from pathlib import Path
import shutil
import sys

tool, *args = sys.argv[1:]
with open(os.environ["FIXTURE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps([tool, *args]) + "\n")

def platform(path):
    return 7 if "platform=7" in Path(path).read_text() else 2

def slice_name(path):
    return "ios-arm64-simulator" if platform(path) == 7 else "ios-arm64"

if tool == "xcodebuild":
    output = Path(args[args.index("-output") + 1])
    output.mkdir(parents=True)
    (output / "Info.plist").write_text("fixture xcframework\n")
    for index, arg in enumerate(args):
        if arg == "-framework":
            source = Path(args[index + 1])
            target = output / slice_name(source / source.stem)
            shutil.copytree(source, target / source.name)
            symbols = Path(args[index + 3])
            shutil.copytree(symbols, target / "dSYMs" / symbols.name)
        elif arg == "-library":
            source = Path(args[index + 1])
            target = output / slice_name(source)
            target.mkdir(parents=True)
            shutil.copy2(source, target / source.name)
elif tool == "cmake":
    if args[0] == "--build":
        tree = Path(args[1])
        if not tree.is_dir():
            sys.exit("missing build tree")
        target = args[args.index("--target") + 1]
        if target not in ("uml_host_battery", "uml_video_encoder"):
            sys.exit("unexpected build target")
        archive = tree / "darwin/platform" / f"lib{target}.a"
        archive.parent.mkdir(parents=True, exist_ok=True)
        value = 7 if "simulator" in tree.name else 2
        archive.write_text(f"platform={value}\n")
    elif args[:2] == ["-E", "remove_directory"]:
        shutil.rmtree(args[2])
    else:
        sys.exit("unexpected cmake command")
elif tool == "otool":
    source = Path(args[-1])
    contents = source.read_text()
    if args[0] == "-L":
        if "AOT_LINK" in contents:
            print("@rpath/UmlArm64Aot.framework/UmlArm64Aot")
    elif args[0] == "-l":
        print(f"cmd LC_BUILD_VERSION\nplatform {platform(source)}")
        if source.name.startswith("KRuntime_"):
            print("cmd LC_RPATH\npath @loader_path/.. (offset 12)")
    else:
        sys.exit("unexpected otool command")
elif tool == "nm":
    source = Path(args[-1])
    if not source.is_file():
        sys.exit("missing nm input")
    if ".dSYM" in str(source):
        print("00000000 s ___uml_kernel_symbols")
elif tool == "strip":
    if not Path(args[-1]).is_file():
        sys.exit("missing strip input")
elif tool == "dsymutil":
    source = Path(args[0])
    target = Path(args[args.index("-o") + 1])
    dwarf = target / "Contents/Resources/DWARF" / source.name
    dwarf.parent.mkdir(parents=True, exist_ok=True)
    dwarf.write_text(source.read_text())
elif tool == "python3":
    if args[0] == "-B":
        args.pop(0)
    script, *parameters = args
    name = Path(script).name
    if name == "publish-prefix.py":
        source, destination = map(Path, parameters)
        source.rename(destination)
    elif name == os.environ.get("FIXTURE_FAIL_CHECKER"):
        sys.exit("fixture verifier failure")
elif tool not in ("codesign", "verify-gpu"):
    sys.exit("unexpected tool")
'''


def write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


class Fixture:
    def __init__(self, root: Path, flavors=("linux",), sdks=("device", "simulator"),
                 automation=False):
        self.root = root
        self.checkout = root / "checkout"
        self.output = root / "published"
        self.log = root / "calls.jsonl"
        self.bin = root / "bin"
        self.bin.mkdir()
        write(self.checkout / SCRIPT, (ROOT / SCRIPT).read_text(encoding="utf-8"))
        self.helper = root / "mock_tool.py"
        write(self.helper, MOCK_TOOL)
        for tool in TOOLS:
            path = self.bin / tool
            write(path, f'#!/bin/sh\nexec "$FIXTURE_PYTHON" "$FIXTURE_HELPER" {tool} "$@"\n')
            path.chmod(0o755)
        verifier = self.checkout / "dependencies/build-apple-gpu.sh"
        write(verifier, '#!/bin/sh\nexec "$FIXTURE_PYTHON" "$FIXTURE_HELPER" verify-gpu "$@"\n')
        verifier.chmod(0o755)
        for checker in CHECKERS:
            write(self.checkout / "scripts" / checker, "# fixture verification boundary\n")
        write(self.checkout / "dependencies/publish-prefix.py", "# fixture publication boundary\n")
        for header in ("host_battery.hpp", "video_encoder.hpp", "video_decoder.hpp"):
            write(self.checkout / "darwin/platform" / header, "// fixture header\n")
        for manifest in ("KRuntime", *GPU, AOT):
            write(self.checkout / "Kernarium/PrivacyManifests" / f"{manifest}.xcprivacy",
                  "fixture privacy manifest\n")
        for sdk in sdks:
            number = 7 if sdk == "simulator" else 2
            for flavor in flavors:
                tree = self.runtime_tree(sdk, flavor, automation)
                name = LINUX if flavor == "linux" else ANDROID
                marker = "KERNARIUM_BOOT_PAYLOAD\n" if automation and flavor == "linux" else ""
                marker += "AOT_LINK\n" if flavor == "android" else ""
                self.framework(tree / "Kernarium/Runtime", name, number, marker)
                if flavor == "android":
                    self.framework(tree / "lib", AOT, number)
                # Linux-only mode must request these targets from its own
                # tree; Android already builds the battery library by linkage.
                if flavor == "android":
                    write(tree / "darwin/platform/libuml_host_battery.a", f"platform={number}\n")
            for name in GPU if sdk == "device" else GPU - {"KosmicKrisp"}:
                self.framework(self.gpu(sdk) / "Frameworks", name, number,
                               symbols_directory=self.gpu(sdk) / "dSYMs")

    def runtime_tree(self, sdk, flavor, automation=False):
        suffix = "-android-4k" if flavor == "android" else ""
        suffix += "-automation" if automation else ""
        return self.checkout / ".build" / f"kernarium-runtime-ios-{sdk}{suffix}"

    def gpu(self, sdk):
        return self.root / f"gpu-{sdk}"

    def framework(self, parent, name, platform, marker="", symbols_directory=None):
        binary = parent / f"{name}.framework" / name
        write(binary, f"platform={platform}\n{marker}")
        write(binary.parent / "Info.plist", "fixture framework\n")
        symbols = (symbols_directory or parent) / f"{name}.framework.dSYM"
        write(symbols / "Contents/Resources/DWARF" / name, f"platform={platform}\n")

    def package(self, *args, fail_checker=""):
        environment = {
            **os.environ,
            "PATH": str(self.bin) + os.pathsep + os.environ.get("PATH", ""),
            "FIXTURE_PYTHON": Path(sys.executable).as_posix(),
            "FIXTURE_HELPER": self.helper.as_posix(),
            "FIXTURE_LOG": str(self.log),
            "FIXTURE_FAIL_CHECKER": fail_checker,
            "KERNARIUM_XCFRAMEWORK_OUTPUT": self.output.as_posix(),
            "KERNARIUM_DEVICE_GPU_PREFIX": self.gpu("device").as_posix(),
            "KERNARIUM_SIMULATOR_GPU_PREFIX": self.gpu("simulator").as_posix(),
        }
        return subprocess.run([SHELL, str(self.checkout / SCRIPT), *args],
                              env=environment, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=90, check=False)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def published(self):
        return {path.stem for path in self.output.glob("*.xcframework")}


SHELL = shutil.which("sh") or shutil.which("bash")


@unittest.skipUnless(SHELL, "a POSIX shell is required")
class RuntimeSelectionTests(unittest.TestCase):
    def fixture(self, **kwargs):
        scratch = tempfile.TemporaryDirectory(prefix="runtime-selection.")
        self.addCleanup(scratch.cleanup)
        return Fixture(Path(scratch.name), **kwargs)

    def assertSuccess(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_linux_packages_both_sdks_without_any_android_build_tree(self):
        fixture = self.fixture()
        result = fixture.package("--runtimes", "linux", "--sdk", "device", "--sdk", "simulator")
        self.assertSuccess(result)
        self.assertEqual(fixture.published(), {LINUX} | GPU | CAPABILITIES)
        self.assertFalse(list(fixture.checkout.glob(".build/*android*")))
        calls = fixture.calls()
        self.assertNotIn("Android", json.dumps(calls))
        self.assertFalse(any(call[0] in ("dsymutil", "codesign") for call in calls))
        builds = [call for call in calls if call[:2] == ["cmake", "--build"]]
        self.assertEqual(len(builds), 4)
        for sdk in ("device", "simulator"):
            for archive in ("libuml_host_battery.a", "libuml_video_encoder.a"):
                self.assertTrue((fixture.runtime_tree(sdk, "linux") / "darwin/platform" / archive).is_file())
        symbols = fixture.output / f"{LINUX}.xcframework/ios-arm64/dSYMs/{LINUX}.framework.dSYM"
        self.assertTrue(symbols.is_dir())
        self.assertFalse((fixture.output / "KosmicKrisp.xcframework/ios-arm64-simulator").exists())
        for checker in CHECKERS:
            self.assertTrue(any(checker in json.dumps(call) for call in calls), checker)

    def test_linux_simulator_automation_needs_no_device_or_android_inputs(self):
        fixture = self.fixture(sdks=("simulator",), automation=True)
        result = fixture.package("--runtimes", "linux", "--sdk", "simulator", "--automation")
        self.assertSuccess(result)
        self.assertEqual(fixture.published(), {LINUX, "MesaEGL", "MesaGallium"} | CAPABILITIES)
        self.assertFalse((fixture.output / f"{LINUX}.xcframework/ios-arm64").exists())

    def test_default_still_packages_both_runtimes_and_android_aot(self):
        fixture = self.fixture(flavors=("linux", "android"), sdks=("device",))
        self.assertSuccess(fixture.package())
        self.assertEqual(fixture.published(), {LINUX, ANDROID, AOT} | GPU | CAPABILITIES)

    def test_android_mode_needs_no_linux_runtime(self):
        fixture = self.fixture(flavors=("android",))
        self.assertSuccess(fixture.package("--runtimes", "android", "--sdk", "device", "--sdk", "simulator"))
        self.assertEqual(fixture.published(), {ANDROID, AOT} | GPU | CAPABILITIES)

    def test_linux_rejects_android_automation_before_running_tools(self):
        fixture = self.fixture()
        result = fixture.package("--runtimes", "linux", "--android-automation")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("conflicts with --runtimes linux", result.stderr)
        self.assertFalse(fixture.log.exists())

    def test_linux_rejects_a_runtime_that_links_android_aot(self):
        fixture = self.fixture(sdks=("device",))
        binary = fixture.runtime_tree("device", "linux") / f"Kernarium/Runtime/{LINUX}.framework/{LINUX}"
        write(binary, "platform=2\nAOT_LINK\n")
        result = fixture.package("--runtimes", "linux")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("only the Android runtime may", result.stderr)
        self.assertFalse(fixture.output.exists())

    def test_linux_does_not_publish_when_a_verifier_rejects_a_slice(self):
        fixture = self.fixture(sdks=("device",))
        result = fixture.package("--runtimes", "linux", fail_checker="check-privacy-manifests.py")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fails the privacy manifest check", result.stderr)
        self.assertFalse(fixture.output.exists())
        self.assertFalse(list(fixture.root.glob(".kernarium-xcframeworks.*")))

    def test_linux_requires_its_runtime_even_when_android_exists(self):
        fixture = self.fixture(flavors=("android",), sdks=("device",))
        result = fixture.package("--runtimes", "linux")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"{LINUX}.framework", result.stderr)
        self.assertFalse(fixture.output.exists())


if __name__ == "__main__":
    unittest.main()
