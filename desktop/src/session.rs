use alacritty_terminal::{
    event::{Event, EventListener, WindowSize},
    event_loop::{EventLoop, EventLoopSender, Msg, State},
    grid::{Dimensions, Scroll},
    index::{Column, Line, Point, Side},
    selection::{Selection, SelectionType},
    sync::FairMutex,
    term::{cell::Flags, color::Colors, Config, TermMode},
    tty,
    vte::ansi::{Color, CursorShape, Rgb},
    Term,
};
use std::path::{Path, PathBuf};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, Mutex, OnceLock,
};
use std::thread::JoinHandle;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct Cell {
    pub ch: u32,
    pub fg: u32,
    pub bg: u32,
    pub flags: u32,
}

use crate::palette::{dim, palette, terminal_fill};
fn rgb(color: Color, colors: &Colors) -> u32 {
    let value = match color {
        Color::Spec(rgb) => rgb,
        other => {
            let i = match other {
                Color::Indexed(i) => i as usize,
                Color::Named(n) => n as usize,
                _ => unreachable!(),
            };
            let Some(rgb) = colors[i] else {
                return palette(i);
            };
            rgb
        }
    };
    u32::from_be_bytes([0, value.r, value.g, value.b])
}

#[derive(Clone, Copy)]
struct Size(WindowSize);
impl Size {
    fn new(cols: usize, rows: usize) -> Self {
        Self(WindowSize {
            num_cols: cols.clamp(2, i16::MAX as usize) as u16,
            num_lines: rows.clamp(1, i16::MAX as usize) as u16,
            cell_width: 1,
            cell_height: 1,
        })
    }
}
impl Dimensions for Size {
    fn columns(&self) -> usize {
        self.0.num_cols as usize
    }
    fn screen_lines(&self) -> usize {
        self.0.num_lines as usize
    }
    fn total_lines(&self) -> usize {
        self.screen_lines()
    }
}

// Parser callbacks can run with the terminal locked. Never re-lock it here.
struct Events {
    wake: fn(),
    done: AtomicBool,
    tx: OnceLock<EventLoopSender>,
    size: Mutex<WindowSize>,
}
#[derive(Clone)]
struct Listener(Arc<Events>);
impl EventListener for Listener {
    fn send_event(&self, event: Event) {
        let reply = match event {
            Event::PtyWrite(s) => s,
            Event::TextAreaSizeRequest(format) => format(*self.0.size.lock().unwrap()),
            Event::ColorRequest(i, format) => {
                let [_, r, g, b] = palette(i).to_be_bytes();
                format(Rgb { r, g, b })
            }
            Event::Exit => {
                self.0.done.store(true, Ordering::Release);
                (self.0.wake)();
                return;
            }
            Event::Wakeup => {
                (self.0.wake)();
                return;
            }
            _ => return,
        };
        if let Some(tx) = self.0.tx.get() {
            let _ = tx.send(Msg::Input(reply.into_bytes().into()));
        }
    }
}

