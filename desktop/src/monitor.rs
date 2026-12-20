//! Opt-in monitoring on a dedicated, pinned OpenSSH exec channel.
#[path = "bash.rs"]
mod bash;
#[path = "monitor_wire.rs"]
mod wire;
use super::{askpass_path, interactive, Target};
use crate::Tab;
use std::{
    io::{self, Read, Write},
    os::windows::{
        io::{AsRawHandle, FromRawHandle, OwnedHandle, RawHandle},
        process::{ChildExt, CommandExt},
    },
    process::{Child, Command, Stdio},
    ptr,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex,
    },
    thread,
    time::{Duration, Instant},
};

extern "system" {
    fn OpenProcess(access: u32, inherit: i32, pid: u32) -> RawHandle;
    fn WaitForSingleObject(handle: RawHandle, timeout: u32) -> u32;
    fn PeekNamedPipe(
        pipe: RawHandle,
        buf: *mut u8,
        size: u32,
        read: *mut u32,
        available: *mut u32,
        left: *mut u32,
    ) -> i32;
    fn CreateJobObjectW(attrs: *const u8, name: *const u16) -> RawHandle;
    fn SetInformationJobObject(job: RawHandle, kind: i32, data: *const JobLimits, size: u32)
        -> i32;
    fn AssignProcessToJobObject(job: RawHandle, process: RawHandle) -> i32;
    fn ResumeThread(thread: RawHandle) -> u32;
}

// JOBOBJECT_EXTENDED_LIMIT_INFORMATION. Only LimitFlags is set.
#[repr(C)]
#[derive(Default)]
struct JobLimits {
    time: [i64; 2],
    flags: u32,
    working_set: [usize; 2],
    active: u32,
    affinity: usize,
    priority: u32,
    scheduling: u32,
    io: [u64; 6],
    memory: [usize; 4],
}

fn kill_on_close_job() -> Option<OwnedHandle> {
    unsafe {
        let h = CreateJobObjectW(ptr::null(), ptr::null());
        if h.is_null() {
            return None;
        }
        let job = OwnedHandle::from_raw_handle(h);
        let limits = JobLimits {
            flags: 0x2000, // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            ..Default::default()
        };
        (SetInformationJobObject(h, 9, &limits, std::mem::size_of::<JobLimits>() as u32) != 0)
            .then_some(job)
    }
}

// Sole reader: never wait for the rest of a partial line or buffer unsolicited output.
fn read_ready(pipe: &mut (impl Read + AsRawHandle), buf: &mut [u8]) -> io::Result<usize> {
    let mut available = 0;
    let ok = unsafe {
        PeekNamedPipe(
            pipe.as_raw_handle(),
            ptr::null_mut(),
            0,
            ptr::null_mut(),
            &mut available,
            ptr::null_mut(),
        )
    };
    let n = available as usize;
    if ok == 0 {
        return Err(io::Error::last_os_error());
    }
    if n > buf.len() {
        return Err(io::ErrorKind::InvalidData.into());
    }
    pipe.read_exact(&mut buf[..n])?;
    Ok(n)
}

const PROBE_SOURCE: &str = include_str!("../../linux/desktop/vp_monitor_probe.py");

fn probe(source: &str) -> Option<String> {
    let (before, literal) = source.split_once("PROBE = r\"\"\"")?;
    let (command, after) = literal.split_once("\"\"\"")?;
    if before.contains("\"\"\"") || after.contains("\"\"\"") || command.is_empty() {
        return None;
    }
    Some(command.replace("\r\n", "\n"))
}

