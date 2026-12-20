//! Per-dialog, explicitly approved history snapshot. No terminal I/O.
#[path = "bash_wire.rs"]
mod wire;
use super::{freeze, spawn_pinned, Target, WaitForSingleObject};
use crate::{session::popular_commands, Tab};
use std::{
    io::{self, Read},
    os::windows::io::{AsRawHandle, OwnedHandle},
    process::Stdio,
    ptr,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    thread,
    time::{Duration, Instant},
};

const PROBE_SOURCE: &str = include_str!("../../linux/desktop/vp_history_probe.py");
const TIMEOUT: Duration = Duration::from_secs(30);
static EMPTY: [u16; 1] = [0];

// No growing buffers containing history and no decoded copy of rejected lines.
// Wipe the owned byte and UTF-16 buffers on every exit, including cancellation.
fn wipe<T: Default + Copy>(buf: &mut Vec<T>) {
    // Keep borrowed raw pointers valid: never resize or make a mutable slice.
    let data = buf.as_mut_ptr();
    for i in 0..buf.len() {
        unsafe { ptr::write_volatile(data.add(i), T::default()) };
    }
}

struct Frame(Vec<u8>);
impl Drop for Frame {
    fn drop(&mut self) {
        wipe(&mut self.0);
    }
}

#[derive(Default)]
struct Rows {
    recent: Vec<Vec<u16>>,
    ranked: Vec<usize>,
    history_only: Vec<usize>,
    popular_only: Vec<usize>,
}
impl Rows {
    fn from_frame(frame: &[u8], active: impl Fn() -> bool) -> Option<Self> {
        let commands = wire::ranked(frame)?;
        let mut rows = Self::default();
        let popular = popular_commands();
        let mut duplicate = vec![false; popular.len()];
        for &(line, _) in &commands {
            if !active() {
                return None;
            }
            let mut wide = Vec::with_capacity(line.len() + 1);
            wide.extend(line.encode_utf16());
            wide.push(0);
            if let Some(i) = popular.iter().position(|&s| s == wide.as_slice()) {
                duplicate[i] = true;
            }
            rows.recent.push(wide);
        }
        // Store only indexes: no second copy of history text for sorting,
        // changing source priority or opening the detailed view.
        rows.ranked = (0..commands.len()).collect();
        rows.ranked
            .sort_by_key(|&i| std::cmp::Reverse(commands[i].1));
        rows.history_only = rows
            .ranked
            .iter()
            .copied()
            .filter(|&i| !popular.contains(&rows.recent[i].as_slice()))
            .collect();
        rows.popular_only = (0..popular.len()).filter(|&i| !duplicate[i]).collect();
        active().then_some(rows)
    }

    fn clear(&mut self) {
        for row in &mut self.recent {
            wipe(row);
        }
    }
}
impl Drop for Rows {
    fn drop(&mut self) {
        self.clear();
    }
}

// Neither EOF alone nor an exit status alone is sufficient. Drain all queued
// bytes after exit and reject overflow rather than returning a truncated frame.
fn receive(
    pipe: &mut (impl Read + AsRawHandle),
    mut exited: impl FnMut() -> io::Result<Option<bool>>,
    active: impl Fn() -> bool,
) -> Option<Rows> {
    let mut frame = Frame(vec![0; wire::MAX_STDOUT]);
    let mut used = 0;
    while active() {
        let status = exited().ok()?;
        if status == Some(false) {
            return None;
        }
        match super::read_ready(pipe, &mut frame.0[used..]) {
            Ok(0) => (),
            Ok(n) => {
                used += n;
                continue;
            }
            Err(e) if e.kind() == io::ErrorKind::BrokenPipe => {
                if status == Some(true) {
                    return Rows::from_frame(&frame.0[..used], active);
                }
            }
            Err(_) => return None,
        }
        thread::park_timeout(Duration::from_millis(15));
    }
    None
}

// Only the frozen process handle and the cancellation bit cross threads.
// A live handle binds the request to its source; authentication and strict
// host-key checking are enforced by the separate SSH exec, never PTY text.
struct Origin {
    source: OwnedHandle,
    closed: AtomicBool,
}
impl Origin {
    fn source_live(&self) -> bool {
        unsafe { WaitForSingleObject(self.source.as_raw_handle(), 0) == 258 }
    }
    fn live(&self) -> bool {
        !self.closed.load(Ordering::Acquire) && self.source_live()
    }
}

