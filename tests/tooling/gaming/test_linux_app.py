#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise Linux app inventory and load metadata against synthetic bundles."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import plistlib
import struct
import sys
import tempfile
import unittest


sys.dont_write_bytecode = True
SOURCE = Path(__file__).resolve().parents[3] / "tools/gaming/verify_linux_app.py"
SPEC = importlib.util.spec_from_file_location("linux_app", SOURCE)
assert SPEC is not None and SPEC.loader is not None
verifier = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verifier)


def text_command(command: int, value: str, header_size: int = 24) -> bytes:
    text = value.encode() + b"\0"
    size = (header_size + len(text) + 7) // 8 * 8
    return (struct.pack("<III", command, size, header_size) +
            b"\0" * (header_size - 12) + text).ljust(size, b"\0")


def image(*libraries: str, kind: int = 6, platform: int = 2,
          rpaths: tuple[str, ...] = (), commands: tuple[bytes, ...] = (),
          cpu: int = 0x0100000C) -> bytes:
    entries = [struct.pack("<6I", 0x32, 24, platform, 0x1A0000, 0x1A0000, 0)]
    entries.extend(text_command(0xC, name) for name in libraries)
    entries.extend(text_command(0x8000001C, name, 12) for name in rpaths)
    entries.extend(commands)
    payload = b"".join(entries)
    return struct.pack("<8I", 0xFEEDFACF, cpu, 0, kind, len(entries), len(payload), 0, 0) + payload


