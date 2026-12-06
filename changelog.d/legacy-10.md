The desktop tray app is now built and released from CI: the `desktop-release` workflow builds the AppImage and `.deb` on
Linux and a per-user NSIS installer and a portable zip on Windows when a `desktop-v<version>` tag is pushed, checks the tag
against `tauri.conf.json`, and attaches the files with `SHA256SUMS` to the release. Builds are unsigned; a signed update
manifest is optional behind the `DESKTOP_UPDATER` repository variable and a signing key secret. `just desktop-build` builds
locally. See [Desktop tray app](docs/how-to/desktop.md).
