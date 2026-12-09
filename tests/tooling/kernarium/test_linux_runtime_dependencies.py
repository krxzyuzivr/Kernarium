#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Configure both runtime flavors without compiling Apple framework sources.

The fixture evaluates the real runtime CMake file and captures its direct
links. Artifact validation and Apple build operations are fixture boundaries;
this is not an Apple compilation or a packaged-binary dependency check.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[3]
RUNTIME = Path("Kernarium/Runtime")

FIXTURE = r'''
cmake_minimum_required(VERSION 3.27)
project(runtime_dependencies LANGUAGES NONE)
add_library(accepted_kernel INTERFACE)
set_target_properties(accepted_kernel PROPERTIES
    UML_ARTIFACT_FAMILY "${FIXTURE_FAMILY}"
    UML_KERNEL_IMAGE "${CMAKE_CURRENT_SOURCE_DIR}/fixture.elf")
set(UML_ACTIVE_KERNEL_ARTIFACT_TARGET accepted_kernel)
set(UML_APPLE_PLATFORM ios-device)
set(UML_BUILD_KERNEL_RUNNER ON)
set(UML_BUILD_GPU ON)
set(UML_BUILD_AUDIO ON)
set(UML_BUILD_NETWORK_PROVIDER ON)
set(CMAKE_OSX_DEPLOYMENT_TARGET 26.0)

# Keep real CMake condition evaluation and target properties, while avoiding
# compilation, Apple linker operations and unrelated artifact verification.
function(add_library name)
    _add_library(${name} INTERFACE)
endfunction()
function(uml_declare_architecture_target)
endfunction()
foreach(command target_sources target_include_directories
        target_compile_definitions target_link_options add_dependencies
        add_custom_command)
    function(${command})
    endfunction()
endforeach()
function(target_link_libraries name)
    set_property(TARGET ${name} APPEND PROPERTY FIXTURE_LINKS ${ARGN})
endfunction()
add_subdirectory(Kernarium/Runtime)
get_target_property(links KernariumRuntime FIXTURE_LINKS)
file(WRITE "${CMAKE_BINARY_DIR}/runtime-links.txt" "${links}")
'''


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cmake", type=Path, required=True)
    parser.add_argument("--make-program", type=Path, required=True)
    options = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="uml-runtime-dependencies-") as scratch:
        checkout = Path(scratch) / "source"
        write(checkout / "CMakeLists.txt", FIXTURE)
        for name in ("CMakeLists.txt", "KernariumRuntime.h", "module.modulemap.in"):
            target = checkout / RUNTIME / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / RUNTIME / name, target)
        write(checkout / "Kernarium/scripts/verify-signed-kernel-carrier.py", "")
        write(checkout / "tools/rootfs/boot-ramdisk/BootBase.cmake", r'''
function(uml_select_boot_base architecture output)
    set(${output} "${CMAKE_BINARY_DIR}/fixture.cpio" PARENT_SCOPE)
endfunction()
''')
        for family in ("mainline-6.18", "android-6.18"):
            for automation in ("OFF", "ON"):
                build = Path(scratch) / f"{family}-{automation}"
                result = subprocess.run(
                    [str(options.cmake), "-G", "Ninja", "-S", str(checkout),
                     "-B", str(build), f"-DFIXTURE_FAMILY={family}",
                     f"-DPython3_EXECUTABLE={Path(sys.executable).as_posix()}",
                     f"-DCMAKE_MAKE_PROGRAM={options.make_program.as_posix()}",
                     f"-DUML_KERNARIUM_AUTOMATION_HARNESS={automation}"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True, timeout=60,
                    check=False,
                )
                if result.returncode:
                    raise AssertionError(f"{family}/{automation}:\n{result.stdout}")
                links = (build / "runtime-links.txt").read_text().split(";")
                android = family == "android-6.18"
                assert ("UML::AndroidBoot" in links) == android, (family, links)
                assert ("UML::CameraSource" in links) == android, (family, links)
                assert "UML::BootInitramfs" in links, (family, links)
    print("runtime dependencies: Linux excludes Android boot; Android retains it (4 configurations)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
