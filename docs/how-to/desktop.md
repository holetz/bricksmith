---
type: how-to
title: "Desktop tray app"
description: "How to install the bricksmith desktop tray app for Linux and Windows without administrator rights, verify the download, build it locally and cut a release from CI."
resource: "desktop/**"
timestamp: "2026-12-05T18:00:00-03:00"
audience: both
authority: current
---

# Desktop tray app

The desktop app runs one project's [portal](portal.md) from the system tray. Releases are built by the
`desktop-release` GitHub Actions workflow and attached to a GitHub release named `desktop-v<version>`. Every
install below works for one user and needs no administrator rights.

The app starts `bricksmith portal serve`, so `bricksmith[portal]` must be installed for the same user and found on
`PATH`, or named in `BRICKSMITH_CLI`.

## Install without administrator rights

| Platform | File | How |
| --- | --- | --- |
| Windows | `bricksmith_<version>_x64-setup.exe` | Run it. The installer is per-user (`currentUser`) and installs under your profile. |
| Windows | `bricksmith_<version>_x64-portable.zip` | Unzip anywhere you can write and run `bricksmith-desktop.exe`. Nothing is installed. |
| Linux | `bricksmith_<version>_amd64.AppImage` | `chmod +x` the file and run it. Nothing is installed. |
| Linux | `bricksmith_<version>_amd64.deb` | Needs `dpkg`, which usually means administrator rights. Without them, use the AppImage. |

Builds are unsigned unless the release says otherwise. Windows SmartScreen may warn on the first run of an unsigned
installer or executable: choose **More info**, then **Run anyway**, after you check the file as shown next.

## Verify a download

Every release carries `SHA256SUMS`. Download it beside the files and check them.

```bash
sha256sum --check --ignore-missing SHA256SUMS
```

On Windows PowerShell, compare `(Get-FileHash <file> -Algorithm SHA256).Hash` with the line for that file.

## Build it yourself

You need Rust 1.88 or newer and the Tauri CLI (`cargo install tauri-cli --locked`); on Linux also the WebKitGTK 4.1,
GTK 3 and AppIndicator development packages listed in [`desktop/README.md`](../../desktop/README.md).

```bash
just desktop-build            # bundles for this operating system
just desktop-build --bundles appimage
```

The bundles land in `desktop/src-tauri/target/release/bundle/`.

## Cut a release

Push a tag `desktop-v<version>` whose version equals `version` in `desktop/src-tauri/tauri.conf.json`; the workflow
refuses a mismatch. It builds the AppImage and `.deb` on Linux and the NSIS installer and the portable zip on Windows,
writes `SHA256SUMS` and creates the release. A manual run of the workflow (**Run workflow**) builds only and keeps the
files as workflow artifacts.

An update manifest (`latest.json`) is optional. It is written only when the repository variable `DESKTOP_UPDATER` is
`true` and the secret `TAURI_SIGNING_PRIVATE_KEY` holds a Tauri signing key; the bundles are then signed too. Without
them the release is unsigned and has no manifest. The app does not check for updates yet, so the manifest is for the
release that adds that.
