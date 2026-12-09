#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check a Linux app's payload inventory and packaged Mach-O dependencies.

This gate reads the thin arm64 images produced by the iOS build. It does not
validate code signatures, symbol binding, guest image contents or behavior.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import plistlib
import posixpath
import re
import stat
import struct
import sys
from typing import NamedTuple
from xml.parsers.expat import ExpatError


MACHO_MAGIC = b"\xcf\xfa\xed\xfe"
IMAGE_MAGICS = {MACHO_MAGIC, b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe",
                b"\xfe\xed\xfa\xce", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca",
                b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca"}
DYLIB_COMMANDS = {0xC, 0x20, 0x80000018, 0x8000001F, 0x80000023}
WEAK_DYLIB = 0x80000018
MAX_LOAD_COMMAND_BYTES = 16 * 1024 * 1024
LINUX_RUNTIME = re.compile(r"KRuntime_\d+_\d+_4K\.framework\Z")


class Image(NamedTuple):
    kind: int
    platform: int
    libraries: tuple[tuple[str, bool], ...]
    rpaths: tuple[str, ...]
    identity: str | None


def read_image(path: Path) -> Image:
    """Read bounded load metadata, without loading the embedded Linux kernel."""
    with path.open("rb") as stream:
        header = stream.read(32)
        if len(header) != 32 or header[:4] != MACHO_MAGIC:
            raise ValueError("expected a thin arm64 Mach-O image")
        _, cpu, _, kind, count, size, _, _ = struct.unpack("<8I", header)
        if cpu != 0x0100000C or kind not in {2, 6, 8}:
            raise ValueError("expected an arm64 executable, dylib or bundle")
        if size > MAX_LOAD_COMMAND_BYTES or count > size // 8:
            raise ValueError("invalid load command bounds")
        data = stream.read(size)
        if len(data) != size:
            raise ValueError("truncated load commands")
    offset = 0
    platforms = []
    libraries = []
    rpaths = []
    identity = None
    for _ in range(count):
        if offset + 8 > len(data):
            raise ValueError("truncated load command header")
        command, length = struct.unpack_from("<II", data, offset)
        if length < 8 or length % 8 or length > len(data) - offset:
            raise ValueError("invalid load command size")
        entry = data[offset:offset + length]
        if command in DYLIB_COMMANDS or command in {0xD, 0x8000001C}:
            minimum = 12 if command == 0x8000001C else 24
            if length < minimum:
                raise ValueError("truncated dylib or rpath command")
            start = struct.unpack_from("<I", entry, 8)[0]
            if not minimum <= start < length or b"\0" not in entry[start:]:
                raise ValueError("invalid dylib or rpath name bounds")
            name = entry[start:].split(b"\0", 1)[0].decode("utf-8")
            if not name or any(ord(character) < 32 for character in name) or "\\" in name:
                raise ValueError("invalid dylib or rpath name")
            if command in DYLIB_COMMANDS:
                libraries.append((name, command == WEAK_DYLIB))
            elif command == 0xD:  # LC_ID_DYLIB
                if identity is not None:
                    raise ValueError("duplicate dylib identity")
                identity = name
            else:
                rpaths.append(name)
        elif command == 0x32:  # LC_BUILD_VERSION
            if length < 24:
                raise ValueError("truncated build version command")
            platform, _, _, tools = struct.unpack_from("<4I", entry, 8)
            if tools > (length - 24) // 8:
                raise ValueError("truncated build tools")
            platforms.append(platform)
        offset += length
    if offset != size or len(platforms) != 1 or platforms[0] not in {2, 7}:
        raise ValueError("expected complete load commands for one iOS platform")
    return Image(kind, platforms[0], tuple(libraries), tuple(rpaths), identity)


def android_dependency(name: str) -> bool:
    parts = name.casefold().split("/")
    return any(part.startswith("kruntime_android_") or
               part in {"umlarm64aot", "umlarm64aot.framework"} for part in parts)


def system_library(name: str) -> bool:
    normalized = posixpath.normpath(name)
    return normalized.startswith(("/usr/lib/", "/System/Library/"))


def executable_of(bundle: Path) -> Path:
    if not stat.S_ISREG((bundle / "Info.plist").lstat().st_mode):
        raise ValueError("Info.plist must be a regular file")
    with (bundle / "Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    name = info.get("CFBundleExecutable", "") if isinstance(info, dict) else ""
    if not isinstance(name, str) or name in {"", ".", ".."} or any(
        character in name for character in ("/", "\\", "\0", ":")
    ):
        raise ValueError("missing or invalid executable name")
    executable = bundle / name
    if not stat.S_ISREG(executable.lstat().st_mode):
        raise ValueError("missing executable")
    return executable


def check_dependencies(app: Path, main: Path, images: dict[Path, Image]) -> list[str]:
    errors = []
    if main not in images:
        return errors

    def expanded(name: str, loader: Path) -> str:
        for token, base in (("@loader_path", loader.parent),
                            ("@executable_path", main.parent)):
            if name == token or name.startswith(token + "/"):
                path = (base / name[len(token):].lstrip("/")).resolve()
                if not path.is_relative_to(app):
                    raise ValueError("dependency path escapes the app")
                return str(path)
        if name.startswith("/") and system_library(name):
            return posixpath.normpath(name)
        raise ValueError("unsupported dependency or rpath location")

    inherited = images[main].rpaths
    main_paths = tuple(expanded(name, main) for name in inherited)
    pending = [(path, main_paths) for path in images]
    visited = set()
    while pending:
        path, inherited_paths = pending.pop()
        if (path, inherited_paths) in visited:
            continue
        visited.add((path, inherited_paths))
        if len(visited) > 10000:
            raise ValueError("dependency graph exceeds verification bounds")
        image = images[path]
        label = path.relative_to(app).as_posix()
        try:
            paths = tuple(dict.fromkeys((*[expanded(name, path) for name in image.rpaths],
                                        *inherited_paths)))
            for name, weak in image.libraries:
                if android_dependency(name):
                    errors.append(f"{label}: Android runtime or AOT dependency present")
                    continue
                if name.startswith("@rpath/"):
                    suffix = name[len("@rpath/"):]
                    if not suffix or suffix.startswith("/") or ".." in suffix.split("/"):
                        raise ValueError("dependency path escapes its rpath")
                    candidates = [Path(directory) / suffix for directory in paths]
                else:
                    candidates = [Path(expanded(name, path))]
                found = False
                for candidate in candidates:
                    if system_library(candidate.as_posix()):
                        found = True
                        break
                    if candidate.is_file():
                        target = candidate.resolve()
                        if not target.is_relative_to(app):
                            raise ValueError("dependency path escapes the app")
                        if target not in images or images[target].kind != 6:
                            raise ValueError("dependency is not a packaged Mach-O dylib")
                        pending.append((target, paths))
                        found = True
                        break
                if not found and not weak:
                    errors.append(f"{label}: unresolved packaged dependency {name}")
        except ValueError as error:
            errors.append(f"{label}: {error}")
    return errors


def verify(app: Path) -> list[str]:
    """Check packaged load metadata; boot and guest contents need other gates."""
    if app.is_symlink() or not app.is_dir() or app.suffix != ".app":
        return ["expected an existing .app directory"]
    app = app.resolve()
    errors: list[str] = []
    try:
        main = executable_of(app)
    except (OSError, plistlib.InvalidFileException, ExpatError):
        errors.append("missing or invalid app Info.plist or executable")
        main = None
    except ValueError as error:
        errors.append(f"app: {error}")
        main = None

    frameworks = app / "Frameworks"
    linux_runtimes: list[Path] = []
    files: list[Path] = []
    bundles: list[Path] = []
    entries: list[Path] = []
    def walk_error(_error: OSError) -> None:
        errors.append("cannot enumerate the complete app inventory")
    for directory, directories, filenames in os.walk(app, onerror=walk_error, followlinks=False):
        for name in directories + filenames:
            entry = Path(directory) / name
            entries.append(entry)
            try:
                mode = entry.lstat().st_mode
            except OSError:
                errors.append("cannot inspect the complete app inventory")
                continue
            if stat.S_ISLNK(mode):
                errors.append("symlinks in the app require a separate payload audit")
            elif not stat.S_ISREG(mode) and not stat.S_ISDIR(mode):
                errors.append("nonregular payload in app")
            elif stat.S_ISREG(mode):
                files.append(entry)
            if entry.suffix == ".framework" and stat.S_ISDIR(mode):
                bundles.append(entry)

    for entry in entries:
        name = entry.name
        if android_dependency(name):
            errors.append("Android runtime or AOT payload present")
        if entry.suffix.lower() in {".apk", ".apex", ".kern"}:
            errors.append("Android application or guest bundle present")
        if entry in bundles and entry.parent == frameworks and name.startswith("KRuntime_"):
            if LINUX_RUNTIME.fullmatch(name):
                linux_runtimes.append(entry)
            else:
                errors.append("unrecognized runtime framework")
    if len(linux_runtimes) != 1:
        errors.append("expected exactly one embedded Linux runtime framework")
    required = {main: 2} if main is not None else {}
    for bundle in bundles:
        try:
            binary = executable_of(bundle)
            if binary.name != bundle.stem:
                raise ValueError("framework executable does not match its bundle name")
            required[binary] = 6
        except (OSError, ValueError, plistlib.InvalidFileException, ExpatError) as error:
            errors.append(f"{bundle.relative_to(app).as_posix()}: {error}")
    images = {}
    for entry in files:
        try:
            with entry.open("rb") as stream:
                magic = stream.read(4)
            if magic in IMAGE_MAGICS or entry in required or entry.suffix == ".dylib":
                image = read_image(entry)
                if entry in required and image.kind != required[entry]:
                    raise ValueError("incorrect Mach-O file type")
                if image.identity and android_dependency(image.identity):
                    raise ValueError("Android runtime or AOT dylib identity present")
                images[entry] = image
        except (OSError, ValueError, struct.error) as error:
            errors.append(f"{entry.relative_to(app).as_posix()}: {error}")
    if main in images:
        for entry, image in images.items():
            if image.platform != images[main].platform:
                errors.append(f"{entry.relative_to(app).as_posix()}: mixed iOS device and Simulator platforms")
        try:
            errors.extend(check_dependencies(app, main, images))
        except ValueError as error:
            errors.append(f"app: {error}")
    return sorted(set(errors))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    args = parser.parse_args()
    errors = verify(args.app)
    for error in errors:
        print(f"Linux app verification: {error}", file=sys.stderr)
    if errors:
        return 1
    print("Linux app inventory and packaged dependency paths accepted; signing, symbol binding, guest image contents, boot and rendering remain unverified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
