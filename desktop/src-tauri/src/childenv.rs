//! The environment a process the app starts should see. Inside an AppImage the `AppRun` exports
//! the bundle's `PYTHONHOME`, `LD_LIBRARY_PATH`, GTK and GStreamer paths and puts the image first
//! on `PATH`; a host program that inherits them (the system `python3` behind `bricksmith`) loads the
//! bundle's files and dies. The app itself keeps that environment, because its webview needs it;
//! only its children get the cleaned one. Outside an AppImage nothing changes.

use std::collections::BTreeMap;
use std::process::Command;

/// Set by the AppImage runtime: the image file and the directory it is mounted on.
const APPIMAGE: &str = "APPIMAGE";
const APPDIR: &str = "APPDIR";

/// What the `AppRun` and its hooks inject for the bundle alone. Without `APPDIR` to tell the
/// bundle's entries apart, they are dropped whole.
const INJECTED: [&str; 22] = [
    "PYTHONHOME",
    "PYTHONPATH",
    "LD_LIBRARY_PATH",
    "LD_PRELOAD",
    "PERLLIB",
    "GI_TYPELIB_PATH",
    "GIO_MODULE_DIR",
    "GSETTINGS_SCHEMA_DIR",
    "GDK_PIXBUF_MODULE_FILE",
    "GTK_PATH",
    "GTK_EXE_PREFIX",
    "GTK_DATA_PREFIX",
    "GTK_IM_MODULE_FILE",
    "QT_PLUGIN_PATH",
    "GST_PLUGIN_PATH",
    "GST_PLUGIN_PATH_1_0",
    "GST_PLUGIN_SYSTEM_PATH",
    "GST_PLUGIN_SYSTEM_PATH_1_0",
    "GST_PLUGIN_SCANNER",
    "GST_PLUGIN_SCANNER_1_0",
    "GST_REGISTRY",
    "GST_REGISTRY_1_0",
];

/// The session's own lists, which the `AppRun` only prepends to: they lose the bundle's entries
/// and are never dropped whole.
const SHARED: [&str; 3] = ["PATH", "XDG_DATA_DIRS", "XDG_CONFIG_DIRS"];

/// One change to the inherited environment: set the variable, or remove it with `None`.
pub type Change = (String, Option<String>);

/// The value the `AppRun` saved before overwriting `var`, if it saved one. Empty means unset.
fn saved_original(current: &BTreeMap<String, String>, var: &str) -> Option<Option<String>> {
    current
        .get(&format!("APPIMAGE_ORIGINAL_{var}"))
        .or_else(|| current.get(&format!("{var}_ORIG")))
        .map(|saved| (!saved.is_empty()).then(|| saved.clone()))
}

/// `value` without the `:`-separated entries that are `appdir` or lie under it; `None` when
/// nothing is left.
fn strip_appdir(value: &str, appdir: &str) -> Option<String> {
    let inside = |entry: &str| {
        entry == appdir
            || entry
                .strip_prefix(appdir)
                .is_some_and(|rest| rest.starts_with('/'))
    };
    let kept: Vec<&str> = value
        .split(':')
        .filter(|entry| !entry.is_empty() && !inside(entry))
        .collect();
    (!kept.is_empty()).then(|| kept.join(":"))
}

/// The changes that turn `current` into the environment a host program should get, sorted by
/// name. Empty outside an AppImage.
pub fn changes(current: &BTreeMap<String, String>) -> Vec<Change> {
    let appdir = current
        .get(APPDIR)
        .map(|dir| dir.trim_end_matches('/'))
        .filter(|dir| !dir.is_empty());
    if appdir.is_none() && !current.get(APPIMAGE).is_some_and(|v| !v.is_empty()) {
        return Vec::new();
    }
    let mut changes = Vec::new();
    for (var, injected) in INJECTED
        .iter()
        .map(|v| (*v, true))
        .chain(SHARED.iter().map(|v| (*v, false)))
    {
        let now = current.get(var);
        let wanted = match (saved_original(current, var), now, appdir) {
            (Some(saved), _, _) => saved,
            (None, None, _) => continue,
            (None, Some(now), Some(appdir)) => strip_appdir(now, appdir),
            (None, Some(_), None) if injected => None,
            (None, Some(_), None) => continue,
        };
        if wanted.as_ref() != now {
            changes.push((var.to_string(), wanted));
        }
    }
    changes.sort();
    changes
}

/// The process's environment, as far as it is text: a variable that is not UTF-8 is left as is.
fn process_env() -> BTreeMap<String, String> {
    std::env::vars_os()
        .filter_map(|(k, v)| Some((k.into_string().ok()?, v.into_string().ok()?)))
        .collect()
}

/// The change the cleaned environment makes to `name`: `Some(None)` removes it, `None` leaves
/// it as the process has it.
pub fn changed(name: &str) -> Option<Option<String>> {
    changes(&process_env())
        .into_iter()
        .find(|(var, _)| var == name)
        .map(|(_, value)| value)
}

/// Applies the changes `current` calls for to `command`.
fn apply_from<'a>(command: &'a mut Command, current: &BTreeMap<String, String>) -> &'a mut Command {
    for (var, value) in changes(current) {
        match value {
            Some(value) => command.env(var, value),
            None => command.env_remove(var),
        };
    }
    command
}

/// Applies the cleaned environment to a command the app is about to start.
pub fn apply(command: &mut Command) -> &mut Command {
    apply_from(command, &process_env())
}

