#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Build an unsigned Linux-only iOS app from accepted, locally prepared inputs.

This consumer never builds or accepts a kernel, downloads dependencies, signs
an app, or certifies device behavior. Prepare inputs through their owning
producers before running it. Output must be a new directory below .build.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]


def descriptor(path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, separator, value = line.partition("=")
        words = shlex.split(value, comments=True)
        if not separator or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key) or len(words) != 1 or key in result:
            raise ValueError("invalid artifact descriptor")
        result[key] = words[0]
    return result


def child_path(parent: Path, name: str) -> Path:
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise ValueError("artifact descriptor must name a direct child")
    result = parent / name
    if not result.resolve().is_relative_to(parent.resolve()):
        raise ValueError("artifact path escapes its owning directory")
    return result


def inputs(root: Path, spm_cache: Path) -> dict[str, Path]:
    kernel = descriptor(root / "kernel/mainline-6.18/artifacts/accepted-4k.env")
    base = descriptor(root / "tools/rootfs/boot-ramdisk/accepted-aarch64.env")
    base_release = child_path(root / ".build/rootfs", base["UML_BOOT_BASE_RELEASE"])
    return {
        "accepted Linux kernel bundle": child_path(
            root / ".build/kernel/artifacts", kernel["UML_KERNEL_ARTIFACT_DIRECTORY_NAME"]),
        "accepted ARM64 boot base": child_path(base_release, base["UML_BOOT_BASE_FILE"]),
        "verified iOS GPU prefix": root / ".build/dependencies/apple-gpu-vulkan-experiment/ios-device-arm64",
        "verified iOS network prefix": root / ".build/dependencies/ios-device-arm64/network",
        "prepared pinned Swift package cache": spm_cache,
    }


def output_path(root: Path, value: Path) -> Path:
    result = value.resolve()
    build_root = (root / ".build").resolve()
    if result == build_root or not result.is_relative_to(build_root):
        raise ValueError("output must be a new directory below this checkout's .build")
    if result.exists():
        raise ValueError("output already exists; choose a new build directory")
    return result


def run(root: Path, command: list[str], timeout: int, env: dict[str, str] | None = None) -> None:
    # Command output belongs to the caller's local/CI console, never to source.
    subprocess.run(command, cwd=root, stdin=subprocess.DEVNULL,
                   check=True, timeout=timeout, env=env)


