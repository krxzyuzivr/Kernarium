#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Collect non-destructive Linux gaming host and graphics observations."""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path


COMMANDS = (
    "FEXInterpreter",
    "FEXBash",
    "FEXRootFSFetcher",
    "heroic",
    "wine",
    "wine64",
    "proton",
    "steam",
    "vulkaninfo",
    "glxinfo",
    "gamescope",
    "mangohud",
    "pipewire",
    "wpctl",
    "pactl",
    "evtest",
    "libinput",
    "bluetoothctl",
)

OVERRIDE_VARIABLES = (
    "DRI_PRIME",
    "DXVK_FILTER_DEVICE_NAME",
    "FEX_CONFIG",
    "FEX_ROOTFS",
    "FEX_ROOTFS_PATH",
    "GALLIUM_DRIVER",
    "LIBGL_ALWAYS_SOFTWARE",
    "MESA_LOADER_DRIVER_OVERRIDE",
    "MESA_VK_DEVICE_SELECT",
    "VK_ADD_DRIVER_FILES",
    "VK_ADD_LAYER_PATH",
    "VK_DRIVER_FILES",
    "VK_ICD_FILENAMES",
    "VK_INSTANCE_LAYERS",
    "VK_LAYER_PATH",
    "WINEPREFIX",
)

OS_RELEASE_KEYS = ("ID", "ID_LIKE", "VERSION_ID", "PRETTY_NAME")
SOFTWARE_MARKERS = (
    "lavapipe",
    "llvmpipe",
    "softpipe",
    "swiftshader",
    "software rasterizer",
    "software renderer",
)


def parse_os_release(contents: str) -> dict[str, str]:
    """Parse selected os-release values without evaluating shell syntax."""
    values: dict[str, str] = {}
    for line in contents.splitlines():
        key, separator, value = line.partition("=")
        if not separator or key not in OS_RELEASE_KEYS:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def parse_cpuinfo(contents: str) -> dict[str, object]:
    """Return non-unique CPU descriptions and common reported ISA features."""
    descriptions: set[str] = set()
    feature_sets: list[set[str]] = []
    current_features: set[str] | None = None
    for line in contents.splitlines() + [""]:
        if not line.strip():
            if current_features is not None:
                feature_sets.append(current_features)
                current_features = None
            continue
        key, separator, value = line.partition(":")
        if not separator:
            continue
        key = key.strip().lower()
        value = value.strip()
        if key in {"model name", "hardware", "processor"}:
            if value and not value.isdecimal():
                descriptions.add(value)
        elif key in {"features", "flags"}:
            current_features = set(value.split())
    common = sorted(set.intersection(*feature_sets)) if feature_sets else []
    return {"models": sorted(descriptions), "common_features": common}


def parse_meminfo(contents: str) -> int | None:
    """Return MemTotal in bytes, or None when procfs does not report it."""
    for line in contents.splitlines():
        key, separator, value = line.partition(":")
        if key == "MemTotal" and separator:
            match = re.fullmatch(r"\s*(\d+)\s+kB\s*", value)
            if match:
                return int(match.group(1)) * 1024
    return None


def parse_vulkan_summary(contents: str) -> list[dict[str, object]]:
    """Parse only public device summary fields from vulkaninfo output."""
    devices: list[dict[str, object]] = []
    current: dict[str, str] | None = None
    fields = {
        "deviceName": "name",
        "deviceType": "type",
        "driverName": "driver",
        "driverInfo": "driver_info",
        "apiVersion": "api_version",
    }

    def finish() -> None:
        nonlocal current
        if current is None:
            return
        if current:
            markers = " ".join(current.values()).lower()
            kind = current.get("type", "").lower()
            if "cpu" in kind or any(marker in markers for marker in SOFTWARE_MARKERS):
                current["renderer_kind"] = "software"
            elif "virtual_gpu" in kind:
                current["renderer_kind"] = "virtual"
            elif "integrated_gpu" in kind or "discrete_gpu" in kind:
                current["renderer_kind"] = "hardware"
            else:
                current["renderer_kind"] = "unknown"
            devices.append(current)
        current = None

    for line in contents.splitlines():
        if re.match(r"^\s*GPU\d+\s*:", line):
            finish()
            current = {}
            continue
        if current is None:
            continue
        match = re.match(r"^\s*(deviceName|deviceType|driverName|driverInfo|apiVersion)\s*=\s*(.*?)\s*$", line)
        if match:
            current[fields[match.group(1)]] = match.group(2)
    finish()
    return devices


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except (OSError, UnicodeError):
        return None


