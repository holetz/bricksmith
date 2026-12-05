//! The `bricksmith portal serve` child: finding the launcher, starting it on the project with the
//! run's token, reading the JSON line it prints once bound, and restarting it when it exits.
//! Nothing here touches Tauri, so it is tested alone.

use std::ffi::{OsStr, OsString};
use std::io::{BufRead, BufReader, Read};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdout, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, OnceLock};

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::childenv;
use crate::supervise::Backoff;

/// The child contract, shared with the Python test that runs the real `bricksmith portal serve`.
const CONTRACT_JSON: &str = include_str!("../../contract.json");

/// What `desktop/contract.json` declares.
#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Contract {
    pub launcher_env: String,
    pub launcher: String,
    pub serve_args: Vec<String>,
    pub project_flag: String,
    pub token_env: String,
    pub summary_path: String,
    pub inbox_path: String,
    /// The portal's summary states; the tests pin the tray mapping to them.
    #[cfg_attr(not(test), allow(dead_code))]
    pub states: Vec<String>,
    pub poll_seconds: u64,
}

/// The contract, parsed once.
pub fn contract() -> &'static Contract {
    static CONTRACT: OnceLock<Contract> = OnceLock::new();
    CONTRACT.get_or_init(|| serde_json::from_str(CONTRACT_JSON).expect("desktop/contract.json"))
}

/// Where the service stands, as the local page and the tray show it.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(tag = "state", rename_all = "lowercase")]
pub enum Status {
    Starting,
    Ready { url: String, port: u16 },
    Failed { code: String, message: String },
}

/// What `bricksmith portal serve --json` printed: the bound address, or a refusal.
#[derive(Debug, PartialEq, Eq)]
pub enum ServeOutput {
    Ready {
        url: String,
        port: u16,
        raw: String,
    },
    Refused {
        code: String,
        message: String,
        raw: String,
    },
}

/// The launcher to run: the override when set, else the first one on `PATH` —
/// `bricksmith` on Unix, `bricksmith.exe` then `bricksmith.cmd` on Windows.
pub fn resolve_launcher(
    env_override: Option<OsString>,
    path: Option<OsString>,
    windows: bool,
) -> Option<PathBuf> {
    if let Some(cli) = env_override.filter(|v| !v.is_empty()) {
        return Some(PathBuf::from(cli));
    }
    let name = &contract().launcher;
    let names: Vec<String> = if windows {
        vec![format!("{name}.exe"), format!("{name}.cmd")]
    } else {
        vec![name.clone()]
    };
    let path = path?;
    std::env::split_paths(&path).find_map(|dir| {
        names
            .iter()
            .map(|name| dir.join(name))
            .find(|candidate| candidate.is_file())
    })
}

/// The launcher this process would run, looked up on the `PATH` its child gets — never inside an
/// AppImage.
pub fn current_launcher() -> Option<PathBuf> {
    let path = match childenv::changed("PATH") {
        Some(cleaned) => cleaned.map(OsString::from),
        None => std::env::var_os("PATH"),
    };
    resolve_launcher(
        std::env::var_os(&contract().launcher_env),
        path,
        cfg!(windows),
    )
}

/// The arguments that start the portal of `project`, bound to loopback.
pub fn serve_args(project: &Path) -> Vec<OsString> {
    let contract = contract();
    let mut args: Vec<OsString> = contract.serve_args.iter().map(OsString::from).collect();
    args.push(OsString::from(&contract.project_flag));
    args.push(project.as_os_str().to_os_string());
    args
}

