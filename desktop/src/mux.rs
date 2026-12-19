//! Explicit tmux operations, independent of PTY input and the SFTP channel.
#[path = "mux_wire.rs"]
mod wire;
use super::{askpass_path, interactive, wide, Target};
use crate::{Session, Tab};
use std::{
    io::{Read, Write},
    os::windows::{
        io::{AsRawHandle, FromRawHandle, OwnedHandle, RawHandle},
        process::CommandExt,
    },
    process::{Command, Stdio},
    ptr,
    sync::{
        atomic::{AtomicBool, Ordering},
        mpsc, Arc,
    },
    thread,
    time::{Duration, Instant},
};
extern "system" {
    fn OpenProcess(access: u32, inherit: i32, pid: u32) -> RawHandle;
    fn WaitForSingleObject(handle: RawHandle, timeout: u32) -> u32;
    fn FileTimeToSystemTime(ft: *const u64, st: *mut u16) -> i32;
    fn SystemTimeToTzSpecificLocalTime(tz: *const u8, utc: *const u16, local: *mut u16) -> i32;
}
fn local_time(seconds: u64) -> String {
    let ft = (seconds + 11644473600) * 10_000_000;
    let (mut utc, mut t) = ([0u16; 8], [0u16; 8]);
    unsafe {
        if FileTimeToSystemTime(&ft, utc.as_mut_ptr()) == 0
            || SystemTimeToTzSpecificLocalTime(ptr::null(), utc.as_ptr(), t.as_mut_ptr()) == 0
        {
            return "—".into();
        }
    }
    format!("{:02}.{:02}.{} {:02}:{:02}", t[3], t[1], t[0], t[4], t[5])
}
fn w(s: &str) -> Vec<u16> {
    s.encode_utf16().chain([0]).collect()
}
struct Origin {
    handle: OwnedHandle,
    closed: AtomicBool,
}
impl Origin {
    fn live(&self) -> bool {
        !self.closed.load(Ordering::Acquire)
            && unsafe { WaitForSingleObject(self.handle.as_raw_handle(), 0) == 258 }
    }
}
struct Context {
    target: Target,
    host: Vec<u16>,
    origin: Arc<Origin>,
    pending: Option<mpsc::Receiver<wire::Reply>>,
    rows: Vec<wire::Row>,
    fields: Vec<[Vec<u16>; 4]>,
    created: Option<usize>,
    status: i32,
}
impl Context {
    fn index(&self, i: i32) -> Option<usize> {
        if self.status < 0 {
            return None;
        }
        if i == -1 {
            self.created
        } else {
            usize::try_from(i).ok().filter(|n| *n < self.rows.len())
        }
    }
}
#[no_mangle]
unsafe extern "C" fn vp_mux_open(source: *const Tab) -> *mut Context {
    let Some(tab) = source.as_ref() else {
        return ptr::null_mut();
    };
    let (target, handle) = if let Some(t) = tab.pty.transfer_target() {
        let Some(pid) = tab.pty.live_pid() else {
            return ptr::null_mut();
        };
        let h = OpenProcess(0x00101000, 0, pid);
        if h.is_null() {
            return ptr::null_mut();
        }
        (t, OwnedHandle::from_raw_handle(h))
    } else if let Some((mut t, opts, _, h)) = interactive(source) {
        t.manual_options = opts;
        (t, h)
    } else {
        return ptr::null_mut();
    };
    let origin = Arc::new(Origin {
        handle,
        closed: AtomicBool::new(false),
    });
    if !origin.live() {
        return ptr::null_mut();
    }
    Box::into_raw(Box::new(Context {
        host: w(&target.endpoint()),
        target,
        origin,
        pending: None,
        rows: Vec::new(),
        fields: Vec::new(),
        created: None,
        status: -2,
    }))
}
#[no_mangle]
unsafe extern "C" fn vp_mux_free(ctx: *mut Context) {
    if !ctx.is_null() {
        let cx = Box::from_raw(ctx);
        cx.origin.closed.store(true, Ordering::Release)
    }
}
#[no_mangle]
unsafe extern "C" fn vp_mux_host(ctx: *const Context) -> *const u16 {
    ctx.as_ref().map_or(EMPTY.as_ptr(), |cx| cx.host.as_ptr())
}

