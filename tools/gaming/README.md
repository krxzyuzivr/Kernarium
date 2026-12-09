# Linux gaming diagnostics

This directory owns reconnaissance and the unsigned Linux-only iOS app build
consumer. It does not produce a Linux image or certify game compatibility.
Scripts follow the repository's
GPL-2.0-or-later licence; the original runtime and third-party notices remain
with their owners in [LICENSES](../../LICENSES/README.md).

The target, execution model, compatibility gates and dated upstream support
findings live in [the iPad gaming boundary](compatibility.md).

Run the guest probe inside the Linux environment being evaluated:

```sh
python3 tools/gaming/probe.py --vulkan
```

It reports the guest's CPU, kernel, distribution, memory, available commands,
and optional Vulkan device enumeration. Missing data remains unknown. A
virtual GPU may use physical hardware through a renderer, but enumeration
alone does not establish that route or show that a game uses it. Software
renderers do not satisfy the hardware acceleration requirement. Keep generated
reports outside tracked source.

The physical Apple host and the Linux guest are separate systems. The guest
does not reveal the iPad's available application memory, iOS entitlements,
Metal capabilities or external-storage authorization. The Apple path is owned
by [Kernarium](../../Kernarium/README.md), the
[Darwin runtime](../../darwin/README.md), and the
[graphics contract](../../docs/graphics.md). The existing FEXCore engine is a
[macOS-only x86 guest product](../../darwin/cpu/x86_64/jit/README.md);
installing ordinary Linux FEX inside an arm64 UML guest is a separate,
unvalidated execution path.

The iOS application embeds the Linux runtime and selects Linux images from
Documents. `Kernarium/scripts/package-ios-frameworks.sh --runtimes linux`
packages its frameworks without Android runtime or AOT inputs. Verify the
finished app with `python3 tools/gaming/verify_linux_app.py PATH.app`; the
gate rejects embedded Android runtimes, AOT and application payloads, validates
arm64 iOS Mach-O images and checks packaged dependency paths. Signing, symbol
binding, system-library availability, guest image contents and behavior remain
unverified.

The app still recreates its Linux writable overlay at each launch. The
[boot init](../rootfs/boot-ramdisk/README.md) supports a separate persistent
mode for an already prepared ext4 volume, but app integration and
user-authorized external-image attachment remain required before installed
games can persist on internal storage or a USB drive. External storage would be
file-backed guest storage, with access held for the entire run; it is not USB
device passthrough. Retaining the temporary overlay file alone cannot preserve
state because the [boot init](../rootfs/boot-ramdisk/init) formats it at boot.

Existing Linux image producers and their boot contracts belong to
[starter](../rootfs/starter/README.md),
[desktop](../rootfs/desktop/README.md), and
[Vulkan](../rootfs/vulkan/README.md). An image with the distribution's default
Mesa packages does not establish compatibility with the project's patched
Venus transport. No new distribution, FEX rootfs, Wine runtime, Heroic package,
game payload or Android payload is installed by these diagnostics.

The canonical test workflow is `cmake --workflow --preset check-tooling` on
the supported Apple build host. Test names and prerequisites are owned by
[testing](../../docs/testing.md) and the tooling registration beside the tests.

For a cloud builder, the manual
[GitHub Actions preflight](../../.github/workflows/linux-gaming-preflight.yml)
runs the diagnostic tests and `python3 tools/gaming/check_apple_builder.py`
on the `xcode-27` Apple ARM64 runner. The runner label and checkout revision
come from [GitHub's runner inventory](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)
and the [checkout release](https://github.com/actions/checkout/releases/tag/v7.0.1).
This job installs nothing, requests no signing credentials, and produces no IPA.
It also exercises packaging, runtime dependency and persistent-overlay
contracts with fixtures. It checks a subset of the
[build prerequisites](../../dependencies/README.md#host-prerequisites);
verified dependency prefixes and accepted kernel and boot artifacts remain
required. The job cannot substitute for physical iPad graphics and game tests.

The unsigned app consumer is `python3 tools/gaming/build_ios.py --help`.
It requires a clean committed tree, an ARM64 Apple toolchain, the accepted
Linux kernel and boot base, the canonical verified prefixes and a prepared
pinned Swift package cache. It performs no source preparation, acceptance,
package resolution, or signing. Its CMake, framework packaging and Xcode
builds fail on the first unsuccessful check; only a verified output is zipped.
The app's Linux root image is provisioned separately through the owning image
producer. An unsigned app still requires a legitimate installation/signing path.

The manual [iOS build workflow](../../.github/workflows/linux-ios-build.yml)
calls that consumer on an Apple runner. A fresh hosted runner lacks the
accepted inputs and reports a build failure until they are supplied; this
workflow does not manufacture or accept replacements. Successful builds upload
the unsigned app, without declaring production readiness or device compatibility.

The [boot-base candidate workflow](../../.github/workflows/linux-boot-base.yml)
runs the existing starter producer on native ARM64 Linux and saves its archive
and manifest. It compares the result with the accepted descriptor without
changing it. A candidate that differs still requires boot validation and separate
acceptance before the app consumer can use it.

The [iOS prefix workflow](../../.github/workflows/linux-ios-prefixes.yml)
prepares the pinned dependency sources and builds the verified device network
and hardware graphics prefixes. Its Python build tools are checksum-pinned in
`dependencies/apple-build-tools/archives.tsv` and fetched only by the dependency
preparer. The hosted image and Homebrew provide build executables; production
libraries still come only from the verified private prefixes. The archive
preserves framework symlinks and file modes. It supplies build inputs without
certifying rendering on the physical iPad.

The [kernel candidate workflow](../../.github/workflows/linux-kernel-candidate.yml)
is a standalone producer on Apple ARM64. It builds the verified BTF tools,
materializes the pinned Linux replay on a temporary case-sensitive volume and
builds, publishes and verifies a Linux ARM64 kernel candidate. The application
consumer remains separate and continues to require accepted artifacts.

The source producers use the build operator's configured Git identity from
repository Actions variables for patch replay. They fail when it is absent.