def _read_device_tree(path: Path, *, multiple: bool = False) -> str | list[str] | None:
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    values = [value.decode("utf-8", errors="replace") for value in raw.split(b"\0") if value]
    if multiple:
        return values
    return values[0] if values else None


def _drm_devices(sys_root: Path) -> list[dict[str, str]]:
    devices: list[dict[str, str]] = []
    for card in sorted(sys_root.glob("class/drm/card[0-9]*")):
        if not re.fullmatch(r"card\d+", card.name):
            continue
        entry: dict[str, str] = {"card": card.name}
        for attr in ("vendor", "device"):
            value = _read_text(card / "device" / attr)
            if value:
                entry[attr] = value
        try:
            entry["driver"] = (card / "device" / "driver").resolve(strict=True).name
        except OSError:
            pass
        if len(entry) > 1:
            devices.append(entry)
    return devices


def _vulkan_observation() -> dict[str, object]:
    executable = shutil.which("vulkaninfo")
    if executable is None:
        return {"status": "not_on_path", "devices": [], "hardware_rendering_proven": False}
    try:
        completed = subprocess.run(
            [executable, "--summary"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"status": "timed_out", "devices": [], "hardware_rendering_proven": False}
    except OSError:
        return {"status": "could_not_run", "devices": [], "hardware_rendering_proven": False}

    devices = parse_vulkan_summary(completed.stdout)
    status = "completed" if completed.returncode == 0 else "failed"
    return {
        "status": status,
        "exit_code": completed.returncode,
        "devices": devices,
        "hardware_rendering_proven": False,
        "interpretation": "Device enumeration does not prove an application uses the hardware renderer.",
    }


def collect(*, include_vulkan: bool = False) -> dict[str, object]:
    """Collect observations from the current Linux environment."""
    if not sys.platform.startswith("linux"):
        raise RuntimeError("This probe only supports a running Linux environment.")

    proc = Path("/proc")
    sysfs = Path("/sys")
    dev = Path("/dev")
    os_release = _read_text(Path("/etc/os-release"))
    cpuinfo = _read_text(proc / "cpuinfo")
    meminfo = _read_text(proc / "meminfo")
    kvm = dev / "kvm"

    report: dict[str, object] = {
        "observed_environment": {
            "os": parse_os_release(os_release) if os_release else {},
            "architecture": platform.machine(),
            "kernel_release": platform.release(),
            "page_size_bytes": os.sysconf("SC_PAGE_SIZE"),
            "ram_total_bytes": parse_meminfo(meminfo) if meminfo else None,
            "cpu": parse_cpuinfo(cpuinfo) if cpuinfo else {"models": [], "common_features": []},
            "device_tree": {
                "model": _read_device_tree(sysfs / "firmware/devicetree/base/model"),
                "compatible": _read_device_tree(sysfs / "firmware/devicetree/base/compatible", multiple=True),
            },
            "drm_devices": _drm_devices(sysfs),
            "kvm_device_observation": {
                "present": kvm.exists(),
                "readable": os.access(kvm, os.R_OK),
                "writable": os.access(kvm, os.W_OK),
                "interpretation": "Device access alone does not prove usable virtualization support.",
            },
        },
        "commands_on_path": {name: shutil.which(name) is not None for name in COMMANDS},
        "command_availability_interpretation": "PATH availability does not prove a package is complete or a command can launch.",
        "environment_override_names_present": [
            name for name in OVERRIDE_VARIABLES if name in os.environ
        ],
        "target_identity_limit": "Reported properties describe this running environment, which may be virtualized; they do not identify the physical host.",
        "gaming_success": {
            "fex_execution_tested": False,
            "heroic_launch_tested": False,
            "game_install_launch_rendering_tested": False,
        },
    }
    if include_vulkan:
        report["vulkaninfo"] = _vulkan_observation()
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--vulkan",
        action="store_true",
        help="Run `vulkaninfo --summary` with a 15 second timeout.",
    )
    args = parser.parse_args()
    try:
        report = collect(include_vulkan=args.vulkan)
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
        return 2
    json.dump(report, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