#[cfg(test)]
mod tests {
    use super::*;

    const DIR: &str = "/tmp/.mount_abc";

    fn env(pairs: &[(&str, &str)]) -> BTreeMap<String, String> {
        pairs
            .iter()
            .map(|(k, v)| (k.to_string(), v.to_string()))
            .collect()
    }

    fn set(var: &str, value: &str) -> Change {
        (var.to_string(), Some(value.to_string()))
    }

    fn unset(var: &str) -> Change {
        (var.to_string(), None)
    }

    #[test]
    fn outside_an_appimage_nothing_changes() {
        let current = env(&[
            ("PATH", "/usr/bin"),
            ("PYTHONHOME", "/opt/py"),
            ("LD_LIBRARY_PATH", "/opt/lib"),
        ]);
        assert_eq!(changes(&current), vec![]);
    }

    #[test]
    fn the_bundles_python_and_libraries_are_removed() {
        let current = env(&[
            ("APPDIR", DIR),
            ("APPIMAGE", "/home/u/bricksmith.AppImage"),
            ("PYTHONHOME", "/tmp/.mount_abc/usr"),
            ("PYTHONPATH", "/tmp/.mount_abc/usr/share/pyshared"),
            (
                "LD_LIBRARY_PATH",
                "/tmp/.mount_abc/usr/lib:/tmp/.mount_abc/usr/lib64",
            ),
            ("GTK_PATH", "/tmp/.mount_abc/usr/lib/gtk-3.0"),
        ]);
        assert_eq!(
            changes(&current),
            vec![
                unset("GTK_PATH"),
                unset("LD_LIBRARY_PATH"),
                unset("PYTHONHOME"),
                unset("PYTHONPATH"),
            ]
        );
    }

    #[test]
    fn path_loses_only_the_images_entries_in_order() {
        let current = env(&[
            ("APPDIR", "/tmp/.mount_abc/"),
            (
                "PATH",
                "/tmp/.mount_abc/usr/bin:/tmp/.mount_abc:/home/u/.local/bin:/usr/bin",
            ),
            ("XDG_DATA_DIRS", "/tmp/.mount_abc/usr/share:/usr/share"),
        ]);
        assert_eq!(
            changes(&current),
            vec![
                set("PATH", "/home/u/.local/bin:/usr/bin"),
                set("XDG_DATA_DIRS", "/usr/share"),
            ]
        );
    }

    #[test]
    fn the_users_own_entries_survive() {
        let current = env(&[
            ("APPDIR", DIR),
            ("LD_LIBRARY_PATH", "/tmp/.mount_abc/usr/lib:/home/u/lib"),
            ("PYTHONPATH", "/home/u/py"),
        ]);
        assert_eq!(
            changes(&current),
            vec![set("LD_LIBRARY_PATH", "/home/u/lib")]
        );
    }

    #[test]
    fn a_saved_original_is_restored() {
        for saved_as in ["APPIMAGE_ORIGINAL_LD_LIBRARY_PATH", "LD_LIBRARY_PATH_ORIG"] {
            let current = env(&[
                ("APPDIR", DIR),
                ("LD_LIBRARY_PATH", "/tmp/.mount_abc/usr/lib"),
                (saved_as, "/home/u/lib"),
            ]);
            assert_eq!(
                changes(&current),
                vec![set("LD_LIBRARY_PATH", "/home/u/lib")],
                "{saved_as}"
            );
        }
    }

    #[test]
    fn an_empty_saved_original_means_it_was_unset() {
        let current = env(&[
            ("APPDIR", DIR),
            ("PYTHONHOME", "/opt/somewhere"),
            ("APPIMAGE_ORIGINAL_PYTHONHOME", ""),
        ]);
        assert_eq!(changes(&current), vec![unset("PYTHONHOME")]);
    }

    #[test]
    fn appimage_without_appdir_drops_the_injected_and_keeps_path() {
        let current = env(&[
            ("APPIMAGE", "/home/u/bricksmith.AppImage"),
            ("PYTHONHOME", "/somewhere"),
            ("PATH", "/somewhere/bin:/usr/bin"),
        ]);
        assert_eq!(changes(&current), vec![unset("PYTHONHOME")]);
    }

    #[test]
    fn a_lookalike_prefix_is_not_inside_appdir() {
        let current = env(&[("APPDIR", DIR), ("PATH", "/tmp/.mount_abcX/bin:/usr/bin")]);
        assert_eq!(changes(&current), vec![]);
    }

    #[cfg(unix)]
    #[test]
    fn a_child_gets_the_cleaned_environment() {
        let current = env(&[
            ("APPDIR", DIR),
            ("PYTHONHOME", "/tmp/.mount_abc/usr"),
            ("PATH", "/tmp/.mount_abc/usr/bin:/usr/bin:/bin"),
        ]);
        let mut command = Command::new("/bin/sh");
        command
            .args(["-c", "echo \"${PYTHONHOME-unset}|$PATH|$PROBE\""])
            .env("PYTHONHOME", "/tmp/.mount_abc/usr")
            .env("PATH", "/tmp/.mount_abc/usr/bin:/usr/bin:/bin")
            .env("PROBE", "kept");
        let out = apply_from(&mut command, &current).output().unwrap();
        assert_eq!(
            String::from_utf8_lossy(&out.stdout).trim(),
            "unset|/usr/bin:/bin|kept"
        );
    }
}
