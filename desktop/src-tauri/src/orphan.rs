//! Keeps the `bricksmith portal serve` child from outliving the app. Three layers, each covering what the
//! one before cannot: a signal handler sends SIGTERM/SIGINT/SIGHUP down the Quit path; on Linux the
//! child asks the kernel to kill it when the app dies (`PR_SET_PDEATHSIG`); on Windows the child
//! joins a Job Object that kills it when the app's last handle closes.

use std::process::{Child, Command};

use tauri::AppHandle;

/// Makes the child die with the app on Linux. The kernel ties the signal to the *thread* that
/// spawned the child, so the spawn must come from a thread that lives as long as the app.
#[cfg(target_os = "linux")]
pub fn bind(command: &mut Command) {
    use std::os::unix::process::CommandExt;
    // SAFETY: the closure runs between fork and exec and only calls async-signal-safe functions.
    unsafe {
        let parent = libc::getpid();
        command.pre_exec(move || {
            if libc::prctl(
                libc::PR_SET_PDEATHSIG,
                libc::SIGKILL as libc::c_ulong,
                0,
                0,
                0,
            ) == -1
            {
                return Err(std::io::Error::last_os_error());
            }
            // The app may have died between the fork and the prctl: nobody would signal then.
            if libc::getppid() != parent {
                return Err(std::io::Error::other(
                    "the parent exited before the child started",
                ));
            }
            Ok(())
        });
    }
}

#[cfg(not(target_os = "linux"))]
pub fn bind(_command: &mut Command) {}

/// Puts the child in the app's Job Object, which kills it when the app's last handle closes.
#[cfg(windows)]
pub fn adopt(child: &Child) {
    use std::os::windows::io::AsRawHandle;
    use std::sync::OnceLock;

    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };

    // The handle is kept for the whole process: closing it is what kills the children.
    static JOB: OnceLock<usize> = OnceLock::new();
    let job = *JOB.get_or_init(|| unsafe {
        let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
        if job.is_null() {
            return 0;
        }
        let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        let set = SetInformationJobObject(
            job,
            JobObjectExtendedLimitInformation,
            &info as *const _ as *const std::ffi::c_void,
            std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
        );
        if set == 0 {
            0
        } else {
            job as usize
        }
    });
    if job == 0 {
        eprintln!("failed to create the job object that ends the service with the app");
        return;
    }
    let assigned = unsafe { AssignProcessToJobObject(job as _, child.as_raw_handle() as _) };
    if assigned == 0 {
        eprintln!("failed to add the service to the job object");
    }
}

#[cfg(not(windows))]
pub fn adopt(_child: &Child) {}

/// SIGTERM, SIGINT and SIGHUP end the app through the same path as the tray's Quit, whose
/// `RunEvent::Exit` stops the service.
pub fn exit_on_signal(app: AppHandle) {
    if let Err(err) = ctrlc::set_handler(move || app.exit(0)) {
        eprintln!("failed to install the signal handler: {err}");
    }
}

#[cfg(all(test, target_os = "linux"))]
mod tests {
    use super::*;
    use std::io::{BufRead, BufReader};
    use std::process::Stdio;
    use std::time::{Duration, Instant};

    const HELPER_ENV: &str = "BRICKSMITH_ORPHAN_HELPER";

    fn alive(pid: u32) -> bool {
        match std::fs::read_to_string(format!("/proc/{pid}/stat")) {
            // A zombie waiting for a reaper is already dead.
            Ok(stat) => !stat
                .rsplit(')')
                .next()
                .unwrap_or("")
                .trim_start()
                .starts_with('Z'),
            Err(_) => false,
        }
    }

    /// Runs as the "app" of the test below: spawns a bound child, reports its pid and waits.
    #[test]
    fn parent_helper() {
        if std::env::var_os(HELPER_ENV).is_none() {
            return;
        }
        let mut command = Command::new("sleep");
        command.arg("60");
        bind(&mut command);
        let mut child = command.spawn().unwrap();
        println!("CHILD={}", child.id());
        std::thread::sleep(Duration::from_secs(60));
        let _ = child.wait();
    }

    #[test]
    fn child_dies_when_the_parent_is_killed() {
        let exe = std::env::current_exe().unwrap();
        let mut parent = Command::new(exe)
            .args(["--exact", "orphan::tests::parent_helper", "--nocapture"])
            .env(HELPER_ENV, "1")
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let mut lines = BufReader::new(parent.stdout.take().unwrap()).lines();
        let pid: u32 = loop {
            let line = lines.next().expect("the helper exited early").unwrap();
            if let Some(pid) = line.strip_prefix("CHILD=") {
                break pid.parse().unwrap();
            }
        };
        assert!(alive(pid), "the child should be running");
        parent.kill().unwrap();
        parent.wait().unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        while alive(pid) && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(50));
        }
        assert!(!alive(pid), "the child outlived its parent");
    }
}
