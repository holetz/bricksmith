//! The portal's `/api/summary` as the tray shows it: one of seven states, an icon, a tooltip and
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
    /// The panel could not be read, or its first read has not ended (`pending`).
    pub unread: bool,
    pub pending: bool,
    /// Only a part was read: `waiting` is a floor.
    pub partial: bool,
    /// The panel is not set up in this project, or has nothing of it to read: it says nothing of the state.
    pub unset: bool,
}

/// What `/api/summary` answers: the heaviest state, the items waiting and every panel's row.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct Summary {
    pub state: String,
    pub waiting: u32,
    /// How many panels of the project are set up; absent on an older portal, which does not say.
    pub set_up: Option<u32>,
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
    /// The portal answers and something it should say is not known: never the same as clear.
    Unknown,
    /// No panel is set up in this project, so there is nothing to be clear about.
    Unset,
    /// The portal is not answering: starting, failed, or the read did not come back.
    Offline,
}

/// Maps the summary to the tray. No summary is offline; only `ok` with every panel read is all
/// clear; `unknown` and an unrecognised word are unknown, unless no panel is set up at all.
pub fn tray_state(summary: Option<&Summary>) -> TrayState {
    let Some(summary) = summary else {
        return TrayState::Offline;
    };
    match summary.state.as_str() {
        "critical" => TrayState::Critical(summary.waiting),
        "attention" => TrayState::Attention,
        "running" => TrayState::Running,
        "ok" | "unknown" if summary.set_up == Some(0) && gaps(summary).is_empty() => {
            TrayState::Unset
        }
        "ok" if gaps(summary).is_empty() => TrayState::Clear,
        _ => TrayState::Unknown,
    }
}

/// The icon file of a state, under `icons/`.
pub fn icon_name(state: TrayState) -> &'static str {
    match state {
        TrayState::Clear => "tray-ok.png",
        TrayState::Attention => "tray-attention.png",
        TrayState::Critical(_) => "tray-critical.png",
        TrayState::Running => "tray-running.png",
        TrayState::Unknown => "tray-unknown.png",
        TrayState::Unset => "tray-unset.png",
        TrayState::Offline => "tray-offline.png",
    }
}

/// What the summary does not know, in words: the panels not read, read in part or still loading.
fn gaps(summary: &Summary) -> String {
    let count = |wanted: fn(&PanelRow) -> bool| summary.panels.iter().filter(|p| wanted(p)).count();
    [
        (count(|p| p.unread && !p.pending), "could not be read"),
        (count(|p| p.partial && !p.unread), "read in part"),
        (count(|p| p.unread && p.pending), "still loading"),
    ]
    .iter()
    .filter(|(n, _)| *n > 0)
    .map(|(n, words)| format!("{n} {} {words}", if *n == 1 { "panel" } else { "panels" }))
    .collect::<Vec<_>>()
    .join(", ")
}

/// The words of a reading, so the tooltip never relies on the icon's color. A count is a floor
/// ("at least") while a panel is missing, and what is missing is named in every state.
pub fn label(summary: Option<&Summary>) -> String {
    let missing = summary.map(gaps).unwrap_or_default();
    let floor = if missing.is_empty() { "" } else { "at least " };
    let state = tray_state(summary);
    let words = match state {
        TrayState::Clear => "all clear".into(),
        TrayState::Attention => "needs attention".into(),
        TrayState::Critical(0) => "critical".into(),
        TrayState::Critical(1) => format!("critical: {floor}1 item waiting"),
        TrayState::Critical(n) => format!("critical: {floor}{n} items waiting"),
        TrayState::Running => "running".into(),
        TrayState::Unknown => "not known".into(),
        TrayState::Unset => "nothing is set up".into(),
        TrayState::Offline => "offline".into(),
    };
    match (missing.is_empty(), state) {
        (true, _) => words,
        (false, TrayState::Unknown) => format!("{words}: {missing}"),
        (false, _) => format!("{words}; {missing}"),
    }
}

/// The tooltip: the app, the project and the reading in words.
pub fn tooltip(summary: Option<&Summary>, project: &str) -> String {
    if project.is_empty() {
        format!("{} — {}", crate::APP_NAME, label(summary))
    } else {
        format!("{} · {project} — {}", crate::APP_NAME, label(summary))
    }
}