// Only Target::config output, never a command line taken from the terminal.
fn restrict(args: &mut Vec<String>, ask: bool) -> Option<()> {
    *args.iter_mut().find(|a| *a == "-tt")? = "-T".into();
    *args
        .iter_mut()
        .find(|a| *a == "StrictHostKeyChecking=ask")? = "StrictHostKeyChecking=yes".into();
    let mut options = vec![
        "GlobalKnownHostsFile=none",
        "CheckHostIP=no",
        "KbdInteractiveAuthentication=no",
    ];
    if !ask {
        options.extend(["BatchMode=yes", "PasswordAuthentication=no"]);
    }
    args.splice(
        0..0,
        options
            .into_iter()
            .flat_map(|o| ["-o".into(), o.to_owned()]),
    );
    Some(())
}

struct Shared {
    source: OwnedHandle,
    closed: AtomicBool,
    collector: Mutex<wire::Collector>,
}

impl Shared {
    fn live(&self) -> bool {
        !self.closed.load(Ordering::Acquire)
            && unsafe { WaitForSingleObject(self.source.as_raw_handle(), 0) == 258 }
    }

    fn exchange(&self, stdin: &mut impl Write, input: &[u8]) -> Option<()> {
        let request = self
            .collector
            .lock()
            .ok()?
            .tick(Instant::now(), input)
            .ok()?;
        if !self.live() {
            return None;
        }
        if request {
            stdin.write_all(b"1\n").ok()?;
        }
        Some(())
    }
}

struct Context {
    host: Vec<u16>,
    shared: Arc<Shared>,
    worker: thread::JoinHandle<()>,
}

// Do not retain the Tab, use terminal input, or resolve an alias again after open.
unsafe fn freeze(tab: *const Tab) -> Option<(Target, OwnedHandle)> {
    let session = &tab.as_ref()?.pty;
    if let Some(t) = session.transfer_target() {
        let h = OpenProcess(0x00101000, 0, session.live_pid()?);
        if h.is_null() {
            return None;
        }
        Some((t, OwnedHandle::from_raw_handle(h)))
    } else {
        let (mut t, options, _, handle) = interactive(tab)?;
        t.manual_options = options;
        Some((t, handle))
    }
}

// Both collectors run exactly one embedded request over a frozen SSH route.
// The caller must keep the private job alive for the lifetime of the child.
fn spawn_pinned(
    t: Target,
    source: &'static str,
    stdin: Stdio,
    live: impl Fn() -> bool,
) -> Option<(Child, OwnedHandle)> {
    if !live() {
        return None;
    }
    let (mut args, mut vars) = t.config().ok()?;
    let ask = matches!(t.auth, 0..=2) && std::env::var_os("VULPORYN_TEST_DIR").is_none();
    restrict(&mut args, ask)?;
    if ask {
        vars.insert("SSH_ASKPASS_REQUIRE".into(), "force".into());
        vars.insert("SSH_ASKPASS".into(), askpass_path()?);
        vars.insert("VULPORYN_ASK".into(), t.endpoint());
    } else {
        vars.clear();
        vars.insert("SSH_ASKPASS_REQUIRE".into(), "never".into());
    }
    let exe = Target::program();
    let job = kill_on_close_job()?;
    if !exe.is_absolute() || !live() {
        return None;
    }
    let mut child = Command::new(exe)
        .args(args)
        .arg(probe(source)?)
        .env_remove("SSH_ASKPASS")
        .env_remove("VULPORYN_ASK")
        .envs(vars)
        .stdin(stdin)
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .creation_flags(0x08000004) // CREATE_NO_WINDOW | CREATE_SUSPENDED
        .spawn()
        .ok()?;
    // Bind before allowing SSH to start (including a possible app askpass child).
    // Dropping the private job on any exit terminates the entire collector tree.
    if unsafe { AssignProcessToJobObject(job.as_raw_handle(), child.as_raw_handle()) } == 0 {
        let _ = child.kill();
        return None;
    }
    if !live() || unsafe { ResumeThread(child.main_thread_handle().as_raw_handle()) } != 1 {
        return None;
    }
    Some((child, job))
}

