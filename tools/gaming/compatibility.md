# iPad Linux gaming boundary

The target is an iPad Air (5th generation), M1, 8 GB RAM and 64 GB storage,
with iPadOS 27.0.1 reported by its owner. Linux must run as an application-hosted
guest. [Apple's specifications](https://support.apple.com/en-us/111887) confirm
the model's eight CPU cores, eight GPU cores, memory and storage options, and
USB-C interface. No connected-device observation attests the installed OS,
free storage, available application memory, kernel, or Metal capabilities.

## Execution and reuse

The applicable boot path is Kernarium's Darwin UML port: native arm64 kernel
code inside the Apple application, guest userspace under its software MMU and
CPU engines, and a Linux image booted through an initramfs. Its
[kernel contract](../../kernel/common/README.md#series-model) requires Darwin;
it is not a firmware bootloader or a KVM/EL2 guest. The application's boot,
Virtio input and sound, file-backed storage and SLiRP networking are reusable.
An x86 Windows game would add CPU translation and Wine to that environment.

Hardware rendering would follow guest Venus, Virtio-GPU/vhost-user,
virglrenderer, KosmicKrisp and Metal on the physical M1 GPU. This is an API
translation route, not GPU passthrough. The owning
[graphics contract](../../docs/graphics.md) records its limitations and
receipt-bound validation. Neither a Simulator run nor a Vulkan version string
establishes hardware game rendering on this iPad.

Linux and Android have separate kernel products and boot paths. Kernarium's
app project embeds only the Linux runtime and its image selector rejects
Android bundles. The framework packager's `--runtimes linux` selection needs
no Android build tree or AOT; the Linux runtime does not link Android boot
support. Andarium and its notices remain upstream compatibility tooling in
this source tree. These changes require an Apple build before a finished
Linux-only app inventory can be verified.

## Feasibility gate

| Capability | Evidence and present boundary | Next required proof |
| --- | --- | --- |
| Maintained ARM64 Linux boot | Existing iOS Linux runtime and rootfs producers; no boot on this target observed | Build Linux-only app, install legitimately and boot its accepted arm64 kernel/image |
| FEX and x86 userspace | Upstream supports ARM64 Linux with an x86 rootfs; ordinary FEX inside UML is untested. The embedded FEXCore engine is macOS-only | Check guest CPU features, mappings, signals and kernel facilities; run FEX with a verified x86 rootfs |
| Heroic | Official Linux ARM64 release assets exist | Install a pinned package into persistent guest state and launch it |
| Hardware Vulkan | Apple hardware backend exists in source; this M1 iPad is untested | Match guest/provider receipts, enumerate the driver and render a test through it with hardware-use evidence |
| Rocket League installation | No current game distribution installed or located | User authenticates in the supported launcher and installs the legitimate current build |
| Rocket League process launch | Untested | Validate a compatible Wine/Proton and CPU translation combination against that build |
| Rocket League rendering | Untested | Attribute the game's rendering to the hardware graphics route, rejecting software rendering |
| Menus, training/offline play | Untested | Exercise the current build on the iPad |
| Controller, audio and display | Untested; Android gamepad relay is not a Linux component | Implement Linux controller delivery and exercise controls, audio and display |
| Online play | Untested; current PC game requires EAC | Successful legitimate authenticated online session; no anti-cheat bypass |
| Persistent internal/USB game storage | Boot init can reuse a prepared ext4 overlay without formatting; app still uses a temporary overlay and has no external-image picker | Wire persistent volume selection into the app, hold user-authorized access through the run, and test reboot/disconnection |

The physical device's 8 GB is not the guest's available RAM: iOS application
limits, the runtime and graphics share that budget. Storage must be chosen by
the user; a USB-backed game image would not change CPU, memory or GPU
compatibility. No device performance or FPS is established.

## Distribution and runtime sources

Primary upstream pages below were checked on **2026-12-06**. These are package
and architecture findings; they do not certify this guest.

- [Arch Linux ARM](https://archlinuxarm.org/) publishes AArch64 packages. Its
  [platform matrix](https://archlinuxarm.org/platforms/armv8) does not establish
  a Kernarium guest image. It remains the preferred distro candidate pending
  a guest integration test. [CachyOS](https://cachyos.org/) and its
  [downloads](https://cachyos.org/download/) did not establish a suitable ARM64
  distribution path. Existing [Debian image producers](../rootfs/starter/README.md)
  are the closest source-integrated fallback; current upstream maintenance and
  runtime package suitability must be verified before selecting a shipped base.
- [FEX prerequisites](https://github.com/FEX-Emu/FEX#prerequisites) include
  ARMv8.0-a, floating point and CRC32. The
  [setup guide](https://wiki.fex-emu.com/index.php/Development:Setting_up_FEX)
  and [rootfs guide](https://wiki.fex-emu.com/index.php/Development:Setting_up_RootFS)
  require an x86 rootfs on ARM64; automatic execution uses binfmt_misc.
  The repository requests `CONFIG_BINFMT_MISC=y`, SquashFS and FUSE in its
  shared kernel fragment, but source configuration is not a running-kernel test.
  [Graphics forwarding](https://wiki.fex-emu.com/index.php/Development:Setting_up_Library_Forwarding)
  targets native guest libraries and cannot create host GPU support.
- [Heroic v2.22.4](https://github.com/Heroic-Games-Launcher/HeroicGamesLauncher/releases/tag/v2.22.4)
  provides Linux ARM64 packages. Heroic supplies launcher functions; CPU
  translation, Windows runtime, drivers and anti-cheat compatibility require
  separate validation.
- [Proton's ARM64 build path](https://github.com/ValveSoftware/Proton#arm64-builds)
  explicitly cannot be used with x86 Steam running through FEX. It is not
  evidence that any arbitrary Proton build works in Heroic or this UML guest.
  [DXVK's driver requirements](https://github.com/doitsujin/dxvk/wiki/Driver-support)
  require specific Vulkan features, not just an advertised API version.
  WineHQ ARM64 and VKD3D-Proton requirements remain unverified; no runtime
  package set or Direct3D 12 capability is selected.
- [Rocket League's EAC announcement](https://www.rocketleague.com/news/easy-anti-cheat-comes-to-rocket-league-on-pc-today?lang=en)
  requires EAC for PC online play and states Linux/Steam Deck support.
  [Epic's support page](https://www.epicgames.com/help/c-37599050/c-42869540/can-i-play-rocket-league-on-my-steam-deck-linux-or-macos-a13980741)
  describes the Steam-owned game's SteamOS path. Neither validates ARM64,
  nested FEX/UML, Heroic or this iPad. The discontinued native Linux client is
  not the current Windows build's compatibility evidence.

## Building without a local Mac

[GitHub's runner inventory](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)
and [Xcode 27 image](https://github.com/actions/runner-images/blob/main/images/macos/xcode-27-arm64-Readme.md)
provide a plausible Apple ARM64 cloud builder. The manual
[preflight](../../.github/workflows/linux-gaming-preflight.yml) checks its tools;
it is not an app build. The full build additionally requires verified private
dependency prefixes, accepted Linux kernel and boot artifacts, the patched
guest graphics runtime, an Apple build of the Linux-only package and app
persistent-storage integration. The
runner's disk and memory budget must be measured against those builds.

The [unsigned iOS build consumer](build_ios.py) runs the accepted-input checks,
runtime build, Linux-only packaging, Xcode build and bundle audits. It requires
a clean committed source tree and a prepared pinned Swift package cache. Its
[cloud workflow](../../.github/workflows/linux-ios-build.yml) fails when a
hosted runner lacks those accepted inputs; no app build has passed. The app
remains a disposable Linux test environment until persistent storage is
integrated and verified across restarts.

[GitHub's signing guide](https://docs.github.com/en/actions/how-tos/deploy/deploy-to-third-party-platforms/sign-xcode-applications)
supports certificates and provisioning profiles stored as secrets. An unsigned
artifact requires a legitimate installation/signing step; cloud compilation
does not grant entitlements or enable JIT on the device. No signing material
belongs in the source tree. The physical iPad is still required for boot,
graphics and game tests. A Hackintosh is unnecessary for this build route.

For playing before local compatibility is proven,
[Moonlight's iPad client](https://moonlight-stream.org/) with a separate
Sunshine gaming host is a practical option. It streams a game running on that
other machine and does not satisfy local ARM64 Linux execution.
