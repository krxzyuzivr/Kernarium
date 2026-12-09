#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the Apple ARM64 build tools without installing or building anything."""

from __future__ import annotations

import json
import platform
import re
import subprocess
import sys


def check_version(
    command: list[str], pattern: str, minimum: tuple[int, ...] = ()
) -> dict[str, object]:
    try:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
    except FileNotFoundError:
        return {"status": "missing"}
    except subprocess.TimeoutExpired:
        return {"status": "timed_out"}
    except OSError:
        return {"status": "could_not_run"}
    if result.returncode:
        return {"status": "failed", "exit_code": result.returncode}
    match = re.search(pattern, result.stdout, re.MULTILINE)
    if match is None:
        return {"status": "unrecognized_version"}
    version = match.group(1)
    numbers = tuple(int(part) for part in version.split("."))
    width = max(len(numbers), len(minimum))
    compatible = numbers + (0,) * (width - len(numbers)) >= minimum + (0,) * (width - len(minimum))
    observation: dict[str, object] = {
        "status": "pass" if compatible else "too_old",
        "version": version,
    }
    if minimum:
        observation["minimum"] = ".".join(str(part) for part in minimum)
    return observation


def collect() -> dict[str, object]:
    darwin = platform.system() == "Darwin"
    arm64 = platform.machine().lower() == "arm64"
    checks: dict[str, dict[str, object]] = {
        "darwin": {"status": "pass" if darwin else "unsupported_host"},
        "arm64": {"status": "pass" if arm64 else "unsupported_architecture"},
    }
    # Deployment floors are owned by cmake/toolchains/Apple.cmake. An SDK
    # below its platform's floor cannot build that platform's products.
    tools = (
        ("xcode", ["xcodebuild", "-version"], r"^Xcode (\d+(?:\.\d+)*)\s*$", ()),
        ("macos_sdk", ["xcrun", "--sdk", "macosx", "--show-sdk-version"], r"^(\d+(?:\.\d+)*)\s*$", (27, 0)),
        ("iphoneos_sdk", ["xcrun", "--sdk", "iphoneos", "--show-sdk-version"], r"^(\d+(?:\.\d+)*)\s*$", (26, 0)),
        ("cmake", ["cmake", "--version"], r"^cmake version (\d+(?:\.\d+)*)\s*$", (3, 27)),
        ("ninja", ["ninja", "--version"], r"^(\d+(?:\.\d+)*)\s*$", ()),
    )
    for name, command, pattern, minimum in tools:
        checks[name] = (
            check_version(command, pattern, minimum)
            if darwin and arm64
            else {"status": "not_checked_on_unsupported_host"}
        )
    return {
        "checks": checks,
        "toolchain_ready": all(check["status"] == "pass" for check in checks.values()),
        "scope": "Tool versions only; dependencies, accepted kernel artifacts, signing, builds, device boot, and gaming remain unverified.",
    }


def main() -> int:
    report = collect()
    json.dump(report, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0 if report["toolchain_ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