fn run(t: Target, shared: &Shared) -> Option<()> {
    let (mut child, _job) = spawn_pinned(t, PROBE_SOURCE, Stdio::piped(), || shared.live())?;
    let mut stdin = child.stdin.take()?;
    let mut stdout = child.stdout.take()?;
    let mut buf = [0; wire::MAX_LINE];
    while child.try_wait().ok()?.is_none() {
        let n = read_ready(&mut stdout, &mut buf).ok()?;
        shared.exchange(&mut stdin, &buf[..n])?;
        thread::park_timeout(Duration::from_millis(40));
    }
    Some(())
}

#[no_mangle]
unsafe extern "C" fn vp_monitor_open(tab: *const Tab) -> *mut Context {
    let Some((target, source)) = freeze(tab) else {
        return ptr::null_mut();
    };
    let shared = Arc::new(Shared {
        source,
        closed: AtomicBool::new(false),
        collector: Mutex::default(),
    });
    if !shared.live() {
        return ptr::null_mut();
    }
    let host = target.endpoint().encode_utf16().chain([0]).collect();
    let owner = shared.clone();
    let Ok(worker) = thread::Builder::new().spawn(move || {
        let _ = run(target, &owner);
    }) else {
        return ptr::null_mut();
    };
    Box::into_raw(Box::new(Context {
        host,
        shared,
        worker,
    }))
}

#[no_mangle]
unsafe extern "C" fn vp_monitor_host(ctx: *const Context) -> *const u16 {
    static EMPTY: [u16; 1] = [0];
    ctx.as_ref().map_or(EMPTY.as_ptr(), |c| c.host.as_ptr())
}

#[no_mangle]
unsafe extern "C" fn vp_monitor_poll(ctx: *mut Context, out: *mut f64) -> i32 {
    let Some(c) = ctx.as_ref() else { return -2 };
    if !c.shared.live() {
        return -1;
    }
    if out.is_null() || c.worker.is_finished() {
        return -2;
    }
    let Ok(mut collector) = c.shared.collector.try_lock() else {
        return 0;
    };
    let Some(frame) = collector.take() else {
        return 0;
    };
    ptr::copy_nonoverlapping(frame.as_ptr(), out, frame.len());
    1
}

#[no_mangle]
unsafe extern "C" fn vp_monitor_config(ctx: *mut Context, seconds: i32, paused: bool) {
    if let Some(c) = ctx.as_ref() {
        if let Ok(mut collector) = c.shared.collector.lock() {
            collector.configure(seconds, paused);
        }
        c.worker.thread().unpark();
    }
}