fn load(target: Target, origin: &Origin, deadline: Instant) -> Option<Rows> {
    let active = || Instant::now() < deadline && origin.live();
    let (mut child, _job) = spawn_pinned(target, PROBE_SOURCE, Stdio::null(), active)?;
    let mut pipe = child.stdout.take()?;
    receive(
        &mut pipe,
        || child.try_wait().map(|status| status.map(|s| s.success())),
        active,
    )
}

// Single UI-thread owner. The worker does not borrow a Tab, the dialog or
// the returned UTF-16 buffers. Its private job dies on every return path.
struct Context {
    host: Vec<u16>,
    origin: Arc<Origin>,
    target: Option<Target>,
    worker: Option<(thread::JoinHandle<Option<Rows>>, Instant)>,
    rows: Option<Rows>,
}
impl Context {
    fn prepare(target: Target, source: OwnedHandle) -> *mut Self {
        let origin = Arc::new(Origin {
            source,
            closed: AtomicBool::new(false),
        });
        if !origin.live() {
            return ptr::null_mut();
        }
        Box::into_raw(Box::new(Self {
            host: target.endpoint().encode_utf16().chain([0]).collect(),
            origin,
            target: Some(target),
            worker: None,
            rows: None,
        }))
    }

    fn start_with(
        &mut self,
        request: impl FnOnce(Target, &Origin, Instant) -> Option<Rows> + Send + 'static,
    ) -> bool {
        let Some(target) = self.target.take() else {
            return false;
        };
        if !self.origin.live() {
            return false;
        }
        let origin = self.origin.clone();
        let deadline = Instant::now() + TIMEOUT;
        let worker = thread::Builder::new().spawn(move || request(target, &origin, deadline));
        self.worker = worker.ok().map(|w| (w, deadline));
        self.worker.is_some()
    }

    fn cancel(&mut self) {
        self.origin.closed.store(true, Ordering::Release);
        if let Some((worker, _)) = self.worker.take() {
            worker.thread().unpark();
        }
    }

    fn poll(&mut self) -> i32 {
        if self
            .worker
            .as_ref()
            .is_some_and(|(worker, _)| worker.is_finished())
        {
            self.rows = self
                .worker
                .take()
                .and_then(|(w, _)| w.join().ok().flatten());
        }
        if !self.origin.source_live() {
            self.cancel();
            // Invalidate contents, not pointers borrowed until close by C++.
            if let Some(rows) = &mut self.rows {
                rows.clear();
            }
            return -1;
        }
        if let Some((_, deadline)) = &self.worker {
            if Instant::now() < *deadline {
                return 0;
            }
            self.cancel();
        }
        if self.rows.is_some() {
            1
        } else if self.target.is_some() {
            0
        } else {
            -2
        }
    }

    fn visible(&self) -> Option<&Rows> {
        self.rows.as_ref().filter(|_| self.origin.live())
    }
}