/// A fresh per-run token: 32 random bytes as 64 hex characters (the portal wants 32 or more).
pub fn mint_token() -> String {
    let mut bytes = [0u8; 32];
    getrandom::fill(&mut bytes).expect("the system random source");
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// Reads the JSON value on `bricksmith`'s stdout. `None` while the text so far is not yet a whole value.
pub fn parse_serve_output(text: &str) -> Option<ServeOutput> {
    let value: Value = serde_json::from_str(text.trim()).ok()?;
    let raw = text.trim().to_string();
    let field = |key: &str| value.get(key).and_then(Value::as_str).map(str::to_string);
    if value.get("ok") == Some(&Value::Bool(true)) {
        let port = value
            .get("port")
            .and_then(Value::as_u64)
            .and_then(|p| u16::try_from(p).ok());
        if let (Some(url), Some(port)) = (field("url"), port) {
            return Some(ServeOutput::Ready { url, port, raw });
        }
    }
    Some(ServeOutput::Refused {
        code: field("code").unwrap_or_else(|| "portal-serve-unexpected".into()),
        message: field("message").unwrap_or_else(|| raw.clone()),
        raw,
    })
}

/// A running `bricksmith portal serve`. Its stdout stays open for the child's whole life.
pub struct Running {
    pub child: Child,
    _stdout: BufReader<ChildStdout>,
}

fn command(launcher: &Path, project: &Path, token: &str) -> Command {
    let mut command = Command::new(launcher);
    childenv::apply(&mut command)
        .args(serve_args(project))
        .env(&contract().token_env, token)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    crate::orphan::bind(&mut command);
    command
}

/// Starts `bricksmith portal serve` and waits for what it prints: `Ready` keeps the child
/// running, anything else has already reaped it.
pub fn start(
    launcher: &Path,
    project: &Path,
    token: &str,
) -> Result<(Option<Running>, ServeOutput), String> {
    let mut child = command(launcher, project, token)
        .spawn()
        .map_err(|err| format!("failed to run {}: {err}", launcher.display()))?;
    crate::orphan::adopt(&child);
    let stdout = child.stdout.take().ok_or("the child has no stdout")?;
    let mut reader = BufReader::new(stdout);
    let mut text = String::new();
    loop {
        let mut line = String::new();
        let read = reader
            .read_line(&mut line)
            .map_err(|err| format!("failed to read {}: {err}", launcher.display()))?;
        text.push_str(&line);
        if let Some(output) = parse_serve_output(&text) {
            if matches!(output, ServeOutput::Ready { .. }) {
                // Drain stderr for the child's life: a full pipe would block the server.
                if let Some(mut err) = child.stderr.take() {
                    std::thread::spawn(move || std::io::copy(&mut err, &mut std::io::sink()));
                }
                return Ok((
                    Some(Running {
                        child,
                        _stdout: reader,
                    }),
                    output,
                ));
            }
            let _ = child.wait();
            return Ok((None, output));
        }
        if read == 0 {
            let mut stderr = String::new();
            if let Some(mut err) = child.stderr.take() {
                let _ = err.read_to_string(&mut stderr);
            }
            let status = child.wait().map_err(|err| err.to_string())?;
            return Ok((
                None,
                ServeOutput::Refused {
                    code: "portal-serve-exited".into(),
                    message: format!(
                        "bricksmith exited ({status}) without an address: {}",
                        stderr.trim()
                    ),
                    raw: text,
                },
            ));
        }
    }
}

/// The supervised service: one child at a time, restarted with a growing wait until `stop`.
pub struct Service {
    project: PathBuf,
    token: String,
    status: Mutex<Option<Status>>,
    child: Mutex<Option<Running>>,
    stopping: AtomicBool,
}

impl Service {
    /// A service over `project`, holding a fresh token for the API.
    pub fn new(project: PathBuf) -> Self {
        Self {
            project,
            token: mint_token(),
            status: Mutex::new(None),
            child: Mutex::new(None),
            stopping: AtomicBool::new(false),
        }
    }

    /// The run's token, for the `Authorization: Bearer` of the tray's reads.
    pub fn token(&self) -> &str {
        &self.token
    }

    pub fn status(&self) -> Status {
        self.status
            .lock()
            .ok()
            .and_then(|s| s.clone())
            .unwrap_or(Status::Starting)
    }

    fn set(&self, status: Status, on_change: &impl Fn(&Status)) {
        if let Ok(mut current) = self.status.lock() {
            *current = Some(status.clone());
        }
        on_change(&status);
    }

    /// Runs until `stop`: starts the child, reports each change, waits for it to exit, and
    /// starts it again after the backoff.
    pub fn supervise(&self, on_change: impl Fn(&Status)) {
        let mut backoff = Backoff::default();
        while !self.stopping.load(Ordering::SeqCst) {
            self.set(Status::Starting, &on_change);
            let result = match current_launcher() {
                Some(launcher) => start(&launcher, &self.project, &self.token),
                None => Err(format!(
                    "no `bricksmith` on PATH; install bricksmith or set {} to its launcher",
                    contract().launcher_env
                )),
            };
            match result {
                Ok((Some(running), ServeOutput::Ready { url, port, .. })) => {
                    backoff.succeeded();
                    if let Ok(mut slot) = self.child.lock() {
                        *slot = Some(running);
                    }
                    self.set(Status::Ready { url, port }, &on_change);
                    self.wait_child();
                }
                Ok((_, ServeOutput::Refused { code, message, .. })) => {
                    self.set(Status::Failed { code, message }, &on_change);
                }
                Ok((None, ServeOutput::Ready { .. })) => {}
                Err(message) => self.set(
                    Status::Failed {
                        code: "portal-serve-spawn".into(),
                        message,
                    },
                    &on_change,
                ),
            }
            if !self.stopping.load(Ordering::SeqCst) {
                std::thread::sleep(backoff.failed());
            }
        }
    }

    /// Polls the child until it exits, without holding the lock across the wait, so `stop` can kill it.
    fn wait_child(&self) {
        loop {
            let exited = match self.child.lock() {
                Ok(mut slot) => match slot.as_mut().map(|r| r.child.try_wait()) {
                    Some(Ok(None)) => false,
                    _ => {
                        *slot = None;
                        true
                    }
                },
                Err(_) => true,
            };
            if exited {
                return;
            }
            std::thread::sleep(std::time::Duration::from_millis(250));
        }
    }

    /// Stops supervising and kills the child, waiting for it so no server outlives the app.
    pub fn stop(&self) {
        self.stopping.store(true, Ordering::SeqCst);
        if let Ok(mut slot) = self.child.lock() {
            if let Some(mut running) = slot.take() {
                let _ = running.child.kill();
                let _ = running.child.wait();
            }
        }
    }
}

/// `--check-service`: start the child once on `project`, print what it printed, stop it.
/// Exit 0 with an address, 1 on a refusal, 2 when no launcher was found or it could not run.
pub fn check(launcher: Option<PathBuf>, project: &Path) -> i32 {
    let Some(launcher) = launcher else {
        eprintln!(
            "no `bricksmith` on PATH; install bricksmith or set {}",
            contract().launcher_env
        );
        return 2;
    };
    match start(&launcher, project, &mint_token()) {
        Ok((running, output)) => {
            if let Some(mut running) = running {
                let _ = running.child.kill();
                let _ = running.child.wait();
            }
            match output {
                ServeOutput::Ready { raw, .. } => {
                    println!("{raw}");
                    0
                }
                ServeOutput::Refused { raw, message, .. } => {
                    eprintln!("{message}");
                    println!("{raw}");
                    1
                }
            }
        }
        Err(message) => {
            eprintln!("{message}");
            2
        }
    }
}

/// True when `name` is one of the program's arguments.
pub fn has_flag<I, S>(args: I, name: &str) -> bool
where
    I: IntoIterator<Item = S>,
    S: AsRef<OsStr>,
{
    args.into_iter().any(|arg| arg.as_ref() == name)
}

/// The project a launch names: `--project <dir>` or `--project=<dir>`. Empty values count as none.
pub fn project_arg<I, S>(args: I) -> Option<PathBuf>
where
    I: IntoIterator<Item = S>,
    S: AsRef<OsStr>,
{
    let mut args = args.into_iter();
    while let Some(arg) = args.next() {
        let arg = arg.as_ref().to_string_lossy().into_owned();
        let value = match arg.strip_prefix("--project=") {
            Some(value) => Some(value.to_string()),
            None if arg == "--project" => args
                .next()
                .map(|value| value.as_ref().to_string_lossy().into_owned()),
            None => continue,
        };
        return value.filter(|v| !v.is_empty()).map(PathBuf::from);
    }
    None
}

/// The project to serve: the launch's `--project`, else the saved one, else the working directory.
pub fn choose_project(
    arg: Option<PathBuf>,
    saved: Option<PathBuf>,
    cwd: Option<PathBuf>,
) -> PathBuf {
    arg.or(saved).or(cwd).unwrap_or_else(|| PathBuf::from("."))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("bd-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn the_contract_matches_the_portal_command() {
        let c = contract();
        assert_eq!(c.launcher_env, "BRICKSMITH_CLI");
        assert_eq!(c.token_env, "BRICKSMITH_PORTAL_TOKEN");
        assert_eq!(c.serve_args[..3], ["portal", "serve", "--json"]);
        assert!(c
            .serve_args
            .windows(2)
            .any(|w| w == ["--host", "127.0.0.1"]));
        assert_eq!(c.poll_seconds, 60);
    }

    #[test]
    fn serve_args_end_with_the_project() {
        let args = serve_args(Path::new("/work/proj"));
        let tail: Vec<_> = args[args.len() - 2..].to_vec();
        assert_eq!(
            tail,
            [OsString::from("--project"), OsString::from("/work/proj")]
        );
    }

    #[test]
    fn tokens_are_long_and_fresh() {
        let (a, b) = (mint_token(), mint_token());
        assert_eq!(a.len(), 64);
        assert!(a.chars().all(|c| c.is_ascii_hexdigit()));
        assert_ne!(a, b);
    }

    #[test]
    fn override_wins_over_path() {
        let found = resolve_launcher(
            Some("/opt/bricksmith".into()),
            Some("/usr/bin".into()),
            false,
        );
        assert_eq!(found, Some(PathBuf::from("/opt/bricksmith")));
    }

    #[test]
    fn finds_the_launcher_on_path_in_order() {
        let (a, b) = (temp_dir("a"), temp_dir("b"));
        std::fs::write(b.join("bricksmith"), "").unwrap();
        let path = std::env::join_paths([&a, &b]).unwrap();
        assert_eq!(
            resolve_launcher(None, Some(path.clone()), false),
            Some(b.join("bricksmith"))
        );
        assert_eq!(
            resolve_launcher(Some(OsString::new()), Some(path), false),
            Some(b.join("bricksmith"))
        );
        std::fs::remove_dir_all(&a).unwrap();
        std::fs::remove_dir_all(&b).unwrap();
    }

    #[test]
    fn windows_prefers_exe_then_cmd() {
        let dir = temp_dir("win");
        std::fs::write(dir.join("bricksmith.cmd"), "").unwrap();
        let path = std::env::join_paths([&dir]).unwrap();
        assert_eq!(
            resolve_launcher(None, Some(path.clone()), true),
            Some(dir.join("bricksmith.cmd"))
        );
        assert_eq!(resolve_launcher(None, Some(path), false), None);
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn no_path_no_launcher() {
        assert_eq!(resolve_launcher(None, None, false), None);
    }

    #[test]
    fn reads_the_handshake_line() {
        let text = "{\"ok\": true, \"url\": \"http://127.0.0.1:4000/auth?nonce=x\", \"port\": 4000, \"pid\": 7}\n";
        assert_eq!(parse_serve_output("{\"ok\": true,"), None);
        match parse_serve_output(text) {
            Some(ServeOutput::Ready { url, port, .. }) => {
                assert_eq!(url, "http://127.0.0.1:4000/auth?nonce=x");
                assert_eq!(port, 4000);
            }
            other => panic!("unexpected {other:?}"),
        }
    }

    #[test]
    fn a_ready_line_without_a_port_is_unexpected() {
        let text = r#"{"ok": true, "url": "http://127.0.0.1:1/"}"#;
        match parse_serve_output(text) {
            Some(ServeOutput::Refused { code, .. }) => assert_eq!(code, "portal-serve-unexpected"),
            other => panic!("unexpected {other:?}"),
        }
    }

    #[test]
    fn reads_a_refusal() {
        let text = r#"{"ok": false, "code": "port-in-use", "message": "port 9 is taken"}"#;
        match parse_serve_output(text) {
            Some(ServeOutput::Refused { code, message, .. }) => {
                assert_eq!(code, "port-in-use");
                assert_eq!(message, "port 9 is taken");
            }
            other => panic!("unexpected {other:?}"),
        }
    }

    #[test]
    fn status_serializes_for_the_page() {
        let ready = serde_json::to_value(Status::Ready {
            url: "u".into(),
            port: 9,
        })
        .unwrap();
        assert_eq!(
            ready,
            serde_json::json!({"state": "ready", "url": "u", "port": 9})
        );
        let starting = serde_json::to_value(Status::Starting).unwrap();
        assert_eq!(starting, serde_json::json!({"state": "starting"}));
    }

    #[test]
    fn flags_and_the_project_argument() {
        assert!(has_flag(["app", "--check-service"], "--check-service"));
        assert!(!has_flag(["app", "--autostart"], "--check-service"));
        assert_eq!(
            project_arg(["app", "--project", "/p"]),
            Some(PathBuf::from("/p"))
        );
        assert_eq!(
            project_arg(["app", "--project=/q"]),
            Some(PathBuf::from("/q"))
        );
        assert_eq!(project_arg(["app", "--project"]), None);
        assert_eq!(project_arg(["app", "--project="]), None);
    }

    #[test]
    fn the_argument_wins_then_the_saved_project_then_the_working_directory() {
        let (a, s, c) = (
            Some(PathBuf::from("/a")),
            Some(PathBuf::from("/s")),
            Some(PathBuf::from("/c")),
        );
        assert_eq!(
            choose_project(a.clone(), s.clone(), c.clone()),
            PathBuf::from("/a")
        );
        assert_eq!(choose_project(None, s, c.clone()), PathBuf::from("/s"));
        assert_eq!(choose_project(None, None, c), PathBuf::from("/c"));
    }

    #[cfg(unix)]
    fn fake(dir: &Path, body: &str) -> PathBuf {
        use std::os::unix::fs::PermissionsExt;
        let fake = dir.join("bricksmith");
        std::fs::write(&fake, body).unwrap();
        std::fs::set_permissions(&fake, std::fs::Permissions::from_mode(0o755)).unwrap();
        fake
    }

    #[cfg(unix)]
    #[test]
    fn start_reports_a_child_that_exits_without_an_address() {
        let dir = temp_dir("fake");
        let launcher = fake(&dir, "#!/bin/sh\necho broken >&2\nexit 3\n");
        let (running, output) = start(&launcher, &dir, "t").unwrap();
        assert!(running.is_none());
        match output {
            ServeOutput::Refused { code, message, .. } => {
                assert_eq!(code, "portal-serve-exited");
                assert!(message.contains("broken"), "{message}");
            }
            other => panic!("unexpected {other:?}"),
        }
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn start_passes_the_project_and_the_token_and_keeps_a_ready_child() {
        let dir = temp_dir("ready");
        let seen = dir.join("seen");
        let script = format!(
            "#!/bin/sh\necho \"$@|$BRICKSMITH_PORTAL_TOKEN\" > '{}'\nprintf '{{\"ok\": true, \"url\": \"http://127.0.0.1:9/auth?nonce=n\", \"port\": 9, \"pid\": 1}}\\n'\nexec sleep 30\n",
            seen.display()
        );
        let launcher = fake(&dir, &script);
        let (running, output) = start(&launcher, Path::new("/work/proj"), "secret-token").unwrap();
        let mut running = running.expect("a ready child keeps running");
        assert!(matches!(output, ServeOutput::Ready { port: 9, .. }));
        assert!(running.child.try_wait().unwrap().is_none());
        let recorded = std::fs::read_to_string(&seen).unwrap();
        assert_eq!(
            recorded.trim(),
            "portal serve --json --host 127.0.0.1 --project /work/proj|secret-token"
        );
        running.child.kill().unwrap();
        running.child.wait().unwrap();
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
