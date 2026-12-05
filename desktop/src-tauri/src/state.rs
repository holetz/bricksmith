//! The portal's `/api/summary` as the tray shows it: one of five states, an icon, a tooltip and
//! the count beside the icon. Pure functions, tested alone.

use serde::{Deserialize, Serialize};

/// One panel's row of the summary.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct PanelRow {
    pub id: String,
    pub title: String,
    pub state: String,
    pub waiting: u32,
    pub text: String,
    pub reason: String,
}

/// What `/api/summary` answers: the heaviest state, the items waiting and every panel's row.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct Summary {
    pub state: String,
    pub waiting: u32,
    pub panels: Vec<PanelRow>,
    pub project: String,
    pub at: String,
    /// The portal's `[portal] notifications` setting; absent (an older portal) means on.
    pub notifications: Option<bool>,
}

impl Summary {
    /// Whether the portal lets the tray raise desktop notifications.
    pub fn notifications_on(&self) -> bool {
        self.notifications.unwrap_or(true)
    }
}

/// Parses the summary body; an answer that is not one is an error the tray shows as offline.
pub fn parse_summary(body: &str) -> Result<Summary, String> {
    serde_json::from_str(body).map_err(|err| format!("not a portal summary: {err}"))
}

/// What the tray icon shows.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(tag = "tray", content = "count", rename_all = "lowercase")]
pub enum TrayState {
    Clear,
    Attention,
    /// Critical, with how many items wait for a person.
    Critical(u32),
    Running,
    /// The portal is not answering: starting, failed, or the read did not come back.
    Offline,
}

/// Maps the summary to the tray. No summary is offline; `ok` and `unknown` (a panel that cannot
/// read, which its screen explains) are all clear; an unrecognised word weighs as unknown.
pub fn tray_state(summary: Option<&Summary>) -> TrayState {
    let Some(summary) = summary else {
        return TrayState::Offline;
    };
    match summary.state.as_str() {
        "critical" => TrayState::Critical(summary.waiting),
        "attention" => TrayState::Attention,
        "running" => TrayState::Running,
        _ => TrayState::Clear,
    }
}

/// The icon file of a state, under `icons/`.
pub fn icon_name(state: TrayState) -> &'static str {
    match state {
        TrayState::Clear => "tray-ok.png",
        TrayState::Attention => "tray-attention.png",
        TrayState::Critical(_) => "tray-critical.png",
        TrayState::Running => "tray-running.png",
        TrayState::Offline => "tray-offline.png",
    }
}

/// The words of a state, so the tooltip never relies on the icon's color.
pub fn label(state: TrayState) -> String {
    match state {
        TrayState::Clear => "all clear".into(),
        TrayState::Attention => "needs attention".into(),
        TrayState::Critical(0) => "critical".into(),
        TrayState::Critical(1) => "critical: 1 item waiting".into(),
        TrayState::Critical(n) => format!("critical: {n} items waiting"),
        TrayState::Running => "running".into(),
        TrayState::Offline => "offline".into(),
    }
}

/// The tooltip: the app, the project and the state in words.
pub fn tooltip(state: TrayState, project: &str) -> String {
    if project.is_empty() {
        format!("{} — {}", crate::APP_NAME, label(state))
    } else {
        format!("{} · {project} — {}", crate::APP_NAME, label(state))
    }
}

/// The text beside the icon where the tray shows one (the count when critical), else nothing.
pub fn title(state: TrayState) -> Option<String> {
    match state {
        TrayState::Critical(n) if n > 0 => Some(n.to_string()),
        _ => None,
    }
}

/// Percent-encodes one route segment.
fn encode(segment: &str) -> String {
    let mut out = String::new();
    for byte in segment.bytes() {
        if byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'.' | b'_' | b'~') {
            out.push(char::from(byte));
        } else {
            out.push_str(&format!("%{byte:02X}"));
        }
    }
    out
}