#[no_mangle]
unsafe extern "C" fn vp_bash_prepare(tab: *const Tab) -> *mut Context {
    freeze(tab).map_or(ptr::null_mut(), |(target, source)| {
        Context::prepare(target, source)
    })
}
#[no_mangle]
unsafe extern "C" fn vp_bash_host(ctx: *const Context) -> *const u16 {
    ctx.as_ref().map_or(EMPTY.as_ptr(), |c| c.host.as_ptr())
}
#[no_mangle]
unsafe extern "C" fn vp_bash_start(ctx: *mut Context) -> bool {
    ctx.as_mut().is_some_and(|c| c.start_with(load))
}
#[no_mangle]
unsafe extern "C" fn vp_bash_poll(ctx: *mut Context) -> i32 {
    ctx.as_mut().map_or(-2, Context::poll)
}
#[no_mangle]
unsafe extern "C" fn vp_bash_count(ctx: *const Context) -> i32 {
    ctx.as_ref()
        .and_then(Context::visible)
        .map_or(0, |rows| rows.recent.len() as i32)
}
#[no_mangle]
unsafe extern "C" fn vp_bash_item(ctx: *const Context, index: i32) -> *const u16 {
    ctx.as_ref()
        .and_then(Context::visible)
        .and_then(|rows| rows.recent.get(index as usize))
        .map_or(ptr::null(), |row| row.as_ptr())
}
// Native UI owner only. A null handle is catalog-only. Never substitute
// another source for a stale selection when the SSH process has exited.
struct Hints<'a> {
    popular: &'static [&'static [u16]],
    rows: Option<&'a Rows>,
    popular_first: bool,
}
impl<'a> Hints<'a> {
    fn new(ctx: Option<&'a Context>, flags: i32) -> Option<Self> {
        if flags & !7 != 0 || ctx.is_some_and(|c| !c.origin.source_live()) {
            return None;
        }
        Some(Self {
            popular: if flags & 1 != 0 {
                popular_commands()
            } else {
                &[]
            },
            rows: if flags & 2 != 0 {
                ctx.filter(|c| !c.origin.closed.load(Ordering::Acquire))
                    .and_then(|c| c.rows.as_ref())
            } else {
                None
            },
            popular_first: flags & 4 != 0,
        })
    }
    fn len(&self) -> usize {
        match self.rows {
            None => self.popular.len(),
            Some(r) if self.popular.is_empty() => r.ranked.len(),
            Some(r) => r.ranked.len() + r.popular_only.len(),
        }
    }
    fn item(&self, i: usize) -> Option<(&[u16], bool)> {
        let local = |j| self.popular.get(j).copied().map(|text| (text, false));
        let Some(r) = self.rows else { return local(i) };
        let remote = |j: usize| (r.recent[j].as_slice(), true);
        if self.popular.is_empty() {
            return Some(remote(*r.ranked.get(i)?));
        }
        if self.popular_first {
            local(i).or_else(|| Some(remote(*r.history_only.get(i - self.popular.len())?)))
        } else if i < r.ranked.len() {
            Some(remote(r.ranked[i]))
        } else {
            local(*r.popular_only.get(i - r.ranked.len())?)
        }
    }
}
#[no_mangle]
unsafe extern "C" fn vp_hint_count(ctx: *const Context, flags: i32) -> i32 {
    Hints::new(ctx.as_ref(), flags).map_or(0, |h| h.len() as i32)
}
#[no_mangle]
unsafe extern "C" fn vp_hint_item(
    ctx: *const Context,
    flags: i32,
    index: i32,
    field: i32,
) -> *const u16 {
    static LABELS: std::sync::OnceLock<[Vec<u16>; 2]> = std::sync::OnceLock::new();
    let Some(hints) = Hints::new(ctx.as_ref(), flags) else {
        return ptr::null();
    };
    let Some((text, remote)) = hints.item(index as usize) else {
        return ptr::null();
    };
    match field {
        0 => text.as_ptr(),
        1 => LABELS.get_or_init(|| {
            ["Справочник", "История"].map(|s| s.encode_utf16().chain([0]).collect())
        })[remote as usize]
            .as_ptr(),
        _ => ptr::null(),
    }
}
#[no_mangle]
unsafe extern "C" fn vp_bash_close(ctx: *mut Context) {
    if !ctx.is_null() {
        Box::from_raw(ctx).cancel();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    // A waitable local thread substitutes for the source process. No network,
    // client, profile, key or terminal is involved.
    fn prepared() -> (*mut Context, std::sync::mpsc::Sender<()>) {
        use std::os::windows::io::{FromRawHandle, IntoRawHandle};
        let (stop, wait) = std::sync::mpsc::channel::<()>();
        let thread = thread::spawn(move || {
            let _ = wait.recv();
        });
        let source = unsafe { OwnedHandle::from_raw_handle(thread.into_raw_handle()) };
        let target = Target::parse("test@[::1]:2200", 0, "").unwrap();
        let ctx = Context::prepare(target, source);
        assert!(!ctx.is_null());
        (ctx, stop)
    }

    #[test]
    fn hints_sources_and_duplicate_precedence() {
        let (ctx, stop) = prepared();
        unsafe {
            let popular = vp_hint_count(ptr::null(), 1);
            assert!(popular > 10);
            assert_eq!(vp_hint_count(ctx, 3), popular);
            assert_eq!(vp_hint_count(ctx, 2), 0);
            (*ctx).rows = Rows::from_frame(
                b"VPH1\ngit show\ngit show\ngit status\nls -l /srv/demo\ncat .env\n",
                || true,
            );
            assert_eq!(vp_hint_count(ctx, 0), 0);
            assert_eq!(vp_hint_count(ctx, 1), popular);
            assert_eq!(vp_hint_count(ctx, 2), 3);
            assert_eq!(vp_hint_count(ctx, 3), popular + 1);
            assert_eq!(vp_hint_count(ctx, 7), popular + 1);
            assert_eq!(vp_hint_item(ctx, 3, 0, 0), vp_bash_item(ctx, 2));
            assert_eq!(vp_hint_item(ctx, 3, 1, 0), vp_bash_item(ctx, 0));
            assert_eq!(vp_hint_item(ctx, 7, popular, 0), vp_bash_item(ctx, 0));
            assert_eq!(
                vp_hint_item(ctx, 7, 0, 0),
                vp_hint_item(ptr::null(), 1, 0, 0)
            );
            assert_ne!(vp_hint_item(ctx, 3, 0, 1), vp_hint_item(ctx, 7, 0, 1));
            for i in [-1, popular + 1] {
                assert!(vp_hint_item(ctx, 3, i, 0).is_null());
            }
            assert!(vp_hint_item(ctx, 0, 0, 0).is_null());
            assert!(vp_hint_item(ctx, 3, 0, 2).is_null());
            stop.send(()).unwrap();
            let source = &(*ctx).origin;
            assert_eq!(WaitForSingleObject(source.source.as_raw_handle(), 2000), 0);
            assert_eq!(vp_hint_count(ctx, 3), 0);
            assert!(vp_hint_item(ctx, 3, 0, 0).is_null());
            vp_bash_close(ctx);
        }
    }

    #[test]
    fn lost_source_discards_an_in_flight_response() {
        let (ctx, stop) = prepared();
        let (send, wait) = std::sync::mpsc::channel::<()>();
        unsafe {
            assert!((*ctx).start_with(move |_, _, _| {
                wait.recv_timeout(Duration::from_secs(2)).ok()?;
                Rows::from_frame(b"VPH1\npwd\n", || true)
            }));
            assert_eq!(vp_bash_poll(ctx), 0);
            stop.send(()).unwrap();
            let source = &(*ctx).origin;
            assert_eq!(WaitForSingleObject(source.source.as_raw_handle(), 2000), 0);
            assert_eq!(vp_bash_poll(ctx), -1);
            send.send(()).unwrap();
            assert_eq!(vp_bash_poll(ctx), -1);
            assert_eq!(vp_bash_count(ctx), 0);
            assert!(vp_bash_item(ctx, 0).is_null());
            vp_bash_close(ctx);
        }
    }

    #[test]
    fn timeout_is_terminal_and_close_interrupts_a_pending_request() {
        for timeout in [true, false] {
            let (ctx, _stop) = prepared();
            let (done, wait) = std::sync::mpsc::channel();
            unsafe {
                assert!((*ctx).start_with(move |_, source, _| {
                    thread::park_timeout(Duration::from_secs(5));
                    let _ = done.send(source.live());
                    Some(Rows::default())
                }));
                assert_eq!(vp_bash_poll(ctx), 0);
                if timeout {
                    (*ctx).worker.as_mut().unwrap().1 = Instant::now();
                    assert_eq!(vp_bash_poll(ctx), -2);
                    assert!((*ctx).worker.is_none());
                    assert_eq!(vp_bash_poll(ctx), -2);
                }
                vp_bash_close(ctx);
            }
            assert!(!wait.recv_timeout(Duration::from_secs(2)).unwrap());
        }
    }

    #[test]
    fn null_stale_and_empty_are_distinct() {
        unsafe {
            assert!(vp_bash_prepare(ptr::null()).is_null());
            assert_eq!(*vp_bash_host(ptr::null()), 0);
            assert!(!vp_bash_start(ptr::null_mut()));
            assert_eq!(vp_bash_poll(ptr::null_mut()), -2);
            assert_eq!(vp_bash_count(ptr::null()), 0);
            assert!(vp_bash_item(ptr::null(), 0).is_null());
            vp_bash_close(ptr::null_mut());
            let (ctx, stop) = prepared();
            stop.send(()).unwrap();
            let source = &(*ctx).origin;
            assert_eq!(WaitForSingleObject(source.source.as_raw_handle(), 2000), 0);
            assert!(!(*ctx).start_with(|_, _, _| unreachable!()));
            assert_eq!(vp_bash_poll(ctx), -1);
            vp_bash_close(ctx);
            for ok in [true, false] {
                let (ctx, _stop) = prepared();
                assert!((*ctx).start_with(move |_, _, _| ok.then(Rows::default)));
                let until = Instant::now() + Duration::from_secs(2);
                while vp_bash_poll(ctx) == 0 && Instant::now() < until {
                    thread::yield_now();
                }
                assert_eq!(vp_bash_poll(ctx), if ok { 1 } else { -2 });
                assert_eq!(vp_bash_count(ctx), 0);
                assert!(!(*ctx).start_with(|_, _, _| unreachable!()));
                vp_bash_close(ctx);
            }
        }
    }

    #[test]
    fn consent_is_single_use_and_stale_results_are_wiped_in_place() {
        let (ctx, stop) = prepared();
        unsafe {
            let host = vp_bash_host(ctx);
            assert!("test@[::1]:2200"
                .encode_utf16()
                .chain([0])
                .enumerate()
                .all(|(i, c)| *host.add(i) == c));
            assert_eq!(vp_bash_poll(ctx), 0);
            assert_eq!(vp_bash_count(ctx), 0);
            assert!(vp_bash_item(ctx, 0).is_null());
            assert!((*ctx).start_with(|_, _, _| Rows::from_frame(b"VPH1\npwd\n", || true)));
            assert!(!vp_bash_start(ctx));
            let until = Instant::now() + Duration::from_secs(2);
            while vp_bash_poll(ctx) == 0 && Instant::now() < until {
                thread::yield_now();
            }
            assert_eq!(vp_bash_poll(ctx), 1);
            assert_eq!(vp_bash_count(ctx), 1);
            assert!(vp_bash_item(ctx, -1).is_null());
            assert!(vp_bash_item(ctx, 1).is_null());
            let item = vp_bash_item(ctx, 0);
            assert_eq!(*item, 112);
            assert_eq!(vp_bash_poll(ctx), 1);
            assert_eq!(item, vp_bash_item(ctx, 0));
            stop.send(()).unwrap();
            let source = &(*ctx).origin;
            assert_eq!(
                super::super::WaitForSingleObject(source.source.as_raw_handle(), 2000),
                0
            );
            assert_eq!(vp_bash_count(ctx), 0);
            assert!(vp_bash_item(ctx, 0).is_null());
            assert_eq!(vp_bash_poll(ctx), -1);
            assert_eq!(std::slice::from_raw_parts(item, 4), [0; 4]);
            assert!(!vp_bash_start(ctx));
            vp_bash_close(ctx);
        }
    }

    #[test]
    fn one_fixed_probe_and_complete_bounded_exit_zero_only() {
        let cmd = super::super::probe(PROBE_SOURCE).unwrap();
        assert!(
            cmd.starts_with("/usr/bin/python3 -IBS -c '")
                && cmd.contains("VPH1\\n")
                && !cmd.contains('\r')
        );
        let sample = |size, success| {
            let (mut reader, mut writer) = io::pipe().unwrap();
            let producer = thread::spawn(move || {
                let mut data = b"VPH1\npwd\n".to_vec();
                data.resize(size, b'\n');
                let _ = writer.write_all(&data);
            });
            let deadline = Instant::now() + Duration::from_secs(3);
            let out = receive(
                &mut reader,
                || Ok(Some(success)),
                || Instant::now() < deadline,
            );
            drop(reader);
            producer.join().unwrap();
            out
        };
        assert_eq!(
            sample(65541, true).unwrap().recent,
            [vec![112, 119, 100, 0]]
        );
        assert!(sample(65542, true).is_none());
        assert!(sample(9, false).is_none());
        assert!(sample(5, true).unwrap().recent.is_empty());
        assert!(sample(4, true).is_none());
        let (mut reader, mut writer) = io::pipe().unwrap();
        writer.write_all(b"VPH1\npwd\n").unwrap();
        let deadline = Instant::now() + Duration::from_millis(30);
        assert!(receive(&mut reader, || Ok(None), || Instant::now() < deadline).is_none());
        assert!(Instant::now() >= deadline);
        drop(writer);
        assert!(receive(&mut reader, || Ok(Some(true)), || false).is_none());
    }
}