class LinuxAppTests(unittest.TestCase):
    def setUp(self) -> None:
        self.scratch = tempfile.TemporaryDirectory(prefix="uml-linux-app-")
        self.addCleanup(self.scratch.cleanup)
        self.app = Path(self.scratch.name) / "Kernarium.app"
        self.app.mkdir()
        (self.app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": "Kernarium"}))
        self.main = self.app / "Kernarium"
        self.main.write_bytes(image(kind=2, rpaths=("@executable_path/Frameworks",)))
        self.framework("KRuntime_6_18_4K")

    def framework(self, name: str) -> Path:
        framework = self.app / "Frameworks" / f"{name}.framework"
        framework.mkdir(parents=True)
        (framework / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": name}))
        (framework / name).write_bytes(image("/usr/lib/libSystem.B.dylib"))
        return framework

    def test_linux_inventory_is_accepted(self) -> None:
        self.assertEqual(verifier.verify(self.app), [])

    def test_android_framework_is_rejected(self) -> None:
        self.framework("KRuntime_Android_6_18_4K")
        self.assertIn("Android runtime or AOT payload present", verifier.verify(self.app))

    def test_android_aot_is_rejected(self) -> None:
        self.framework("UmlArm64Aot")
        self.assertIn("Android runtime or AOT payload present", verifier.verify(self.app))

    def test_android_payloads_are_rejected_anywhere(self) -> None:
        for name in ("test.apk", "test.apex", "guest.kern"):
            with self.subTest(name=name):
                payload = self.app / name
                payload.touch()
                self.assertIn("Android application or guest bundle present", verifier.verify(self.app))
                payload.unlink()

    def test_missing_linux_executable_is_rejected(self) -> None:
        (self.app / "Frameworks/KRuntime_6_18_4K.framework/KRuntime_6_18_4K").unlink()
        self.assertTrue(any("KRuntime_6_18_4K.framework" in error for error in verifier.verify(self.app)))

    def test_multiple_linux_runtimes_are_rejected(self) -> None:
        self.framework("KRuntime_6_19_4K")
        self.assertIn("expected exactly one embedded Linux runtime framework", verifier.verify(self.app))

    def test_executable_cannot_escape_bundle(self) -> None:
        (self.app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": "../elsewhere"}))
        self.assertIn("app: missing or invalid executable name", verifier.verify(self.app))

    def test_malformed_plist_is_rejected(self) -> None:
        (self.app / "Info.plist").write_text("invalid", encoding="utf-8")
        self.assertIn("missing or invalid app Info.plist or executable", verifier.verify(self.app))

    def test_malformed_xml_plist_is_rejected_without_traceback(self) -> None:
        (self.app / "Info.plist").write_text('<?xml version="1.0"?><plist><dict>', encoding="utf-8")
        self.assertRejected("missing or invalid app Info.plist")

    def test_non_dictionary_plist_is_rejected(self) -> None:
        (self.app / "Info.plist").write_bytes(plistlib.dumps(["not a bundle manifest"]))
        self.assertIn("app: missing or invalid executable name", verifier.verify(self.app))

    def assertRejected(self, text: str) -> None:
        errors = verifier.verify(self.app)
        self.assertTrue(any(text in error for error in errors), errors)

    def test_arbitrary_executable_bytes_are_rejected(self) -> None:
        self.main.write_bytes(b"not a Mach-O file")
        self.assertRejected("expected a thin arm64 Mach-O image")

    def test_arbitrary_runtime_bytes_are_rejected(self) -> None:
        binary = self.app / "Frameworks/KRuntime_6_18_4K.framework/KRuntime_6_18_4K"
        binary.write_bytes(b"not a runtime")
        self.assertRejected("expected a thin arm64 Mach-O image")

    def test_file_cannot_impersonate_a_runtime_framework_directory(self) -> None:
        bundle = self.app / "Frameworks/KRuntime_6_18_4K.framework"
        for entry in bundle.iterdir():
            entry.unlink()
        bundle.rmdir()
        bundle.write_bytes(image())
        self.assertRejected("expected exactly one embedded Linux runtime framework")

    def test_renamed_android_dylib_identity_is_rejected(self) -> None:
        binary = self.app / "Frameworks/KRuntime_6_18_4K.framework/KRuntime_6_18_4K"
        binary.write_bytes(image(commands=(text_command(
            0xD, "@rpath/KRuntime_Android_6_18_4K.framework/KRuntime_Android_6_18_4K"),)))
        self.assertRejected("Android runtime or AOT dylib identity present")

    def test_unrecognized_runtime_name_cannot_satisfy_the_linux_requirement(self) -> None:
        original = self.app / "Frameworks/KRuntime_6_18_4K.framework"
        for entry in original.iterdir():
            entry.unlink()
        original.rmdir()
        self.framework("KRuntime_other")
        self.assertRejected("expected exactly one embedded Linux runtime framework")

    def test_framework_manifest_must_name_its_own_executable(self) -> None:
        bundle = self.app / "Frameworks/KRuntime_6_18_4K.framework"
        (bundle / "Elsewhere").write_bytes(image())
        (bundle / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": "Elsewhere"}))
        self.assertRejected("framework executable does not match")

    def test_strong_missing_dependency_is_rejected(self) -> None:
        self.main.write_bytes(image("@rpath/MesaEGL.framework/MesaEGL", kind=2,
                                    rpaths=("@executable_path/Frameworks",)))
        self.assertRejected("unresolved packaged dependency")

    def test_transitive_missing_dependency_is_rejected(self) -> None:
        gpu = self.framework("MesaEGL")
        (gpu / "MesaEGL").write_bytes(image("@rpath/MesaGallium.framework/MesaGallium"))
        self.main.write_bytes(image("@rpath/MesaEGL.framework/MesaEGL", kind=2,
                                    rpaths=("@executable_path/Frameworks",)))
        self.assertRejected("unresolved packaged dependency")

    def test_bundled_dependency_and_inherited_rpath_are_accepted(self) -> None:
        first = self.framework("MesaEGL")
        (first / "MesaEGL").write_bytes(image("@rpath/MesaGallium.framework/MesaGallium"))
        self.framework("MesaGallium")
        self.main.write_bytes(image("@rpath/MesaEGL.framework/MesaEGL", kind=2,
                                    rpaths=("@executable_path/Frameworks",)))
        self.assertEqual(verifier.verify(self.app), [])

    def test_dlopen_runtime_dependencies_are_checked(self) -> None:
        binary = self.app / "Frameworks/KRuntime_6_18_4K.framework/KRuntime_6_18_4K"
        binary.write_bytes(image("@loader_path/../KosmicKrisp.framework/KosmicKrisp"))
        self.assertRejected("unresolved packaged dependency")
        self.framework("KosmicKrisp")
        self.assertEqual(verifier.verify(self.app), [])

    def test_dependency_cannot_be_satisfied_with_a_resource_file(self) -> None:
        resource = self.app / "Frameworks/NotALibrary"
        resource.write_bytes(b"resource bytes")
        self.main.write_bytes(image("@executable_path/Frameworks/NotALibrary", kind=2))
        self.assertRejected("dependency is not a packaged Mach-O dylib")

    def test_absolute_non_system_dependencies_are_rejected(self) -> None:
        self.main.write_bytes(image("/opt/local/lib/libexample.dylib", kind=2))
        self.assertRejected("unsupported dependency or rpath location")

    def test_system_prefix_cannot_hide_path_traversal(self) -> None:
        self.main.write_bytes(image("/usr/lib/../../opt/libexample.dylib", kind=2))
        self.assertRejected("unsupported dependency or rpath location")

    def test_dependency_cannot_escape_app(self) -> None:
        self.main.write_bytes(image("@executable_path/../other.dylib", kind=2))
        self.assertRejected("dependency path escapes the app")

    def test_rpath_cannot_escape_app(self) -> None:
        self.main.write_bytes(image("@rpath/other.dylib", kind=2,
                                    rpaths=("@executable_path/..",)))
        self.assertRejected("dependency path escapes the app")

    def test_rpath_suffix_cannot_be_an_absolute_system_path(self) -> None:
        self.main.write_bytes(image("@rpath//usr/lib/Absent.dylib", kind=2,
                                    rpaths=("@executable_path/Frameworks",)))
        self.assertRejected("dependency path escapes its rpath")

    def test_missing_weak_dependency_is_optional(self) -> None:
        self.main.write_bytes(image(kind=2, rpaths=("@executable_path/Frameworks",),
                                    commands=(text_command(0x80000018, "@rpath/Optional.dylib"),)))
        self.assertEqual(verifier.verify(self.app), [])

    def test_android_dependency_rejected_even_if_weak_and_not_packaged(self) -> None:
        self.main.write_bytes(image(kind=2, commands=(text_command(
            0x80000018, "@rpath/KRuntime_Android_6_18_4K.framework/KRuntime_Android_6_18_4K"),)))
        self.assertRejected("Android runtime or AOT dependency present")

    def test_wrong_cpu_platform_and_filetype_are_rejected(self) -> None:
        for contents in (image(kind=2, cpu=0x01000007), image(kind=2, platform=1), image(kind=6)):
            with self.subTest(contents=contents):
                self.main.write_bytes(contents)
                self.assertTrue(verifier.verify(self.app))

    def test_device_and_simulator_images_cannot_be_mixed(self) -> None:
        self.main.write_bytes(image(kind=2, platform=7))
        self.assertRejected("mixed iOS device and Simulator")

    def test_simulator_bundle_is_valid_without_device_claim(self) -> None:
        self.main.write_bytes(image(kind=2, platform=7))
        binary = self.app / "Frameworks/KRuntime_6_18_4K.framework/KRuntime_6_18_4K"
        binary.write_bytes(image(platform=7))
        self.assertEqual(verifier.verify(self.app), [])

    def test_malformed_load_commands_fail_closed(self) -> None:
        commands = (
            struct.pack("<II", 0xC, 0),
            struct.pack("<II", 0xC, 8),
            struct.pack("<6I", 0xC, 24, 25, 0, 0, 0),
            struct.pack("<6I", 0xC, 24, 24, 0, 0, 0),
            struct.pack("<6I", 0xC, 24, 8, 0, 0, 0),
            struct.pack("<6I", 0x32, 24, 2, 0, 0, 1),
        )
        for command in commands:
            with self.subTest(command=command):
                self.main.write_bytes(image(kind=2, commands=(command,)))
                self.assertTrue(verifier.verify(self.app))

    def test_truncated_load_commands_are_rejected(self) -> None:
        self.main.write_bytes(image(kind=2)[:-1])
        self.assertRejected("truncated load commands")

    def test_unsupported_embedded_image_cannot_hide_as_a_resource(self) -> None:
        (self.app / "Resource").write_bytes(b"\xca\xfe\xba\xbe" + b"\0" * 28)
        self.assertRejected("expected a thin arm64 Mach-O image")

    def test_oversized_load_command_region_is_rejected_before_read(self) -> None:
        self.main.write_bytes(struct.pack("<8I", 0xFEEDFACF, 0x0100000C, 0, 2,
                                          1, 0xFFFFFFFF, 0, 0))
        self.assertRejected("invalid load command bounds")

    def test_android_guest_directory_is_rejected(self) -> None:
        (self.app / "guest.kern").mkdir()
        self.assertRejected("Android application or guest bundle present")

    def test_unreadable_inventory_is_a_failure(self) -> None:
        from unittest.mock import patch
        def blocked(_app, onerror, followlinks):
            onerror(PermissionError("fixture directory unreadable"))
            return iter(())
        with patch.object(verifier.os, "walk", side_effect=blocked):
            self.assertRejected("cannot enumerate the complete app inventory")

    @unittest.skipUnless(hasattr(__import__("os"), "mkfifo"), "POSIX FIFO required")
    def test_nonregular_manifest_is_rejected_without_opening_it(self) -> None:
        import os
        manifest = self.app / "Info.plist"
        manifest.unlink()
        os.mkfifo(manifest)
        self.assertRejected("Info.plist must be a regular file")

    def test_symlinked_app_root_is_rejected(self) -> None:
        alias = Path(self.scratch.name) / "Alias.app"
        try:
            alias.symlink_to(self.app, target_is_directory=True)
        except OSError:
            self.skipTest("creating symlinks is unavailable")
        self.assertTrue(verifier.verify(alias))


if __name__ == "__main__":
    unittest.main()