/// The text beside the icon where the tray shows one: the count when critical (`3+` when a panel
/// is missing), else nothing.
pub fn title(summary: Option<&Summary>) -> Option<String> {
    let whole = summary.map(gaps).unwrap_or_default().is_empty();
    match tray_state(summary) {
        TrayState::Critical(n) if n > 0 => Some(format!("{n}{}", if whole { "" } else { "+" })),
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
        assert_eq!(tray_state(Some(&summary("unknown", 0))), TrayState::Unknown);
        assert_eq!(
            tray_state(Some(&summary("attention", 2))),
            TrayState::Attention
        );
        assert_eq!(
            tray_state(Some(&summary("critical", 3))),
            TrayState::Critical(3)
        );
        assert_eq!(tray_state(Some(&summary("running", 0))), TrayState::Running);
        assert_eq!(tray_state(Some(&summary("other", 0))), TrayState::Unknown);
        assert_eq!(tray_state(Some(&summary("", 0))), TrayState::Unknown);
    }

    #[test]
    fn the_contract_states_are_all_mapped() {
        for word in &crate::service::contract().states {
            let state = tray_state(Some(&summary(word, 1)));
            assert_ne!(state, TrayState::Offline, "{word}");
            assert_eq!(state == TrayState::Clear, word == "ok", "{word}");
        }
    }

    #[test]
    fn each_state_has_its_own_icon_and_words() {
        let readings = [
            None,
            Some(summary("ok", 0)),
            Some(summary("unknown", 0)),
            Some(Summary {
                set_up: Some(0),
                ..summary("unknown", 0)
            }),
            Some(summary("running", 0)),
            Some(summary("attention", 1)),
            Some(summary("critical", 1)),
        ];
        let icons: std::collections::HashSet<_> = readings
            .iter()
            .map(|r| icon_name(tray_state(r.as_ref())))
            .collect();
        let words: std::collections::HashSet<_> =
            readings.iter().map(|r| label(r.as_ref())).collect();
        assert_eq!(icons.len(), 7);
        assert_eq!(words.len(), 7);
    }

    #[test]
    fn the_critical_count_shows_in_the_tooltip_and_the_title() {
        let critical = summary("critical", 4);
        assert_eq!(
            tooltip(Some(&critical), "proj"),
            "bricksmith · proj — critical: 4 items waiting"
        );
        assert_eq!(title(Some(&critical)), Some("4".into()));
        assert_eq!(
            tooltip(Some(&summary("ok", 0)), ""),
            "bricksmith — all clear"
        );
        assert_eq!(title(Some(&summary("critical", 0))), None);
        assert_eq!(title(Some(&summary("attention", 2))), None);
        assert_eq!(title(None), None);
    }

    /// A summary with one panel not read, two read in part and one whose first read goes on.
    fn missing(state: &str, waiting: u32) -> Summary {
        let row = |unread, pending, partial| PanelRow {
            unread,
            pending,
            partial,
            ..PanelRow::default()
        };
        Summary {
            panels: vec![
                PanelRow::default(),
                row(true, false, false),
                row(false, false, true),
                row(false, false, true),
                row(true, true, false),
            ],
            ..summary(state, waiting)
        }
    }

    #[test]
    fn what_was_not_read_is_named_and_makes_a_count_a_floor() {
        let gaps = "1 panel could not be read, 2 panels read in part, 1 panel still loading";
        assert_eq!(
            label(Some(&missing("unknown", 0))),
            format!("not known: {gaps}")
        );
        assert_eq!(
            label(Some(&missing("running", 0))),
            format!("running; {gaps}")
        );
        let critical = missing("critical", 3);
        assert_eq!(
            label(Some(&critical)),
            format!("critical: at least 3 items waiting; {gaps}")
        );
        assert_eq!(title(Some(&critical)), Some("3+".into()));
        assert_eq!(label(Some(&summary("unknown", 0))), "not known");
        // whatever the word says, a missing panel is never all clear
        assert_eq!(tray_state(Some(&missing("ok", 0))), TrayState::Unknown);
    }

    /// A summary of a panel that is not set up beside `others`, `set_up` of which are.
    fn beside_unset(state: &str, set_up: u32, others: Vec<PanelRow>) -> Summary {
        let unset = PanelRow {
            state: "unknown".into(),
            reason: "no warehouse".into(),
            unset: true,
            ..PanelRow::default()
        };
        Summary {
            set_up: Some(set_up),
            panels: others.into_iter().chain([unset]).collect(),
            ..summary(state, 0)
        }
    }

    #[test]
    fn a_panel_that_is_not_set_up_leaves_the_all_clear() {
        let read = beside_unset("ok", 1, vec![PanelRow::default()]);
        assert_eq!(tray_state(Some(&read)), TrayState::Clear);
        assert_eq!(label(Some(&read)), "all clear");
    }

    #[test]
    fn a_panel_that_is_set_up_and_fails_stays_not_known() {
        let failed = PanelRow {
            unread: true,
            ..PanelRow::default()
        };
        let read = beside_unset("unknown", 1, vec![failed.clone()]);
        assert_eq!(tray_state(Some(&read)), TrayState::Unknown);
        assert_eq!(
            label(Some(&read)),
            "not known: 1 panel could not be read",
            "the one not set up is not counted"
        );
        // a screen of the portal itself that fails is not "nothing is set up" either
        let read = beside_unset("unknown", 0, vec![failed]);
        assert_eq!(tray_state(Some(&read)), TrayState::Unknown);
    }

    #[test]
    fn no_panel_set_up_is_said_and_is_never_all_clear() {
        for word in ["ok", "unknown"] {
            let read = beside_unset(word, 0, vec![PanelRow::default()]);
            assert_eq!(tray_state(Some(&read)), TrayState::Unset, "{word}");
            assert_eq!(label(Some(&read)), "nothing is set up");
            assert_eq!(title(Some(&read)), None);
        }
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
        assert!(!parsed.panels[0].unread, "an older portal does not say");
        let gap = r#"{"state": "unknown", "panels": [{"id": "jobs", "unread": true, "pending": true, "partial": true},
            {"id": "costs", "unset": true}], "set_up": 1}"#;
        assert_eq!(parsed.set_up, None, "nor how many panels are set up");
        let read = parse_summary(gap).unwrap();
        let row = &read.panels[0];
        assert!(row.unread && row.pending && row.partial && !row.unset);
        assert!(read.panels[1].unset);
        assert_eq!(read.set_up, Some(1));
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
