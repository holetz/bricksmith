//! Which critical items deserve a desktop notification: each one once for the app's life, none
//! while the user muted them. A critical inbox item is keyed by its panel and id; a panel that turns
//! critical with no critical item of its own is keyed by the panel.

use std::collections::HashSet;
use std::time::{Duration, Instant};

use serde::Deserialize;

use crate::state::Summary;

/// How long "mute notifications" lasts.
pub const MUTE: Duration = Duration::from_secs(60 * 60);

/// One item of `/api/inbox`.
#[derive(Clone, Debug, Default, PartialEq, Eq, Deserialize)]
#[serde(default)]
pub struct Item {
    pub panel: String,
    pub id: String,
    pub title: String,
    pub state: String,
    pub href: String,
}

/// What `/api/inbox` answers.
#[derive(Clone, Debug, Default, PartialEq, Eq, Deserialize)]
#[serde(default)]
pub struct Inbox {
    pub items: Vec<Item>,
}

/// Parses the inbox body.
pub fn parse_inbox(body: &str) -> Result<Inbox, String> {
    serde_json::from_str(body).map_err(|err| format!("not a portal inbox: {err}"))
}

/// One notification to raise.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Alert {
    pub key: String,
    pub title: String,
    pub body: String,
    pub panel: String,
    pub href: String,
}

/// The items already notified and the mute's end.
#[derive(Debug, Default)]
pub struct Alerts {
    seen: HashSet<String>,
    muted_until: Option<Instant>,
}

/// Every critical candidate of one read, in the order the portal listed them.
pub fn candidates(summary: &Summary, inbox: Option<&Inbox>) -> Vec<Alert> {
    let mut out = Vec::new();
    let items = inbox.map(|i| i.items.as_slice()).unwrap_or_default();
    for item in items.iter().filter(|i| i.state == "critical") {
        let panel_title = summary
            .panels
            .iter()
            .find(|p| p.id == item.panel)
            .map_or(item.panel.as_str(), |p| p.title.as_str());
        out.push(Alert {
            key: format!("item:{}/{}", item.panel, item.id),
            title: format!("Critical — {panel_title}"),
            body: item.title.clone(),
            panel: item.panel.clone(),
            href: item.href.clone(),
        });
    }
    for panel in summary.panels.iter().filter(|p| p.state == "critical") {
        if out.iter().any(|a| a.panel == panel.id) {
            continue;
        }
        out.push(Alert {
            key: format!("panel:{}", panel.id),
            title: format!("Critical — {}", panel.title),
            body: if panel.text.is_empty() {
                format!("{} turned critical", panel.title)
            } else {
                panel.text.clone()
            },
            panel: panel.id.clone(),
            href: String::new(),
        });
    }
    out
}

impl Alerts {
    /// The candidates never notified before. Each is remembered even while muted or while the portal
    /// has notifications off, so the end of either does not replay what it hid.
    pub fn fresh(&mut self, summary: &Summary, inbox: Option<&Inbox>, now: Instant) -> Vec<Alert> {
        let muted = self.is_muted(now) || !summary.notifications_on();
        candidates(summary, inbox)
            .into_iter()
            .filter(|alert| self.seen.insert(alert.key.clone()))
            .filter(|_| !muted)
            .collect()
    }

    /// Silences notifications for [`MUTE`] from `now`.
    pub fn mute(&mut self, now: Instant) {
        self.muted_until = Some(now + MUTE);
    }