def build(root: Path, output: Path, cache: Path, number: int, jobs: int) -> None:
    py = [sys.executable, "-B"]
    artifacts = inputs(root, cache)
    kernel = artifacts["accepted Linux kernel bundle"]
    base = artifacts["accepted ARM64 boot base"]
    # Verification is before any compilation or packaging. The normal CMake
    # preset independently verifies all prefixes and the imported artifact.
    run(root, py + ["tools/gaming/check_apple_builder.py"], 120)
    run(root, py + ["kernel/common/artifacts/verify-kernel-artifact.py",
        "--artifact", str(kernel), "--common-root", "kernel/common",
        "--kernel-metadata", "kernel/mainline-6.18/patches/metadata.env",
        "--abi-metadata", "kernel/common/abi/identity.env"], 180)
    run(root, py + ["kernel/common/artifacts/verify-kernel-artifact.py",
        "--artifact", str(kernel), "--common-root", "kernel/common",
        "--abi-metadata", "kernel/common/abi/identity.env", "--compatible",
        "--expected-family", "mainline-6.18", "--expected-slice", "arm64",
        "--expected-release-series", "6.18",
        "--descriptor", "kernel/mainline-6.18/artifacts/accepted-4k.env"], 180)
    run(root, py + ["tools/rootfs/boot-ramdisk/verify_base.py",
        "--descriptor", "tools/rootfs/boot-ramdisk/accepted-aarch64.env",
        "--archive", str(base)], 120)
    run(root, py + ["scripts/check-embedded-artifacts.py", "--kernel", "arm64", "--decision", ""], 180)
    run(root, ["cmake", "--fresh", "--preset", "kernarium-ios-device",
        "-DUML_MAINLINE_618_KERNEL_ARTIFACT_DIR=" + str(kernel),
        "-DUML_BOOT_BASE_ARCHIVE=" + str(base),
        "-DUML_APPLE_GPU_DEPENDENCY_PREFIX=" + str(artifacts["verified iOS GPU prefix"]),
        "-DUML_IOS_NETWORK_DEPENDENCY_PREFIX=" + str(artifacts["verified iOS network prefix"]),
        "-DUML_KERNARIUM_AUTOMATION_HARNESS=OFF", "-DUML_JIT_MEASUREMENT=OFF",
        "-DUML_AOT_DIAGNOSTICS=OFF"], 1200)
    run(root, ["cmake", "--build", "--preset", "kernarium-ios-device", "--parallel", str(jobs)], 7200)
    package_env = {**os.environ,
        "KERNARIUM_DEVICE_GPU_PREFIX": str(artifacts["verified iOS GPU prefix"]),
        "KERNARIUM_XCFRAMEWORK_OUTPUT": str(root / ".build/kernarium-xcframeworks")}
    run(root, ["sh", "Kernarium/scripts/package-ios-frameworks.sh", "--runtimes", "linux", "--sdk", "device"], 1200, env=package_env)
    output.mkdir(parents=True)
    derived = output / "DerivedData"
    run(root, ["xcodebuild", "-project", "Kernarium/Kernarium.xcodeproj",
        "-scheme", "Kernarium", "-configuration", "Release", "-sdk", "iphoneos",
        "-destination", "generic/platform=iOS", "-derivedDataPath", str(derived),
        "-clonedSourcePackagesDirPath", str(cache), "-disableAutomaticPackageResolution",
        "-onlyUsePackageVersionsFromResolvedFile", "-skipPackageUpdates",
        "CODE_SIGNING_ALLOWED=NO", "CODE_SIGNING_REQUIRED=NO", "CODE_SIGN_IDENTITY=",
        "CURRENT_PROJECT_VERSION=" + str(number), "build"], 3600)
    app = derived / "Build/Products/Release-iphoneos/Kernarium.app"
    run(root, py + ["tools/gaming/verify_linux_app.py", str(app)], 120)
    run(root, py + ["scripts/check-embedded-artifacts.py", "--kernel", "arm64", "--app", str(app), "--decision", ""], 180)
    run(root, py + ["scripts/check-no-fexcore.py", str(app)], 120)
    run(root, py + ["scripts/check-no-aot-diagnostics.py", str(app)], 120)
    run(root, py + ["scripts/check-privacy-manifests.py", str(app)], 120)
    shutil.copytree(app, output / "Kernarium.app", symlinks=True)
    run(root, ["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent",
               str(output / "Kernarium.app"), str(output / "Kernarium-unsigned.zip")], 300)
    print("Built unsigned Linux-only app. Signing/installation, Linux image, persistent storage, device boot and gaming validation remain required.")


def positive(value: str) -> int:
    if not value.isascii() or not value.isdigit() or not 1 <= int(value) <= 999999999:
        raise argparse.ArgumentTypeError("expected an integer between 1 and 999999999")
    return int(value)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spm-cache", type=Path, required=True,
                        help="existing pinned Xcode SourcePackages cache; no package resolution is performed")
    parser.add_argument("--check-inputs", action="store_true", help="check presence and host only; this does not verify or build the inputs")
    parser.add_argument("--output", type=Path, help="new output directory below .build (required for build)")
    parser.add_argument("--build-number", type=positive, help="new app build number (required for build)")
    parser.add_argument("--jobs", type=positive, default=2)
    args = parser.parse_args()
    try:
        if not args.check_inputs and (args.output is None or args.build_number is None):
            parser.error("--output and --build-number are required for a build")
        artifacts = inputs(ROOT, args.spm_cache.resolve())
        problems = ["missing " + name for name, path in artifacts.items() if not path.exists()]
        if platform.system() != "Darwin" or platform.machine().lower() != "arm64":
            problems.insert(0, "requires an ARM64 Mac with the supported Xcode SDKs")
        clean = subprocess.run(["git", "status", "--porcelain", "--untracked-files=normal"],
            cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=True)
        if clean.stdout.strip():
            problems.append("source tree must be clean at the commit being built")
        if problems:
            print("Build blocked:\n" + "\n".join("- " + item for item in problems), file=sys.stderr)
            return 1
        if args.check_inputs:
            print("Input paths present; content verification and compilation have not run.")
            return 0
        output = output_path(ROOT, args.output)
        build(ROOT, output, args.spm_cache.resolve(), args.build_number, min(args.jobs, 64))
        return 0
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print("Build failed: " + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
