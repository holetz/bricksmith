//! bricksmith desktop shell: one project's `bricksmith portal serve` runs as a child process and
//! fills the app's window. `ui/index.html` is only the page shown while the portal starts, when it
//! fails, and when there is no tray.

mod alerts;
mod childenv;
mod client;
mod orphan;
mod platform;
mod service;
mod settings;
mod state;
mod supervise;

use std::path::PathBuf;
use std::sync::{Arc, Mutex};

use serde::Serialize;
use tauri::{AppHandle, Manager, RunEvent, WindowEvent};
use tauri_plugin_autostart::ManagerExt as _;

use crate::service::{Service, Status};
use crate::settings::Settings;

/// Name shown in the window and the tray.
pub const APP_NAME: &str = "bricksmith";

/// How this run of the app presents itself, for the local page.
#[derive(Clone, Debug, Serialize)]
struct Mode {
    /// No tray host on the session (GNOME without AppIndicator): the window is the app.
    trayless: bool,
    project: String,
}

/// The saved settings and where they live.
struct Prefs {
    dir: PathBuf,
    current: Mutex<Settings>,
}

/// The service's state, for the local page.
#[tauri::command]
fn service_status(service: tauri::State<'_, Arc<Service>>) -> Status {
    service.status()
}

/// Whether the app runs without a tray, and on which project, for the local page.
#[tauri::command]
fn shell_mode(mode: tauri::State<'_, Mode>) -> Mode {
    mode.inner().clone()
}

/// Shows and focuses the main window, which exists from the start, hidden.
pub(crate) fn show_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

/// The user's start-at-login choice.
pub(crate) fn autostart_wanted(app: &AppHandle) -> bool {
    app.state::<Prefs>()
        .current
        .lock()
        .map(|s| s.autostart)
        .unwrap_or(true)
}

/// Registers or removes the per-user login entry to match the choice. A development build
/// registers nothing: it would put the `target/` binary in the session's start.
fn reconcile_autostart(app: &AppHandle) {
    if cfg!(debug_assertions) {
        return;
    }
    let launcher = app.autolaunch();
    let result = match autostart_action(autostart_wanted(app), launcher.is_enabled().ok()) {
        Some(AutostartAction::Enable) => launcher.enable(),
        Some(AutostartAction::Disable) => launcher.disable(),
        None => Ok(()),
    };
    if let Err(err) = result {
        eprintln!("failed to reconcile the login entry: {err}");
    }
}

/// What to do with the login entry.
#[derive(Debug, PartialEq, Eq)]
enum AutostartAction {
    Enable,
    Disable,
}

/// Decides the login entry's fate. When wanted it is always rewritten, even if already enabled:
/// the plugin cannot read back the registered executable, and the entry would otherwise keep
/// pointing at a replaced AppImage. `enabled` is `None` when the state could not be read.
fn autostart_action(wanted: bool, enabled: Option<bool>) -> Option<AutostartAction> {
    match (wanted, enabled) {
        (true, _) => Some(AutostartAction::Enable),
        (false, Some(true)) => Some(AutostartAction::Disable),
        (false, _) => None,
    }
}

/// Points the main window at the portal once the service is bound.
fn on_service_change(app: &AppHandle, status: &Status) {
    let Status::Ready { url, .. } = status else {
        return;
    };
    let Some(window) = app.get_webview_window("main") else {
        return;
    };
    match url.parse() {
        Ok(url) => {
            if let Err(err) = window.navigate(url) {
                eprintln!("failed to open the portal in the window: {err}");
            }
        }
        Err(err) => eprintln!("bricksmith printed an invalid URL {url}: {err}"),
    }
}

/// The project this run serves, saving a named one so a login start serves it again.
fn resolve_project(dir: &std::path::Path, current: &mut Settings) -> PathBuf {
    let named =
        service::project_arg(std::env::args_os()).map(|p| std::fs::canonicalize(&p).unwrap_or(p));
    if named.is_some() && named != current.project {
        current.project.clone_from(&named);
        if let Err(err) = current.save(dir) {
            eprintln!("failed to save {}: {err}", settings::FILE);
        }
    }
    service::choose_project(named, current.project.clone(), std::env::current_dir().ok())
}

/// Runs the app and returns the process exit code.
pub fn run() -> i32 {
    if service::has_flag(std::env::args_os(), "--check-service") {
        let project = service::choose_project(
            service::project_arg(std::env::args_os()),
            None,
            std::env::current_dir().ok(),
        );
        return service::check(service::current_launcher(), &project);
    }
    let trayless = !platform::tray_available();
    let context = tauri::generate_context!();
    let app = tauri::Builder::default()
        // First plugin: a second launch shows this instance's window and exits.
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            show_window(app);
        }))
        .plugin(tauri_plugin_autostart::init(
            tauri_plugin_autostart::MacosLauncher::LaunchAgent,
            Some(vec![platform::AUTOSTART_ARG]),
        ))
        .setup(move |app| {
            let dir = app.path().app_config_dir()?;
            let mut current = Settings::load(&dir).unwrap_or_else(|| {
                let first = Settings::default();
                if let Err(err) = first.save(&dir) {
                    eprintln!("failed to save {}: {err}", settings::FILE);
                }
                first
            });
            let project = resolve_project(&dir, &mut current);
            app.manage(Prefs {
                dir,
                current: Mutex::new(current),
            });
            app.manage(Mode {
                trayless,
                project: project.display().to_string(),
            });
            let service = Arc::new(Service::new(project));
            app.manage(service.clone());
            reconcile_autostart(app.handle());
            if trayless || !platform::launched_at_login(std::env::args_os()) {
                show_window(app.handle());
            }
            let handle = app.handle().clone();
            std::thread::spawn(move || {
                service.supervise(|status| on_service_change(&handle, status));
            });
            Ok(())
        })
        .on_window_event(move |window, event| {
            // With a tray, closing only hides the window; without one, it ends the app.
            if let WindowEvent::CloseRequested { api, .. } = event {
                if !trayless && window.label() == "main" {
                    api.prevent_close();
                    let _ = window.hide();
                }
            }
        })
        .invoke_handler(tauri::generate_handler![service_status, shell_mode])
        .build(context)
        .expect("failed to start the bricksmith desktop app");
    orphan::exit_on_signal(app.handle().clone());
    app.run(|app, event| {
        if let RunEvent::Exit = event {
            if let Some(service) = app.try_state::<Arc<Service>>() {
                service.stop();
            }
        }
    });
    0
}

#[cfg(test)]
mod autostart_tests {
    use super::*;

    #[test]
    fn autostart_rewrites_an_enabled_entry_when_wanted() {
        assert_eq!(
            autostart_action(true, Some(true)),
            Some(AutostartAction::Enable)
        );
        assert_eq!(autostart_action(true, None), Some(AutostartAction::Enable));
    }

    #[test]
    fn autostart_removes_only_an_existing_entry_when_unwanted() {
        assert_eq!(
            autostart_action(false, Some(true)),
            Some(AutostartAction::Disable)
        );
        assert_eq!(autostart_action(false, Some(false)), None);
        assert_eq!(autostart_action(false, None), None);
    }
}
