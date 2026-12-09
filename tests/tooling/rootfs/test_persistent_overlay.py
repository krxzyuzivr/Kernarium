#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise per-run init overlay policy with isolated shell command fixtures."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


sys.dont_write_bytecode = True

STUB = """#!/bin/sh
tool=${0##*/}
printf 'EVENT:%s' "$tool"
printf ' <%s>' "$@"
printf '\\n'
case "$tool" in
blkid)
    [ "$TEST_BLKID_STATUS" = 0 ] || exit "$TEST_BLKID_STATUS"
    printf '%s: %sTYPE="%s"\\n' "$1" "$TEST_LABEL" "$TEST_FS_TYPE"
    ;;
e2fsck) exit "$TEST_FSCK_STATUS" ;;
mount)
    case "$*" in
    '-t ext4 -o noatime,nosuid,nodev /dev/ubdb /state')
        exit "$TEST_MOUNT_STATUS" ;;
    esac
    ;;
mkdir)
    parents=0
    for argument do
        [ "$argument" != -p ] || parents=1
    done
    for argument do
        case "$argument" in
        /state/docker|/state/containerd)
            state="$TEST_STATE/${argument##*/}"
            if [ -f "$state" ]; then
                [ "$parents" = 1 ] || exit 1
            else
                printf 'retained\\n' > "$state"
            fi
            ;;
        esac
    done
    ;;
mkfs.ext4) printf 'formatted\\n' > "$TEST_STATE/sentinel" ;;
*) exit 91 ;;
esac
"""