#[no_mangle]
unsafe extern "C" fn vp_monitor_close(ctx: *mut Context) {
    if !ctx.is_null() {
        let c = Box::from_raw(ctx);
        c.shared.closed.store(true, Ordering::Release);
        c.worker.thread().unpark();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn monitoring_writes_only_requests_and_stops_with_its_source() {
        // A local thread handle is also waitable; no Tab, UI, SSH or credentials.
        use std::os::windows::io::IntoRawHandle;
        let (stop, wait) = std::sync::mpsc::channel::<()>();
        let source = thread::spawn(move || {
            let _ = wait.recv();
        });
        let shared = Shared {
            source: unsafe { OwnedHandle::from_raw_handle(source.into_raw_handle()) },
            closed: AtomicBool::new(false),
            collector: Mutex::default(),
        };
        let mut requests = Vec::new();
        shared.exchange(&mut requests, b"").unwrap();
        shared
            .exchange(&mut requests, b"VP1 100 200 50 4 800 300 5000 400 10 20\n")
            .unwrap();
        let mut state = shared.collector.lock().unwrap();
        assert_eq!(state.take().unwrap()[1], 4.);
        state.configure(2, true);
        drop(state);
        shared.exchange(&mut requests, b"").unwrap();
        assert_eq!(requests, b"1\n");
        stop.send(()).unwrap();
        assert_eq!(
            unsafe { WaitForSingleObject(shared.source.as_raw_handle(), 2000) },
            0
        );
        assert!(!shared.live());
        assert!(shared.exchange(&mut requests, b"").is_none());
        assert_eq!(requests, b"1\n");
    }

    #[test]
    fn null_handles_do_not_start_or_poll() {
        unsafe {
            assert!(vp_monitor_open(ptr::null()).is_null());
            assert_eq!(*vp_monitor_host(ptr::null()), 0);
            let mut out = [42.; 9];
            assert_eq!(vp_monitor_poll(ptr::null_mut(), out.as_mut_ptr()), -2);
            assert_eq!(out, [42.; 9]);
            vp_monitor_config(ptr::null_mut(), 2, true);
            vp_monitor_close(ptr::null_mut());
        }
    }

    #[test]
    fn pipe_does_not_wait_for_a_line_or_consume_a_flood() {
        let (mut reader, mut writer) = std::io::pipe().unwrap();
        let mut buf = [0; wire::MAX_LINE];
        assert_eq!(read_ready(&mut reader, &mut buf).unwrap(), 0);
        writer.write_all(b"VP").unwrap();
        assert_eq!(read_ready(&mut reader, &mut buf).unwrap(), 2);
        assert_eq!(&buf[..2], b"VP");
        writer.write_all(&[b'0'; wire::MAX_LINE + 1]).unwrap();
        assert_eq!(
            read_ready(&mut reader, &mut buf).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
        assert_eq!(
            reader.read(&mut [0; wire::MAX_LINE + 1]).unwrap(),
            wire::MAX_LINE + 1
        );
        drop(writer);
        // A one-shot collector needs EOF distinct from idle and overflow.
        assert_eq!(
            read_ready(&mut reader, &mut buf).unwrap_err().kind(),
            io::ErrorKind::BrokenPipe
        );
        assert!(kill_on_close_job().is_some());
    }

    #[test]
    fn one_literal_remote_command() {
        let source = "# ignored\r\nPROBE = r\"\"\"/bin/sh -c 'a\r\nb'\"\"\"\n";
        assert_eq!(probe(source).as_deref(), Some("/bin/sh -c 'a\nb'"));
        assert!(probe("PROBE = r\"\"\"truncated").is_none());
        assert!(probe(&source.repeat(2)).is_none());
        let cmd = probe(PROBE_SOURCE).unwrap();
        assert!(cmd.contains("VP1") && !cmd.contains('\r'));
    }

    #[test]
    fn strict_noninteractive_manual_key_preserves_frozen_route() {
        let mut t = Target::parse("test@127.0.0.1:2222", 0, "").unwrap();
        t.manual_options = [
            "-o",
            "HostKeyAlias=local-pin",
            "-o",
            "UserKnownHostsFile=\"D:/test hosts\"",
            "-i",
            "D:/synthetic key",
        ]
        .map(str::to_owned)
        .to_vec();
        let (mut args, _) = t.config().unwrap();
        restrict(&mut args, false).unwrap();
        for required in [
            "-T",
            "StrictHostKeyChecking=yes",
            "UpdateHostKeys=no",
            "GlobalKnownHostsFile=none",
            "CheckHostIP=no",
            "BatchMode=yes",
            "ClearAllForwardings=yes",
            "PermitLocalCommand=no",
            "ConnectionAttempts=1",
            "KbdInteractiveAuthentication=no",
        ] {
            assert!(args.iter().any(|a| a == required), "missing {required}");
        }
        assert!(args
            .windows(t.manual_options.len())
            .any(|a| a == t.manual_options));
        assert!(!args
            .iter()
            .any(|a| matches!(a.as_str(), "-tt" | "StrictHostKeyChecking=ask")));
        assert_eq!(
            &args[args.len() - 6..],
            ["-p", "2222", "-l", "test", "--", "127.0.0.1"]
        );
    }
}
