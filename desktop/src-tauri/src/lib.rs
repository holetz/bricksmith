//! bricksmith desktop shell: one project's `bricksmith portal serve` runs as a child process and
//! fills the app's window, while the tray icon warns from the portal's summary. `ui/index.html` is
//! only the page shown while the portal starts, when it fails, and when there is no tray;
//! `ui/summary.html` is the compact summary and about window.

mod alerts;
mod childenv;
mod client;
mod orphan;
mod platform;
mod service;
mod settings;
mod state;
mod supervise;
mod tray;

use std::path::PathBuf;
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use serde::Serialize;
use tauri::{AppHandle, Manager, RunEvent, WindowEvent};
use tauri_plugin_autostart::ManagerExt as _;

use crate::alerts::{Alert, Alerts, Inbox};
use crate::service::{Service, Status};
use crate::settings::Settings;
use crate::state::{Summary, TrayState};

/// Name shown in the window and the tray.
pub const APP_NAME: &str = "bricksmith";

/// How this run of the app presents itself, for the local pages.
#[derive(Clone, Debug, Serialize)]
struct Mode {
    /// No tray host on the session (GNOME without AppIndicator): the window is the app.
    trayless: bool,
    project: String,
    version: String,
}

/// The saved settings and where they live.
struct Prefs {
    dir: PathBuf,
    current: Mutex<Settings>,
}

/// What the tray last read, the alerts already raised and the refresh trigger.
#[derive(Default)]
struct Monitor {
    last: Mutex<Reading>,
    alerts: Mutex<Alerts>,
    wake: Mutex<bool>,
    signal: Condvar,
}

/// The last read of the portal.
#[derive(Clone, Debug, Default, Serialize)]
struct Reading {
    summary: Option<Summary>,
    error: Option<String>,
    /// Seconds since the epoch of the read.
    at: Option<u64>,
}

/// What the summary window shows.
#[derive(Debug, Serialize)]
struct Snapshot {
    state: TrayState,
    label: String,
    /// The count when critical, `3+` when a panel is missing.
    title: Option<String>,
    summary: Option<Summary>,
    error: Option<String>,
    at: Option<u64>,
    muted: bool,
    project: String,
    version: String,
}

/// The service's state, for the local page.
#[tauri::command]
fn service_status(service: tauri::State<'_, Arc<Service>>) -> Status {
    service.status()
}

/// Whether the app runs without a tray, on which project and at which version, for the local pages.
#[tauri::command]
fn shell_mode(mode: tauri::State<'_, Mode>) -> Mode {
    mode.inner().clone()
}

/// The tray's last reading, for the summary window.
#[tauri::command]
fn tray_snapshot(app: AppHandle) -> Snapshot {
    let monitor = app.state::<Arc<Monitor>>();
    let reading = monitor.last.lock().map(|r| r.clone()).unwrap_or_default();
    let summary = reading.summary.as_ref();
    let mode = app.state::<Mode>();
    Snapshot {
        state: state::tray_state(summary),
        label: state::label(summary),
        title: state::title(summary),
        summary: reading.summary,
        error: reading.error,
        at: reading.at,
        muted: is_muted(&app),
        project: mode.project.clone(),
        version: mode.version.clone(),
    }
}

/// Opens one screen of the portal in the main window, from the summary window.
#[tauri::command]
fn open_screen_command(app: AppHandle, panel: String) {
    open_screen(&app, &panel, "");
}

/// Opens the portal's main window, from the summary window.
#[tauri::command]
fn open_portal(app: AppHandle) {
    show_window(&app);
}

/// Reads the portal again now, from the summary window.
#[tauri::command]
fn refresh(app: AppHandle) {
    refresh_now(&app);
}

/// Shows and focuses the main window, which exists from the start, hidden.
pub(crate) fn show_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

/// Shows the compact summary window, on its about view when `about`.
pub(crate) fn show_summary(app: &AppHandle, about: bool) {
    if let Some(window) = app.get_webview_window("summary") {
        let view = if about { "about" } else { "summary" };
        let _ = window.eval(format!("window.showView && window.showView('{view}')"));
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

/// Points the main window at one screen (`href` when the item names its own route) and shows it.
pub(crate) fn open_screen(app: &AppHandle, panel: &str, href: &str) {
    let Status::Ready { port, .. } = app.state::<Arc<Service>>().status() else {
        show_window(app);
        return;
    };
    let address = state::item_url(port, panel, href);
    if let (Some(window), Ok(url)) = (app.get_webview_window("main"), address.parse()) {
        if let Err(err) = window.navigate(url) {
            eprintln!("failed to open {address}: {err}");
        }
    }
    show_window(app);
}

/// Wakes the poller for an immediate read.
pub(crate) fn refresh_now(app: &AppHandle) {
    let monitor = app.state::<Arc<Monitor>>();
    if let Ok(mut wake) = monitor.wake.lock() {
        *wake = true;
        monitor.signal.notify_all();
    };
}

/// Silences notifications for an hour.
pub(crate) fn mute(app: &AppHandle) {
    if let Ok(mut alerts) = app.state::<Arc<Monitor>>().alerts.lock() {
        alerts.mute(Instant::now());
    };
    redraw(app);
}

fn is_muted(app: &AppHandle) -> bool {
    let monitor = app.state::<Arc<Monitor>>();
    let muted = monitor
        .alerts
        .lock()
        .is_ok_and(|a| a.is_muted(Instant::now()));
    muted
}

/// Shows the last reading on the tray. Any thread.
fn redraw(app: &AppHandle) {
    let reading = app
        .state::<Arc<Monitor>>()
        .last
        .lock()
        .map(|r| r.clone())
        .unwrap_or_default();
    let summary = reading.summary;
    let panels = summary
        .as_ref()
        .map(|s| s.panels.clone())
        .unwrap_or_default();
    let project = app.state::<Mode>().project.clone();
    let muted = is_muted(app);
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        tray::show_state(&handle, summary.as_ref(), &project, muted);
        tray::set_screens(&handle, &panels);
    });
}

