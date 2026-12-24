//! The tray icon and its menu: show the summary, open the portal, go to a screen, refresh now,
//! mute notifications, start at login, about and quit.
//!
//! On Windows a left click shows the summary window and a right click the menu; on Linux
//! (AppIndicator) any click opens the menu, so its first item shows the summary.

use std::sync::Mutex;

use tauri::image::Image;
use tauri::menu::{CheckMenuItem, Menu, MenuEvent, MenuItem, PredefinedMenuItem, Submenu};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, Wry};

use crate::state::{self, PanelRow, Summary, TrayState};

const TRAY_ID: &str = "bricksmith";
pub const MENU_SUMMARY: &str = "summary";
pub const MENU_OPEN: &str = "open";
pub const MENU_SCREENS: &str = "screens";
pub const MENU_NO_SCREENS: &str = "no-screens";
pub const MENU_REFRESH: &str = "refresh";
pub const MENU_MUTE: &str = "mute";
pub const MENU_AUTOSTART: &str = "autostart";
pub const MENU_ABOUT: &str = "about";
pub const MENU_QUIT: &str = "quit";
const SCREEN_PREFIX: &str = "screen:";

/// What a menu item asks for.
#[derive(Debug, PartialEq, Eq)]
pub enum Action {
    Summary,
    OpenPortal,
    Screen(String),
    Refresh,
    Mute,
    ToggleAutostart,
    About,
    Quit,
}

/// The fixed items of the menu, in order: id and label. `screens` is the go-to-screen submenu.
pub fn fixed_items() -> [(&'static str, &'static str); 9] {
    [
        (MENU_SUMMARY, "Show summary"),
        (MENU_OPEN, "Open portal"),
        (MENU_SCREENS, "Go to screen"),
        (MENU_REFRESH, "Refresh now"),
        (MENU_MUTE, "Mute notifications for 1 hour"),
        (MENU_AUTOSTART, "Start at login"),
        (MENU_ABOUT, "About bricksmith"),
        (MENU_QUIT, "Quit"),
        (MENU_NO_SCREENS, "No screen yet"),
    ]
}

/// The go-to-screen items for the panels of a summary: id and label.
pub fn screen_items(panels: &[PanelRow]) -> Vec<(String, String)> {
    panels
        .iter()
        .map(|p| {
            let label = if p.title.is_empty() { &p.id } else { &p.title };
            (format!("{SCREEN_PREFIX}{}", p.id), label.clone())
        })
        .collect()
}

/// The action of a menu id.
pub fn action(id: &str) -> Option<Action> {
    Some(match id {
        MENU_SUMMARY => Action::Summary,
        MENU_OPEN => Action::OpenPortal,
        MENU_REFRESH => Action::Refresh,
        MENU_MUTE => Action::Mute,
        MENU_AUTOSTART => Action::ToggleAutostart,
        MENU_ABOUT => Action::About,
        MENU_QUIT => Action::Quit,
        other => {
            let panel = other.strip_prefix(SCREEN_PREFIX)?;
            if panel.is_empty() {
                return None;
            }
            Action::Screen(panel.to_string())
        }
    })
}

/// The PNG of a tray state.
fn icon_bytes(state: TrayState) -> &'static [u8] {
    match state::icon_name(state) {
        "tray-ok.png" => include_bytes!("../icons/tray-ok.png"),
        "tray-attention.png" => include_bytes!("../icons/tray-attention.png"),
        "tray-critical.png" => include_bytes!("../icons/tray-critical.png"),
        "tray-running.png" => include_bytes!("../icons/tray-running.png"),
        "tray-unknown.png" => include_bytes!("../icons/tray-unknown.png"),
        "tray-unset.png" => include_bytes!("../icons/tray-unset.png"),
        _ => include_bytes!("../icons/tray-offline.png"),
    }
}

/// The start-at-login check item, kept so a toggle can show the state it reached.
struct AutostartItem(CheckMenuItem<Wry>);

/// The go-to-screen submenu and what it shows now. `shown` is `None` until the first fill, so an
/// empty list still gets its placeholder item.
struct ScreensMenu {
    submenu: Submenu<Wry>,
    shown: Mutex<Shown>,
}

/// The listed screens (`None` before the first fill) and their menu items.
type Shown = (Option<Vec<(String, String)>>, Vec<MenuItem<Wry>>);

/// Creates the tray icon and its menu, offline until the first read.
pub fn build(app: &AppHandle, autostart: bool) -> tauri::Result<()> {
    let labels: std::collections::HashMap<_, _> = fixed_items().into_iter().collect();
    let item = |id: &str| MenuItem::with_id(app, id, labels[id], true, None::<&str>);
    let summary = item(MENU_SUMMARY)?;
    let open = item(MENU_OPEN)?;
    let submenu = Submenu::with_id(app, MENU_SCREENS, labels[MENU_SCREENS], true)?;
    let refresh = item(MENU_REFRESH)?;
    let mute = item(MENU_MUTE)?;
    let start = CheckMenuItem::with_id(
        app,
        MENU_AUTOSTART,
        labels[MENU_AUTOSTART],
        true,
        autostart,
        None::<&str>,
    )?;
    let about = item(MENU_ABOUT)?;
    let quit = item(MENU_QUIT)?;
    let one = PredefinedMenuItem::separator(app)?;
    let two = PredefinedMenuItem::separator(app)?;
    let menu = Menu::with_items(
        app,
        &[
            &summary, &open, &submenu, &refresh, &one, &mute, &start, &about, &two, &quit,
        ],
    )?;
    TrayIconBuilder::with_id(TRAY_ID)
        .icon(Image::from_bytes(icon_bytes(TrayState::Offline))?)
        .tooltip(state::tooltip(None, ""))
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(on_menu_event)
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                crate::show_summary(tray.app_handle(), false);
            }
        })
        .build(app)?;
    app.manage(AutostartItem(start));
    app.manage(ScreensMenu {
        submenu,
        shown: Mutex::new((None, Vec::new())),
    });
    set_screens(app, &[]);
    Ok(())
}