    /// Whether notifications are silenced at `now`.
    pub fn is_muted(&self, now: Instant) -> bool {
        self.muted_until.is_some_and(|until| now < until)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::state::PanelRow;

    fn summary(panels: &[(&str, &str)]) -> Summary {
        Summary {
            panels: panels
                .iter()
                .map(|(id, state)| PanelRow {
                    id: (*id).into(),
                    title: id.to_uppercase(),
                    state: (*state).into(),
                    ..PanelRow::default()
                })
                .collect(),
            ..Summary::default()
        }
    }

    fn inbox(items: &[(&str, &str, &str)]) -> Inbox {
        Inbox {
            items: items
                .iter()
                .map(|(panel, id, state)| Item {
                    panel: (*panel).into(),
                    id: (*id).into(),
                    title: format!("item {id}"),
                    state: (*state).into(),
                    href: format!("#/{panel}/{id}"),
                })
                .collect(),
        }
    }

    #[test]
    fn a_new_critical_item_notifies_once() {
        let mut alerts = Alerts::default();
        let now = Instant::now();
        let s = summary(&[("jobs", "critical")]);
        let i = inbox(&[("jobs", "1", "critical"), ("jobs", "2", "attention")]);
        let first = alerts.fresh(&s, Some(&i), now);
        assert_eq!(first.len(), 1);
        assert_eq!(first[0].key, "item:jobs/1");
        assert_eq!(first[0].title, "Critical — JOBS");
        assert_eq!(first[0].href, "#/jobs/1");
        assert!(alerts.fresh(&s, Some(&i), now).is_empty());
        let more = inbox(&[("jobs", "1", "critical"), ("jobs", "3", "critical")]);
        let second = alerts.fresh(&s, Some(&more), now);
        assert_eq!(
            second.iter().map(|a| a.key.as_str()).collect::<Vec<_>>(),
            ["item:jobs/3"]
        );
    }

    #[test]
    fn a_critical_panel_without_items_notifies_by_panel() {
        let mut alerts = Alerts::default();
        let s = summary(&[("costs", "critical"), ("bi", "ok")]);
        let fresh = alerts.fresh(&s, None, Instant::now());
        assert_eq!(fresh.len(), 1);
        assert_eq!(fresh[0].key, "panel:costs");
        assert_eq!(fresh[0].panel, "costs");
    }

    #[test]
    fn muted_alerts_are_swallowed_and_not_replayed() {
        let mut alerts = Alerts::default();
        let now = Instant::now();
        alerts.mute(now);
        assert!(alerts.is_muted(now + Duration::from_secs(60)));
        let s = summary(&[("jobs", "critical")]);
        assert!(alerts.fresh(&s, None, now).is_empty());
        let later = now + MUTE + Duration::from_secs(1);
        assert!(!alerts.is_muted(later));
        assert!(alerts.fresh(&s, None, later).is_empty());
        let other = summary(&[("jobs", "critical"), ("bi", "critical")]);
        assert_eq!(alerts.fresh(&other, None, later).len(), 1);
    }

    #[test]
    fn the_portal_setting_off_swallows_alerts_and_on_resumes_for_new_ones() {
        let mut alerts = Alerts::default();
        let now = Instant::now();
        let mut s = summary(&[("jobs", "critical")]);
        s.notifications = Some(false);
        assert!(alerts.fresh(&s, None, now).is_empty());
        s.notifications = Some(true);
        assert!(alerts.fresh(&s, None, now).is_empty(), "not replayed");
        s.panels
            .push(summary(&[("bi", "critical")]).panels.remove(0));
        assert_eq!(alerts.fresh(&s, None, now).len(), 1);
    }

    #[test]
    fn an_older_summary_without_the_field_notifies() {
        let s = crate::state::parse_summary(r#"{"state":"critical","panels":[]}"#).unwrap();
        assert!(s.notifications_on());
        let off = crate::state::parse_summary(r#"{"notifications":false}"#).unwrap();
        assert!(!off.notifications_on());
    }

    #[test]
    fn the_setting_and_the_mute_combine() {
        let mut alerts = Alerts::default();
        let now = Instant::now();
        alerts.mute(now);
        let mut s = summary(&[("jobs", "critical")]);
        s.notifications = Some(true);
        assert!(alerts.fresh(&s, None, now).is_empty());
    }

    #[test]
    fn parses_the_inbox() {
        let body = r##"{"items": [{"panel": "jobs", "id": "7", "title": "Run failed", "state": "critical",
            "href": "#/jobs", "since": "", "kind": "run"}]}"##;
        let parsed = parse_inbox(body).unwrap();
        assert_eq!(parsed.items[0].title, "Run failed");
        assert!(parse_inbox("\"nope\"").is_err());
    }
}
