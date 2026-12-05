//! What the desktop offers: whether a tray can show at all, and how the app was launched.

use std::ffi::OsStr;

/// The argument the login entry passes, so a login start keeps the window hidden.
pub const AUTOSTART_ARG: &str = "--autostart";

/// The bus name a StatusNotifier tray host owns (KDE, GNOME with the AppIndicator extension).
const WATCHER: &str = "org.kde.StatusNotifierWatcher";

/// Reads `gdbus call … NameHasOwner` output: `(true,)` means a tray host is listening.
pub fn watcher_reply_has_owner(stdout: &str) -> bool {
    stdout.trim() == "(true,)"
}

/// True when a tray icon would be visible. Outside Linux the system tray always exists; on Linux
/// only a StatusNotifierWatcher on the session bus shows one, and any failure to ask counts as
/// no tray — the worst case is an extra window, never an invisible app.
pub fn tray_available() -> bool {
    if !cfg!(target_os = "linux") {
        return true;
    }
    let mut gdbus = std::process::Command::new("gdbus");
    crate::childenv::apply(&mut gdbus)
        .args([
            "call",
            "--session",
            "--dest",
            "org.freedesktop.DBus",
            "--object-path",
            "/org/freedesktop/DBus",
            "--method",
            "org.freedesktop.DBus.NameHasOwner",
            WATCHER,
        ])
        .output()
        .is_ok_and(|out| {
            out.status.success() && watcher_reply_has_owner(&String::from_utf8_lossy(&out.stdout))
        })
}

/// True when the login entry started this process.
pub fn launched_at_login<I, S>(args: I) -> bool
where
    I: IntoIterator<Item = S>,
    S: AsRef<OsStr>,
{
    args.into_iter().any(|arg| arg.as_ref() == AUTOSTART_ARG)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_the_watcher_reply() {
        assert!(watcher_reply_has_owner("(true,)\n"));
        assert!(!watcher_reply_has_owner("(false,)\n"));
        assert!(!watcher_reply_has_owner(""));
    }

    #[test]
    fn login_start_is_recognised() {
        assert!(launched_at_login(["bricksmith-desktop", "--autostart"]));
        assert!(!launched_at_login(["bricksmith-desktop"]));
    }
}