// A fresh, pinned connection only on a user action. No shell expansion by
// Windows, no command contents in the local process arguments, no retries.
fn run(t: Target, origin: Arc<Origin>, action: i32, body: String) -> wire::Reply {
    let (mut args, mut vars) = t.config().map_err(|_| -2)?;
    let tty = args.iter_mut().find(|s| s.as_str() == "-tt").ok_or(-2)?;
    *tty = "-T".into();
    args.splice(0..0, ["-o".into(), "StrictHostKeyChecking=yes".into()]);
    if matches!(t.auth, 0 | 2) {
        vars.insert("SSH_ASKPASS_REQUIRE".into(), "force".into());
        vars.insert("SSH_ASKPASS".into(), askpass_path().ok_or(-2)?);
        vars.insert("VULPORYN_ASK".into(), t.endpoint());
    }
    let exe = Target::program();
    if !origin.live() || !exe.is_absolute() {
        return Err(-2);
    }
    let mut child = Command::new(exe)
        .args(args)
        .arg("sh -s")
        .envs(vars)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .creation_flags(0x08000000)
        .spawn()
        .map_err(|_| -2)?;
    let deadline = Instant::now() + Duration::from_secs(90);
    let result = (|| {
        let mut stdin = child.stdin.take().ok_or(-2)?;
        let stdout = child.stdout.take().ok_or(-2)?;
        let owner = origin.clone();
        let writer = thread::Builder::new()
            .spawn(move || {
                let script = format!("{}{body}{}", wire::PREFIX, wire::LIST);
                owner.live() && stdin.write_all(script.as_bytes()).is_ok()
            })
            .map_err(|_| -2)?;
        let reader = thread::Builder::new()
            .spawn(move || {
                let mut out = String::new();
                stdout.take(262145).read_to_string(&mut out).ok()?;
                (out.len() <= 262144).then_some(out)
            })
            .map_err(|_| -2)?;
        let code = loop {
            if !origin.live() || Instant::now() > deadline {
                return Err(-2);
            }
            if let Some(status) = child.try_wait().map_err(|_| -2)? {
                break status.code().unwrap_or(-1);
            }
            thread::sleep(Duration::from_millis(40));
        };
        if !writer.join().unwrap_or(false) {
            return Err(-2);
        }
        let out = reader.join().ok().flatten().ok_or(-2)?;
        wire::decode(action, code, &out)
    })();
    if result.is_err() {
        let _ = child.kill();
        let _ = child.wait();
    }
    result
}
#[no_mangle]
unsafe extern "C" fn vp_mux_begin(
    ctx: *mut Context,
    action: i32,
    idx: i32,
    name: *const u16,
    command: *const u16,
) -> bool {
    let Some(cx) = ctx.as_mut() else { return false };
    if cx.pending.is_some() || !cx.origin.live() {
        return false;
    }
    let body = match action {
        0 => String::new(),
        1 => {
            let Some(name) = wide(name) else { return false };
            let cmd = if command.is_null() {
                String::new()
            } else if let Some(s) = wide(command) {
                s
            } else {
                return false;
            };
            let Ok(script) = wire::create(&name, &cmd) else {
                return false;
            };
            script
        }
        2 if idx >= 0 => {
            let Some(n) = cx.index(idx) else { return false };
            cx.rows[n].kill()
        }
        _ => return false,
    };
    let origin = cx.origin.clone();
    let target = cx.target.clone();
    let (tx, rx) = mpsc::channel();
    if thread::Builder::new()
        .spawn(move || {
            let _ = tx.send(run(target, origin, action, body));
        })
        .is_err()
    {
        return false;
    }
    cx.pending = Some(rx);
    cx.status = -1;
    cx.created = None;
    cx.rows.clear();
    cx.fields.clear();
    true
}
#[no_mangle]
unsafe extern "C" fn vp_mux_poll(ctx: *mut Context) -> i32 {
    let Some(cx) = ctx.as_mut() else { return -2 };
    let Some(rx) = &cx.pending else {
        return cx.status;
    };
    let reply = match rx.try_recv() {
        Ok(r) => r,
        Err(mpsc::TryRecvError::Empty) => return -1,
        Err(_) => Err(-2),
    };
    cx.pending = None;
    cx.status = match reply {
        Err(code) => code,
        Ok((rows, created)) => {
            cx.created = created;
            cx.fields = rows
                .iter()
                .map(|r| {
                    [
                        w(&r.name),
                        w(&r.path),
                        w(&local_time(r.created)),
                        w(&r.clients.to_string()),
                    ]
                })
                .collect();
            cx.rows = rows;
            cx.rows.len() as i32
        }
    };
    cx.status
}
static EMPTY: [u16; 1] = [0];
#[no_mangle]
unsafe extern "C" fn vp_mux_field(ctx: *const Context, index: i32, field: i32) -> *const u16 {
    ctx.as_ref()
        .and_then(|cx| cx.fields.get(cx.index(index)?)?.get(field as usize))
        .map_or(EMPTY.as_ptr(), |s| s.as_ptr())
}
#[no_mangle]
unsafe extern "C" fn vp_mux_join(
    ctx: *const Context,
    index: i32,
    cols: i32,
    rows: i32,
) -> *mut Tab {
    let Some(cx) = ctx.as_ref() else {
        return ptr::null_mut();
    };
    let Some(i) = cx.index(index) else {
        return ptr::null_mut();
    };
    if !cx.origin.live() || cols < 1 || rows < 1 {
        return ptr::null_mut();
    }
    let mut t = cx.target.clone();
    t.attach_once = Some(cx.rows[i].join());
    crate::make_tab(Session::remote(
        t,
        cols as usize,
        rows as usize,
        crate::notify,
    ))
}