/// Shows a reading on the icon, the tooltip and the title. Call on the main thread.
pub fn show_state(app: &AppHandle, summary: Option<&Summary>, project: &str, muted: bool) {
    let Some(tray) = app.tray_by_id(TRAY_ID) else {
        return;
    };
    if let Ok(icon) = Image::from_bytes(icon_bytes(state::tray_state(summary))) {
        let _ = tray.set_icon(Some(icon));
    }
    let mut tip = state::tooltip(summary, project);
    if muted {
        tip.push_str(" (notifications muted)");
    }
    let _ = tray.set_tooltip(Some(tip));
    let _ = tray.set_title(state::title(summary));
}

/// Lists the panels in the go-to-screen submenu. Nothing happens when the list is what is
/// already shown: the AppIndicator closes an open menu on every change. Call on the main thread.
pub fn set_screens(app: &AppHandle, panels: &[PanelRow]) {
    let Some(menu) = app.try_state::<ScreensMenu>() else {
        return;
    };
    let Ok(mut shown) = menu.shown.lock() else {
        return;
    };
    let wanted = screen_items(panels);
    if shown.0.as_ref() == Some(&wanted) {
        return;
    }
    for item in shown.1.drain(..) {
        let _ = menu.submenu.remove(&item);
    }
    let mut items = Vec::new();
    if wanted.is_empty() {
        let label = fixed_items()
            .into_iter()
            .find(|(id, _)| *id == MENU_NO_SCREENS)
            .map_or("", |(_, label)| label);
        if let Ok(item) = MenuItem::with_id(app, MENU_NO_SCREENS, label, false, None::<&str>) {
            items.push(item);
        }
    }
    for (id, label) in &wanted {
        if let Ok(item) = MenuItem::with_id(app, id, label, true, None::<&str>) {
            items.push(item);
        }
    }
    for item in &items {
        let _ = menu.submenu.append(item);
    }
    *shown = (Some(wanted), items);
}

fn on_menu_event(app: &AppHandle, event: MenuEvent) {
    let Some(action) = action(event.id().as_ref()) else {
        return;
    };
    match action {
        Action::Summary => crate::show_summary(app, false),
        Action::OpenPortal => crate::show_window(app),
        Action::Screen(panel) => crate::open_screen(app, &panel, ""),
        Action::Refresh => crate::refresh_now(app),
        Action::Mute => crate::mute(app),
        Action::ToggleAutostart => {
            let wanted = !crate::autostart_wanted(app);
            crate::set_autostart(app, wanted);
            if let Some(item) = app.try_state::<AutostartItem>() {
                let _ = item.0.set_checked(crate::autostart_wanted(app));
            }
        }
        Action::About => crate::show_summary(app, true),
        Action::Quit => app.exit(0),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_menu_carries_every_entry_the_tray_promises() {
        let ids: Vec<_> = fixed_items().iter().map(|(id, _)| *id).collect();
        for id in [
            MENU_SUMMARY,
            MENU_OPEN,
            MENU_SCREENS,
            MENU_REFRESH,
            MENU_MUTE,
            MENU_AUTOSTART,
            MENU_ABOUT,
            MENU_QUIT,
        ] {
            assert!(ids.contains(&id), "{id}");
        }
        assert_eq!(
            fixed_items()[0].0,
            MENU_SUMMARY,
            "Linux opens the menu on any click"
        );
    }

    #[test]
    fn every_fixed_item_but_the_submenu_has_an_action() {
        for (id, _) in fixed_items() {
            let expected = !matches!(id, MENU_SCREENS | MENU_NO_SCREENS);
            assert_eq!(action(id).is_some(), expected, "{id}");
        }
        assert_eq!(action(MENU_QUIT), Some(Action::Quit));
        assert_eq!(action(MENU_MUTE), Some(Action::Mute));
    }

    #[test]
    fn one_screen_item_per_panel_opens_that_panel() {
        let panels = [
            PanelRow {
                id: "jobs".into(),
                title: "Jobs".into(),
                ..PanelRow::default()
            },
            PanelRow {
                id: "costs".into(),
                ..PanelRow::default()
            },
        ];
        let items = screen_items(&panels);
        assert_eq!(
            items,
            [
                ("screen:jobs".to_string(), "Jobs".to_string()),
                ("screen:costs".to_string(), "costs".to_string())
            ]
        );
        assert_eq!(action(&items[0].0), Some(Action::Screen("jobs".into())));
        assert_eq!(action("screen:"), None);
        assert_eq!(action("unknown"), None);
    }

    #[test]
    fn every_state_has_an_icon_that_decodes() {
        for s in [
            TrayState::Clear,
            TrayState::Attention,
            TrayState::Critical(2),
            TrayState::Running,
            TrayState::Unknown,
            TrayState::Unset,
            TrayState::Offline,
        ] {
            assert!(Image::from_bytes(icon_bytes(s)).is_ok(), "{s:?}");
            let other = s != TrayState::Offline;
            assert_eq!(
                icon_bytes(s) != icon_bytes(TrayState::Offline),
                other,
                "{s:?}"
            );
        }
    }
}