HARNESS = """
PATH="$PWD/stubs:/bin:/usr/bin"
export PATH
TEST_BOOT_ENV="$PWD/boot.env"
TEST_STATE="$PWD/state"
export TEST_STATE
wait_for_device()
{
    printf 'EVENT:wait <%s>\\n' "$1"
}
read_parameters
attempt=0
while [ "$attempt" -lt "$TEST_BOOTS" ]; do
    mount_overlay_root
    attempt=$((attempt + 1))
done
printf 'OVERLAY_READY\\n'
"""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def exercise(
    shell: str, definitions: str, *, mode: str = "persistent-ext4",
    device: str = "/dev/ubdb", filesystem: str = "ext4", fsck: int = 0,
    blkid: int = 0, mount: int = 0, boots: int = 1, label: str = "",
) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
    with tempfile.TemporaryDirectory(prefix="uml-persistent-overlay-") as directory:
        scratch = Path(directory)
        stubs = scratch / "stubs"
        stubs.mkdir()
        for name in ("mkdir", "mount", "blkid", "e2fsck", "mkfs.ext4"):
            executable = stubs / name
            executable.write_text(STUB, encoding="utf-8", newline="\n")
            executable.chmod(0o755)
        state = scratch / "state"
        state.mkdir()
        (state / "sentinel").write_text("retained\n", encoding="utf-8")
        parameters = f"UML_BOOT_UPPER={mode}\n"
        if device:
            parameters += f"UML_BOOT_UPPER_DEVICE={device}\n"
        (scratch / "boot.env").write_text(parameters, encoding="utf-8", newline="\n")
        environment = {
            **os.environ,
            "TEST_FS_TYPE": filesystem,
            "TEST_FSCK_STATUS": str(fsck),
            "TEST_BLKID_STATUS": str(blkid),
            "TEST_MOUNT_STATUS": str(mount),
            "TEST_BOOTS": str(boots),
            "TEST_LABEL": label,
        }
        try:
            result = subprocess.run(
                [shell, "-s"], input=definitions + HARNESS, cwd=scratch,
                env=environment, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, timeout=10, check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise RuntimeError(f"overlay command fixture timed out:\n{error.stdout}") from None
        retained = {
            path.name: path.read_text(encoding="utf-8") for path in state.iterdir()
        }
        return result, retained


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--init", required=True, type=Path)
    parser.add_argument("--shell", default=shutil.which("sh"))
    arguments = parser.parse_args()
    require(arguments.shell is not None, "a POSIX shell is required")
    source = arguments.init.read_text(encoding="utf-8")
    definitions, separator, _entry = source.partition("\nread_parameters\n")
    require(bool(separator), "the per-run init has no entry point")
    # Only redirect the boot parameter file into the fixture. The actual
    # parser and overlay functions execute unchanged, with command stubs.
    definitions = definitions.replace(
        "[ -f /boot.env ]", '[ -f "$TEST_BOOT_ENV" ]'
    ).replace("done < /boot.env", 'done < "$TEST_BOOT_ENV"')
    subprocess.run(
        [arguments.shell, "-n"], input=source, text=True, check=True, timeout=5
    )

    def run(**options: object) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
        return exercise(arguments.shell, definitions, **options)

    for status in (0, 1):
        result, state = run(fsck=status, boots=2)
        require(result.returncode == 0, f"persistent reboot failed:\n{result.stdout}")
        require("OVERLAY_READY" in result.stdout, "persistent overlay did not finish")
        require(state == {name: "retained\n" for name in ("sentinel", "docker", "containerd")},
                "persistent state was replaced")
        require("EVENT:mkfs.ext4" not in result.stdout, "persistent mode formatted the disk")
        require(result.stdout.count("EVENT:e2fsck <-p> </dev/ubdb>") == 2,
                "each boot must check the retained filesystem")
        require(result.stdout.index("EVENT:e2fsck") < result.stdout.index("EVENT:mount <-t> <ext4>"),
                "persistent layer mounted before its filesystem check")
        require("EVENT:mount <-t> <overlay>" in result.stdout, "overlay was not mounted")

    for filesystem in ("", "ext2", "ext3", "vfat", "crypto_LUKS"):
        result, state = run(filesystem=filesystem)
        require(result.returncode != 0 and "not ext4" in result.stdout,
                f"unknown filesystem was accepted:\n{result.stdout}")
        require("EVENT:e2fsck" not in result.stdout and "EVENT:mkfs.ext4" not in result.stdout,
                "unknown filesystem was checked or formatted")
        require("EVENT:mount <-t> <overlay>" not in result.stdout and state == {"sentinel": "retained\n"},
                "unknown filesystem reached an overlay or changed state")

    for status in (2, 3, 4, 8, 16, 32, 128):
        result, state = run(fsck=status)
        require(result.returncode != 0 and f"e2fsck-status={status}" in result.stdout,
                f"failed filesystem check was accepted:\n{result.stdout}")
        require("EVENT:mkfs.ext4" not in result.stdout and "EVENT:mount <-t> <ext4>" not in result.stdout,
                "failed filesystem check was followed by formatting or mounting")
        require(state == {"sentinel": "retained\n"}, "failed check replaced persistent data")

    result, state = run(filesystem="vfat", label='LABEL="contains TYPE="ext4"" ')
    require(result.returncode != 0 and "not ext4" in result.stdout,
            f"an ext4-like label bypassed type verification:\n{result.stdout}")
    require("EVENT:e2fsck" not in result.stdout and state == {"sentinel": "retained\n"},
            "a filesystem label caused an unknown disk to be checked")

    for options, diagnostic in (
        ({"device": ""}, "needs UML_BOOT_UPPER_DEVICE"),
        ({"device": "/tmp/disk"}, "needs UML_BOOT_UPPER_DEVICE"),
        ({"device": "/dev/ubda"}, "is the root device"),
        ({"blkid": 2}, "cannot identify"),
        ({"mount": 1}, "cannot mount /dev/ubdb"),
    ):
        result, state = run(**options)
        require(result.returncode != 0 and diagnostic in result.stdout,
                f"unsafe parameters or device failure was accepted:\n{result.stdout}")
        require("EVENT:mkfs.ext4" not in result.stdout and state == {"sentinel": "retained\n"},
                "a failure reset the persistent filesystem")

    result, state = run(mode="ext4")
    require(result.returncode == 0 and "EVENT:mkfs.ext4" in result.stdout,
            f"ephemeral ext4 no longer formats:\n{result.stdout}")
    require("EVENT:e2fsck" not in result.stdout and state["sentinel"] == "formatted\n",
            "ephemeral ext4 started reusing the existing filesystem")
    result, state = run(mode="tmpfs", device="")
    require(result.returncode == 0 and "EVENT:mkfs.ext4" not in result.stdout,
            f"tmpfs behavior changed:\n{result.stdout}")
    require(state == {"sentinel": "retained\n"}, "tmpfs touched the disk")
    print("persistent and ephemeral overlay command-fixture tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
