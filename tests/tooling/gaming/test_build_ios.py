#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check build refusal paths without invoking an Apple build or signing tools."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
SOURCE = Path(__file__).resolve().parents[3] / "tools/gaming/build_ios.py"
SPEC = importlib.util.spec_from_file_location("build_ios", SOURCE)
assert SPEC is not None and SPEC.loader is not None
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


class BuildGateTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="uml-ios-build-")
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)

    def test_descriptors_are_data_not_shell(self):
        path = self.root / "descriptor.env"
        path.write_text("# notice\nNAME='$(touch anything)'\n", encoding="utf-8")
        self.assertEqual(builder.descriptor(path), {"NAME": "$(touch anything)"})
        self.assertFalse((self.root / "anything").exists())

    def test_ambiguous_descriptors_are_refused(self):
        for text in ("NAME=a\nNAME=b\n", "NAME=a b\n", "export NAME=a\n", "NAME=\n"):
            with self.subTest(text=text):
                path = self.root / "descriptor.env"
                path.write_text(text, encoding="utf-8")
                with self.assertRaises(ValueError):
                    builder.descriptor(path)

    def test_descriptor_paths_cannot_traverse_directories(self):
        for value in ("..", "../other", "a/b", "a\\b", ""):
            with self.subTest(value=value), self.assertRaises(ValueError):
                builder.child_path(self.root, value)

    def test_output_never_replaces_an_existing_build(self):
        output = self.root / ".build/candidate"
        output.mkdir(parents=True)
        sentinel = output / "keep"
        sentinel.write_text("existing", encoding="utf-8")
        with self.assertRaises(ValueError):
            builder.output_path(self.root, output)
        self.assertEqual(sentinel.read_text(), "existing")

    def test_output_cannot_use_build_root_or_source(self):
        for output in (self.root, self.root / ".build", self.root / "Kernarium"):
            with self.subTest(output=output), self.assertRaises(ValueError):
                builder.output_path(self.root, output)

    def invoke(self, files, system="Darwin", machine="arm64", dirty=False):
        output, errors = io.StringIO(), io.StringIO()
        clean = subprocess.CompletedProcess([], 0, stdout=b" M changed\n" if dirty else b"")
        with patch.object(builder, "ROOT", self.root), \
                patch.object(builder, "inputs", return_value=files), \
                patch.object(builder.platform, "system", return_value=system), \
                patch.object(builder.platform, "machine", return_value=machine), \
                patch.object(builder.subprocess, "run", return_value=clean), \
                patch.object(builder, "build") as build, \
                patch.object(sys, "argv", ["build_ios", "--spm-cache", str(self.root),
                    "--output", str(self.root / ".build/candidate"), "--build-number", "2"]), \
                redirect_stdout(output), redirect_stderr(errors):
            result = builder.main()
        return result, build, errors.getvalue()

    def test_missing_inputs_block_compilation_without_output(self):
        result, build, errors = self.invoke({"accepted Linux kernel bundle": self.root / "missing"})
        self.assertEqual(result, 1)
        build.assert_not_called()
        self.assertIn("missing accepted Linux kernel bundle", errors)
        self.assertFalse((self.root / ".build").exists())

    def test_wrong_host_cannot_build_even_with_input_paths(self):
        result, build, errors = self.invoke({"fixture": self.root}, system="Windows", machine="AMD64")
        self.assertEqual(result, 1)
        build.assert_not_called()
        self.assertIn("requires an ARM64 Mac", errors)

    def test_dirty_tree_blocks_release_consumer(self):
        result, build, errors = self.invoke({"fixture": self.root}, dirty=True)
        self.assertEqual(result, 1)
        build.assert_not_called()
        self.assertIn("source tree must be clean", errors)

    def test_present_input_paths_allow_build_dispatch(self):
        result, build, _ = self.invoke({"fixture": self.root})
        self.assertEqual(result, 0)
        build.assert_called_once()
        self.assertFalse((self.root / ".build").exists())

    def test_failed_tool_is_not_ignored(self):
        with patch.object(builder.subprocess, "run", side_effect=subprocess.CalledProcessError(1, ["cmake"])):
            with self.assertRaises(subprocess.CalledProcessError):
                builder.run(self.root, ["cmake"], 30)

    def prepared(self):
        return {name: self.root / name for name in (
            "accepted Linux kernel bundle", "accepted ARM64 boot base",
            "verified iOS GPU prefix", "verified iOS network prefix")}

    def test_failed_artifact_verification_never_reaches_compilation(self):
        calls = []
        def runner(root, command, timeout, **kwargs):
            calls.append(command)
            if "kernel/common/artifacts/verify-kernel-artifact.py" in command:
                raise subprocess.CalledProcessError(1, command)
        with patch.object(builder, "inputs", return_value=self.prepared()), \
                patch.object(builder, "run", side_effect=runner):
            with self.assertRaises(subprocess.CalledProcessError):
                builder.build(self.root, self.root / ".build/out", self.root, 2, 2)
        self.assertFalse(any(command[0] in ("cmake", "sh", "xcodebuild") for command in calls))
        self.assertFalse((self.root / ".build").exists())

    def test_failed_app_verification_never_publishes_an_archive(self):
        calls = []
        output = self.root / ".build/out"
        def runner(root, command, timeout, **kwargs):
            calls.append(command)
            if "tools/gaming/verify_linux_app.py" in command:
                raise subprocess.CalledProcessError(1, command)
        with patch.object(builder, "inputs", return_value=self.prepared()), \
                patch.object(builder, "run", side_effect=runner), \
                patch.object(builder.shutil, "copytree") as publish:
            with self.assertRaises(subprocess.CalledProcessError):
                builder.build(self.root, output, self.root, 2, 2)
        publish.assert_not_called()
        self.assertTrue(any(command[0] == "xcodebuild" for command in calls))
        self.assertFalse(any(command[0] == "ditto" for command in calls))
        self.assertFalse((output / "Kernarium-unsigned.zip").exists())


if __name__ == "__main__":
    unittest.main()