type Worker = JoinHandle<(EventLoop<tty::Pty, Listener>, State)>;
pub struct Session {
    term: Arc<FairMutex<Term<Listener>>>,
    events: Arc<Events>,
    tx: EventLoopSender,
    worker: Option<Worker>,
    shell: String,
    pid: Option<u32>,
    submitted: bool,
    remote: Option<crate::ssh::Target>,
}
impl Session {
    pub fn new(shell: &str, cols: usize, rows: usize, wake: fn()) -> Result<Self, String> {
        Self::start(shell, cols, rows, wake, None, None)
    }
    pub fn remote(
        t: crate::ssh::Target,
        cols: usize,
        rows: usize,
        wake: fn(),
    ) -> Result<Self, String> {
        Self::start(
            &crate::ssh::Target::program().to_string_lossy(),
            cols,
            rows,
            wake,
            None,
            Some(t),
        )
    }
    fn start(
        shell: &str,
        cols: usize,
        rows: usize,
        wake: fn(),
        cwd: Option<PathBuf>,
        remote: Option<crate::ssh::Target>,
    ) -> Result<Self, String> {
        let path = Path::new(shell);
        if !path.is_absolute() || !path.is_file() || shell.contains('\0') {
            return Err(format!("Invalid shell: {shell}"));
        }
        #[cfg(windows)]
        let (program, args) = {
            // The Windows backend appends the program verbatim before escaping arguments.
            let name = path
                .file_name()
                .unwrap()
                .to_string_lossy()
                .to_ascii_lowercase();
            let args = match name.as_str() {
                "pwsh.exe" | "powershell.exe" => vec!["-NoLogo".into(), "-NoProfile".into()],
                "cmd.exe" => vec!["/D".into()],
                _ => vec![],
            };
            (format!("\"{shell}\""), args)
        };
        #[cfg(unix)]
        let (program, args) = (shell.to_owned(), Vec::new());
        let (args, env) = if let Some(t) = &remote {
            t.config()?
        } else {
            (args, Default::default())
        };
        let mut opts = tty::Options {
            env,
            shell: Some(tty::Shell::new(program, args)),
            working_directory: cwd,
            drain_on_exit: true,
            ..Default::default()
        };
        #[cfg(windows)]
        {
            opts.escape_args = true;
        }
        #[cfg(unix)]
        {
            opts.env.insert("TERM".into(), "xterm-256color".into());
            opts.env.insert("COLORTERM".into(), "truecolor".into());
        }
        let size = Size::new(cols, rows);
        let pty = tty::new(&opts, size.0, 0).map_err(|e| format!("{shell}: {e}"))?;
        let pid = pty.child_watcher().pid().map(|id| id.get());
        let events = Arc::new(Events {
            wake,
            done: AtomicBool::new(false),
            tx: OnceLock::new(),
            size: Mutex::new(size.0),
        });
        let listener = Listener(events.clone());
        let term = Arc::new(FairMutex::new(Term::new(
            Config::default(),
            &size,
            listener.clone(),
        )));
        let io = EventLoop::new(term.clone(), listener, pty, opts.drain_on_exit, false)
            .map_err(|e| e.to_string())?;
        let tx = io.channel();
        let _ = events.tx.set(tx.clone());
        let worker = Some(io.spawn());
        Ok(Self {
            term,
            events,
            tx,
            worker,
            pid,
            shell: shell.to_owned(),
            submitted: false,
            remote,
        })
    }
    pub fn input(&mut self, data: &[u8]) {
        if data.is_empty() || self.exited() {
            return;
        }
        let mut t = self.term.lock();
        self.submitted |= data.contains(&b'\r') || data.contains(&b'\n');
        let changed = t.selection.take().is_some() || t.grid().display_offset() != 0;
        if t.grid().display_offset() != 0 {
            t.scroll_display(Scroll::Bottom);
        }
        drop(t);
        let _ = self.tx.send(Msg::Input(data.to_vec().into()));
        if changed {
            (self.events.wake)();
        }
    }
    pub fn paste(&mut self, text: &str) {
        if text.is_empty() {
            return;
        }
        let bracketed = self.term.lock().mode().contains(TermMode::BRACKETED_PASTE);
        let data = if bracketed {
            format!("\x1b[200~{}\x1b[201~", text.replace(['\x1b', '\x03'], ""))
        } else {
            text.replace("\r\n", "\r").replace('\n', "\r")
        };
        self.input(data.as_bytes());
    }
    pub fn resize(&mut self, cols: usize, rows: usize) {
        let size = Size::new(cols, rows);
        let mut t = self.term.lock();
        if t.columns() == size.columns() && t.screen_lines() == size.screen_lines() {
            return;
        }
        *self.events.size.lock().unwrap() = size.0;
        t.resize(size);
        let _ = self.tx.send(Msg::Resize(size.0));
        drop(t);
        (self.events.wake)();
    }
    pub fn scroll(&mut self, lines: i32) {
        self.term
            .lock()
            .scroll_display(Scroll::Delta(lines.clamp(-i32::MAX / 2, i32::MAX / 2)));
        (self.events.wake)();
    }
    pub fn select(&mut self, x: usize, y: usize, extend: bool) {
        let mut t = self.term.lock();
        let p = Point::new(
            Line(y.min(t.screen_lines() - 1) as i32 - t.grid().display_offset() as i32),
            Column(x.min(t.columns() - 1)),
        );
        if !extend {
            t.selection = None;
        }
        let selection = t
            .selection
            .get_or_insert_with(|| Selection::new(SelectionType::Simple, p, Side::Left));
        selection.update(p, Side::Right);
        selection.include_all();
        drop(t);
        (self.events.wake)();
    }
    pub fn selected(&self) -> Option<String> {
        self.term.lock().selection_to_string()
    }
    pub fn clear_selection(&mut self) {
        self.term.lock().selection = None;
        (self.events.wake)();
    }
    pub fn snapshot(&self) -> Vec<Cell> {
        let t = self.term.lock();
        let mut cells = Vec::with_capacity(t.columns() * t.screen_lines());
        let view = t.renderable_content();
        for item in view.display_iter {
            let c = item.cell;
            let mut fg = rgb(c.fg, view.colors);
            let mut bg = rgb(c.bg, view.colors);
            if c.flags.contains(Flags::DIM) {
                fg = dim(fg);
            }
            if c.flags.contains(Flags::INVERSE) {
                std::mem::swap(&mut fg, &mut bg);
            }
            // Blue text and blue fills need different contrast. Keep explicit
            // RGB values, custom palettes and non-blue ANSI backgrounds intact.
            let fill = if c.flags.contains(Flags::INVERSE) {
                c.fg
            } else {
                c.bg
            };
            let index = match fill {
                Color::Named(n) => n as usize,
                Color::Indexed(i) => i as usize,
                Color::Spec(_) => usize::MAX,
            };
            if index < 16 && view.colors[index].is_none() {
                (fg, bg) = terminal_fill(index, fg, bg);
            }
            let cursor =
                view.cursor.shape != CursorShape::Hidden && view.cursor.point == item.point;
            let selected = view
                .selection
                .as_ref()
                .is_some_and(|s| s.contains(item.point));
            let flags = cursor as u32
                | (selected as u32) << 1
                | (c.flags.contains(Flags::BOLD) as u32) << 2
                | (c.flags.intersects(Flags::ALL_UNDERLINES) as u32) << 3;
            let ch = if c.flags.intersects(
                Flags::HIDDEN | Flags::WIDE_CHAR_SPACER | Flags::LEADING_WIDE_CHAR_SPACER,
            ) {
                ' '
            } else {
                c.c
            };
            cells.push(Cell {
                ch: ch as u32,
                fg,
                bg,
                flags,
            });
        }
        cells
    }
    // Только текущая логическая строка, не история и не заголовок окна.
    fn prompt(&self) -> Option<String> {
        let t = self.term.lock();
        if t.mode().contains(TermMode::ALT_SCREEN) {
            return None;
        }
        let grid = t.grid();
        let pos = grid.cursor.point;
        let mut first = pos.line.0;
        while first > -(grid.history_size() as i32)
            && grid[Line(first - 1)][Column(t.columns() - 1)]
                .flags
                .contains(Flags::WRAPLINE)
        {
            first -= 1;
            if (pos.line.0 - first) as usize * t.columns() > 4096 {
                return None;
            }
        }
        let mut line = String::new();
        for row in first..=pos.line.0 {
            let end = if row == pos.line.0 {
                pos.column.0
            } else {
                t.columns()
            };
            for i in 0..end {
                let c = &grid[Line(row)][Column(i)];
                if c.flags.contains(Flags::HIDDEN) {
                    return None;
                }
                if !c
                    .flags
                    .intersects(Flags::WIDE_CHAR_SPACER | Flags::LEADING_WIDE_CHAR_SPACER)
                {
                    line.push(c.c);
                    if let Some(extra) = c.zerowidth() {
                        line.extend(extra);
                    }
                }
                if c.c == '>' {
                    return Some(line);
                }
            }
        }
        None
    }
    fn cmd(&self) -> bool {
        self.shell.to_ascii_lowercase().ends_with("cmd.exe")
    }
    fn directory(&self) -> Option<PathBuf> {
        if self.exited() || has_child(self.pid)? {
            return None;
        }
        let line = self.prompt()?;
        local_dir(prompt_path(&line, self.cmd())?)
    }
    pub fn local_pid(&self) -> Option<u32> {
        if self.exited() || self.remote.is_some() {
            None
        } else {
            self.pid
        }
    }
    pub fn app_cursor(&self) -> bool {
        self.term.lock().mode().contains(TermMode::APP_CURSOR)
    }
    pub fn live_pid(&self) -> Option<u32> {
        if self.exited() {
            None
        } else {
            self.pid
        }
    }
    pub fn transfer_target(&self) -> Option<crate::ssh::Target> {
        if self.exited() {
            return None;
        }
        self.remote.clone()
    }
    pub fn duplicate(&self, cols: usize, rows: usize, wake: fn()) -> Result<Self, String> {
        if let Some(t) = self.remote.clone() {
            return Self::remote(t, cols, rows, wake);
        }
        let home = || {
            std::env::var("USERPROFILE")
                .ok()
                .and_then(|v| local_dir(&v))
                .or_else(|| local_dir(&self.shell[..3]))
        };
        let launch = |dir| Self::start(&self.shell, cols, rows, wake, Some(dir), None);
        if let Some(dir) = self.directory() {
            if let Ok(session) = launch(dir) {
                return Ok(session);
            }
        }
        launch(home().ok_or("No local fallback directory")?)
    }
    pub fn busy(&self) -> bool {
        if self.exited() {
            return false;
        }
        if self.remote.is_some() {
            return true;
        }
        if has_child(self.pid) == Some(true) {
            return true;
        }
        self.submitted
            && !self.prompt().is_some_and(|line| {
                if self.cmd() {
                    prompt_path(&line, true).is_some()
                } else {
                    line.starts_with("PS ")
                }
            })
    }
    pub fn exited(&self) -> bool {
        self.events.done.load(Ordering::Acquire)
            || self.worker.as_ref().is_none_or(JoinHandle::is_finished)
    }
}
#[repr(C)]
struct ProcessEntry {
    size: u32,
    usage: u32,
    pid: u32,
    heap: usize,
    module: u32,
    threads: u32,
    parent: u32,
    priority: i32,
    flags: u32,
    exe: [u16; 260],
}
#[link(name = "kernel32")]
extern "system" {
    fn CreateToolhelp32Snapshot(flags: u32, pid: u32) -> isize;
    fn Process32FirstW(handle: isize, entry: *mut ProcessEntry) -> i32;
    fn Process32NextW(handle: isize, entry: *mut ProcessEntry) -> i32;
    fn CloseHandle(handle: isize) -> i32;
    fn GetDriveTypeW(root: *const u16) -> u32;
}
fn has_child(pid: Option<u32>) -> Option<bool> {
    let pid = pid?;
    unsafe {
        let snapshot = CreateToolhelp32Snapshot(2, 0); // TH32CS_SNAPPROCESS
        if snapshot == -1 {
            return None;
        }
        let mut entry: ProcessEntry = std::mem::zeroed();
        entry.size = std::mem::size_of::<ProcessEntry>() as u32;
        let mut ok = Process32FirstW(snapshot, &mut entry);
        let mut result = None;
        while ok != 0 {
            if entry.parent == pid {
                result = Some(true);
                break;
            }
            if entry.pid == pid {
                result = Some(false);
            }
            ok = Process32NextW(snapshot, &mut entry);
        }
        CloseHandle(snapshot);
        result
    }
}