/// One read of the summary and the inbox; `None` summary when the portal is not ready or failed.
fn read_portal(service: &Service) -> (Option<Summary>, Option<Inbox>, Option<String>) {
    let Status::Ready { port, .. } = service.status() else {
        return (None, None, Some("the portal is not running".into()));
    };
    let contract = service::contract();
    let summary = client::get(
        port,
        &contract.summary_path,
        service.token(),
        client::TIMEOUT,
    )
    .and_then(|body| state::parse_summary(&body));
    match summary {
        Ok(summary) => {
            let inbox = client::get(port, &contract.inbox_path, service.token(), client::TIMEOUT)
                .and_then(|body| alerts::parse_inbox(&body))
                .ok();
            (Some(summary), inbox, None)
        }
        Err(error) => (None, None, Some(error)),
    }
}

/// Polls the portal every `pollSeconds`, or at once when woken, for the life of the app.
fn poll(app: AppHandle) {
    let monitor = app.state::<Arc<Monitor>>().inner().clone();
    let service = app.state::<Arc<Service>>().inner().clone();
    let every = Duration::from_secs(service::contract().poll_seconds);
    loop {
        let (summary, inbox, error) = read_portal(&service);
        let fresh = match (&summary, monitor.alerts.lock()) {
            (Some(summary), Ok(mut alerts)) => {
                alerts.fresh(summary, inbox.as_ref(), Instant::now())
            }
            _ => Vec::new(),
        };
        if let Ok(mut last) = monitor.last.lock() {
            *last = Reading {
                summary,
                error,
                at: std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .ok()
                    .map(|d| d.as_secs()),
            };
        }
        redraw(&app);
        for alert in fresh {
            notify(&app, alert);
        }
        let Ok(mut wake) = monitor.wake.lock() else {
            return;
        };
        if !*wake {
            wake = match monitor.signal.wait_timeout(wake, every) {
                Ok((guard, _)) => guard,
                Err(_) => return,
            };
        }
        *wake = false;
    }
}

/// Raises one desktop notification. On Linux a click opens its screen; elsewhere the
/// notification only shows, and the tray's go-to-screen reaches it.
fn notify(app: &AppHandle, alert: Alert) {
    let mut notification = notify_rust::Notification::new();
    notification
        .appname(APP_NAME)
        .summary(&alert.title)
        .body(&alert.body);
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        notification.action("default", "Open");
        let handle = app.clone();
        std::thread::spawn(move || match notification.show() {
            Ok(shown) => shown.wait_for_action(|action| {
                if action == "default" {
                    let app = handle.clone();
                    let (panel, href) = (alert.panel.clone(), alert.href.clone());
                    let _ = handle.run_on_main_thread(move || open_screen(&app, &panel, &href));
                }
            }),
            Err(err) => eprintln!("failed to show a notification: {err}"),
        });
    }
    #[cfg(not(all(unix, not(target_os = "macos"))))]
    {
        let _ = app;
        if let Err(err) = notification.show() {
            eprintln!("failed to show a notification: {err}");
        }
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

/// Saves the start-at-login choice and applies it.
pub(crate) fn set_autostart(app: &AppHandle, wanted: bool) {
    let prefs = app.state::<Prefs>();
    if let Ok(mut current) = prefs.current.lock() {
        current.autostart = wanted;
        if let Err(err) = current.save(&prefs.dir) {
            eprintln!("failed to save {}: {err}", settings::FILE);
        }
    }
    reconcile_autostart(app);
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

/// Points the main window at the portal once the service is bound, and reads it at once.
fn on_service_change(app: &AppHandle, status: &Status) {
    refresh_now(app);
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
            let autostart = current.autostart;
            app.manage(Prefs {
                dir,
                current: Mutex::new(current),
            });
            app.manage(Mode {
                trayless,
                project: project.display().to_string(),
                version: app.package_info().version.to_string(),
            });
            let service = Arc::new(Service::new(project));
            app.manage(service.clone());
            app.manage(Arc::new(Monitor::default()));
            reconcile_autostart(app.handle());
            if trayless {
                show_window(app.handle());
            } else {
                tray::build(app.handle(), autostart)?;
                if !platform::launched_at_login(std::env::args_os()) {
                    show_window(app.handle());
                }
            }
            let handle = app.handle().clone();
            std::thread::spawn(move || {
                service.supervise(|status| on_service_change(&handle, status));
            });
            let polled = app.handle().clone();
            std::thread::spawn(move || poll(polled));
            Ok(())
        })
        .on_window_event(move |window, event| {
            // The summary window only hides; the main one hides with a tray and quits without one.
            if let WindowEvent::CloseRequested { api, .. } = event {
                if window.label() == "summary" || !trayless {
                    api.prevent_close();
                    let _ = window.hide();
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            service_status,
            shell_mode,
            tray_snapshot,
            open_screen_command,
            open_portal,
            refresh
        ])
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