/// The portal address of one screen: the shell routes by hash, `#/<panel id>`.
pub fn screen_url(port: u16, panel: &str) -> String {
    format!("http://127.0.0.1:{port}/#/{}", encode(panel))
}

/// The portal address an inbox item opens: its own hash route when it has one, else its panel.
pub fn item_url(port: u16, panel: &str, href: &str) -> String {
    match href.strip_prefix('#') {
        Some(route) if !route.is_empty() => format!("http://127.0.0.1:{port}/#{route}"),
        _ => screen_url(port, panel),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn summary(state: &str, waiting: u32) -> Summary {
        Summary {
            state: state.into(),
            waiting,
            ..Summary::default()
        }
    }

    #[test]
    fn every_portal_state_maps_to_a_tray_state() {
        assert_eq!(tray_state(None), TrayState::Offline);
        assert_eq!(tray_state(Some(&summary("ok", 0))), TrayState::Clear);
        assert_eq!(tray_state(Some(&summary("unknown", 0))), TrayState::Clear);
        assert_eq!(
            tray_state(Some(&summary("attention", 2))),
            TrayState::Attention
        );
        assert_eq!(
            tray_state(Some(&summary("critical", 3))),
            TrayState::Critical(3)
        );
        assert_eq!(tray_state(Some(&summary("running", 0))), TrayState::Running);
        assert_eq!(tray_state(Some(&summary("other", 0))), TrayState::Clear);
    }

    #[test]
    fn the_contract_states_are_all_mapped() {
        for word in &crate::service::contract().states {
            let state = tray_state(Some(&summary(word, 1)));
            assert_ne!(state, TrayState::Offline, "{word}");
        }
    }

    #[test]
    fn each_state_has_its_own_icon_and_words() {
        let states = [
            TrayState::Clear,
            TrayState::Attention,
            TrayState::Critical(1),
            TrayState::Running,
            TrayState::Offline,
        ];
        let icons: std::collections::HashSet<_> = states.iter().map(|s| icon_name(*s)).collect();
        let words: std::collections::HashSet<_> = states.iter().map(|s| label(*s)).collect();
        assert_eq!(icons.len(), 5);
        assert_eq!(words.len(), 5);
    }

    #[test]
    fn the_critical_count_shows_in_the_tooltip_and_the_title() {
        assert_eq!(
            tooltip(TrayState::Critical(4), "proj"),
            "bricksmith · proj — critical: 4 items waiting"
        );
        assert_eq!(tooltip(TrayState::Clear, ""), "bricksmith — all clear");
        assert_eq!(title(TrayState::Critical(4)), Some("4".into()));
        assert_eq!(title(TrayState::Critical(0)), None);
        assert_eq!(title(TrayState::Attention), None);
    }

    #[test]
    fn parses_the_portal_summary() {
        let body = r#"{"state": "attention", "waiting": 2, "project": "demo", "at": "t",
            "panels": [{"id": "monitoring", "title": "Monitoring", "state": "attention", "waiting": 2,
            "text": "2 alerts", "source": "s", "reason": ""}]}"#;
        let parsed = parse_summary(body).unwrap();
        assert_eq!(parsed.project, "demo");
        assert_eq!(parsed.panels[0].id, "monitoring");
        assert_eq!(parsed.panels[0].waiting, 2);
        assert!(parse_summary("<html>").is_err());
    }

    #[test]
    fn screen_addresses_use_the_hash_route() {
        assert_eq!(screen_url(9, "jobs"), "http://127.0.0.1:9/#/jobs");
        assert_eq!(screen_url(9, "a b"), "http://127.0.0.1:9/#/a%20b");
        assert_eq!(
            item_url(9, "jobs", "#/jobs/42"),
            "http://127.0.0.1:9/#/jobs/42"
        );
        assert_eq!(item_url(9, "jobs", ""), "http://127.0.0.1:9/#/jobs");
    }
}