// Не переходим по junction/symlink даже для проверки существования конечного пути.
fn local_dir(path: &str) -> Option<PathBuf> {
    use std::os::windows::fs::MetadataExt;
    if !local_syntax(path) {
        return None;
    }
    let root: Vec<_> = path[..3].encode_utf16().chain([0]).collect();
    if unsafe { GetDriveTypeW(root.as_ptr()) } != 3 {
        return None;
    }
    let mut dir = PathBuf::from(&path[..3]);
    for component in path[3..].split('\\').filter(|s| !s.is_empty()) {
        dir.push(component);
        let meta = dir.symlink_metadata().ok()?;
        if !meta.is_dir() || meta.file_attributes() & 0x400 != 0 {
            return None;
        }
    }
    Some(dir)
}

fn prompt_path(line: &str, cmd: bool) -> Option<&str> {
    let body = if cmd { line } else { line.strip_prefix("PS ")? };
    let (path, _) = body.split_once('>')?;
    local_syntax(path).then_some(path)
}

fn local_syntax(path: &str) -> bool {
    let bytes = path.as_bytes();
    bytes.first().is_some_and(u8::is_ascii_alphabetic)
        && bytes.get(1..3) == Some(b":\\")
        && path.encode_utf16().count() < 260
        && !path[3..].contains([':', '/', '*', '?', '"', '<', '>', '|'])
        && !path.chars().any(char::is_control)
        && (path.len() == 3
            || path[3..]
                .split('\\')
                .all(|part| !part.is_empty() && !part.ends_with(['.', ' '])))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cmd_idle_and_pause() {
        let cmd = std::path::PathBuf::from(std::env::var_os("SystemRoot").unwrap())
            .join(r"System32\cmd.exe");
        let mut tab = Session::new(&cmd.to_string_lossy(), 120, 25, || {}).unwrap();
        let wait = |check: &dyn Fn() -> bool| {
            for _ in 0..100 {
                std::thread::sleep(std::time::Duration::from_millis(40));
                if check() {
                    return;
                }
            }
            panic!("timeout");
        };
        wait(&|| tab.directory().is_some());
        assert!(!tab.busy());
        tab.input(b"pause\r");
        wait(&|| tab.busy() && tab.directory().is_none());
        tab.input(b" ");
        wait(&|| !tab.busy());
    }

    #[test]
    fn local_prompt_only() {
        assert_eq!(
            prompt_path(r"PS C:\Users\A B> ", false),
            Some(r"C:\Users\A B")
        );
        assert_eq!(prompt_path(r"D:\>echo", true), Some(r"D:\"));
        for bad in [
            r"PS \\server\share> ",
            r"PS C:foo> ",
            r"PS C:\..\foo> ",
            r"PS C:\file:stream> ",
            r"other PS C:\> ",
        ] {
            assert_eq!(prompt_path(bad, false), None);
        }
    }
}

impl Drop for Session {
    fn drop(&mut self) {
        let _ = self.tx.send(Msg::Shutdown);
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}
