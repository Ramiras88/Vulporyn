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
    atomic::{AtomicBool, AtomicU64, Ordering},
    Arc, Mutex, OnceLock,
};
use std::thread::JoinHandle;

// Requires the pinned, project-local ConPTY fix prepared by build.cmd.
#[cfg(windows)]
const _: () = tty::VULPORYN_PTY_V2;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct Cell {
    pub ch: u32,
    pub fg: u32,
    pub bg: u32,
    pub flags: u32,
}

#[path = "completion.rs"]
mod completion;
use completion::Completion;
#[path = "logs.rs"]
mod logs;
#[path = "search.rs"]
mod search;
#[path = "suggest.rs"]
mod suggest;
use crate::palette::{dim, palette, terminal_fill};
pub(crate) use suggest::popular_commands;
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
    ssh_loss: AtomicBool,
    clean_exit: AtomicBool,
    output_revision: AtomicU64,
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
            Event::ChildExit(status) => {
                // Win32 OpenSSH reports a lost channel without remote exit-status
                // as DWORD(-1). Never infer login from age, PTY text or 255:
                // even a slow authentication failure can return 255.
                self.0
                    .ssh_loss
                    .store(status.code() == Some(-1), Ordering::Release);
                // A zero exit from the managed interactive client proves completion.
                // Neither a live process, terminal output nor an auth banner proves login.
                self.0.clean_exit.store(status.success(), Ordering::Release);
                return;
            }
            Event::Exit => {
                self.0.done.store(true, Ordering::Release);
                (self.0.wake)();
                return;
            }
            Event::Wakeup => {
                self.0.output_revision.fetch_add(1, Ordering::Relaxed);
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
    prefix: suggest::Prefix,
    completion: Option<Completion>,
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
    #[cfg(test)]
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
    pub(crate) fn start(
        shell: &str,
        cols: usize,
        rows: usize,
        wake: fn(),
        cwd: Option<PathBuf>,
        remote: Option<crate::ssh::Target>,
    ) -> Result<Self, String> {
        Self::launch(shell, cols, rows, wake, cwd, remote, false)
    }
    pub fn take_clean_login(&self) -> bool {
        self.remote.is_some()
            && self.exited()
            && self.events.clean_exit.swap(false, Ordering::AcqRel)
    }
    pub fn retry_candidate(&self) -> bool {
        self.remote.is_some() && self.exited() && self.events.ssh_loss.load(Ordering::Acquire)
    }
    pub fn retry(&self, cols: usize, rows: usize, wake: fn()) -> Result<Self, String> {
        if !self.retry_candidate() || !self.events.ssh_loss.swap(false, Ordering::AcqRel) {
            return Err("Not an interrupted SSH session".into());
        }
        let target = self.remote.clone().ok_or("No managed SSH target")?;
        Self::launch(
            &crate::ssh::Target::program().to_string_lossy(),
            cols,
            rows,
            wake,
            None,
            Some(target),
            true,
        )
    }
    fn launch(
        shell: &str,
        cols: usize,
        rows: usize,
        wake: fn(),
        cwd: Option<PathBuf>,
        mut remote: Option<crate::ssh::Target>,
        retry: bool,
    ) -> Result<Self, String> {
        let path = Path::new(shell);
        if !path.is_absolute() || !path.is_file() || shell.contains('\0') {
            return Err(format!("Invalid shell: {shell}"));
        }
        #[cfg(windows)]
        let (program, args, signal) = {
            // The Windows backend appends the program verbatim before escaping arguments.
            let name = path
                .file_name()
                .unwrap()
                .to_string_lossy()
                .to_ascii_lowercase();
            let mut signal = None;
            let args = match name.as_str() {
                "pwsh.exe" | "powershell.exe" => {
                    let mut args = vec!["-NoLogo".into(), "-NoProfile".into()];
                    if remote.is_none() {
                        signal = Completion::start(wake);
                        if signal.is_some() {
                            args.extend(Completion::args());
                        }
                    }
                    args
                }
                "cmd.exe" => vec!["/D".into()],
                _ => vec![],
            };
            (format!("\"{shell}\""), args, signal)
        };
        #[cfg(unix)]
        let (program, args) = (shell.to_owned(), Vec::new());
        let (args, env) = if let Some(t) = &mut remote {
            let (mut argv, vars) = t.config()?;
            if retry {
                t.restrict_retry(&mut argv)?;
            }
            // Consume before storing the target: duplicate/reconnect/SFTP must
            // open plain SSH, not re-attach or run a command from a prior tab.
            if let Some(attach) = t.take_attach() {
                argv.splice(0..0, ["-o".into(), "StrictHostKeyChecking=yes".into()]);
                argv.push(attach);
            }
            (argv, vars)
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
            if remote.is_none() {
                if let Some(path) = crate::ssh::shell_path() {
                    opts.env.insert("PATH".into(), path);
                }
            }
        }
        #[cfg(unix)]
        {
            opts.env.insert("TERM".into(), "xterm-256color".into());
            opts.env.insert("COLORTERM".into(), "truecolor".into());
        }
        let completion = signal.map(|(source, name)| {
            opts.env.insert("VP_COMPLETION".into(), name);
            source
        });
        let size = Size::new(cols, rows);
        let pty = tty::new(&opts, size.0, 0).map_err(|e| format!("{shell}: {e}"))?;
        let pid = pty.child_watcher().pid().map(|id| id.get());
        let events = Arc::new(Events {
            wake,
            ssh_loss: AtomicBool::new(false),
            clean_exit: AtomicBool::new(false),
            output_revision: AtomicU64::new(0),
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
            completion,
            prefix: Default::default(),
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
    pub fn take_completion(&self) -> i32 {
        if self.exited() || self.remote.is_some() {
            return 0;
        }
        self.completion.as_ref().map_or(0, Completion::take)
    }
    pub fn fix_layout(&self) -> bool {
        if self.exited() || self.remote.is_some() {
            return false;
        }
        let term = self.term.lock();
        if term.selection.is_some()
            || term.grid().display_offset() != 0
            || term.mode().contains(TermMode::ALT_SCREEN)
            || !self.completion.as_ref().is_some_and(Completion::arm_fix)
        {
            return false;
        }
        self.send_editor_key()
    }
    fn send_editor_key(&self) -> bool {
        // Private Ctrl+Shift+F12 binding. Neither text nor a line terminator.
        self.tx
            .send(Msg::Input(b"\x1b[24;6~".to_vec().into()))
            .is_ok()
    }
    pub fn input(&mut self, data: &[u8]) {
        if data.is_empty() || self.exited() {
            return;
        }
        let mut t = self.term.lock();
        let submit = data.contains(&b'\r') || data.contains(&b'\n');
        if let Some(hook) = &self.completion {
            self.prefix.before_input(hook, data);
        }
        self.submitted |= submit;
        if submit || data.contains(&3) {
            self.prefix = Default::default();
            if let Some(hook) = &self.completion {
                hook.submitted();
            }
        }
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
        self.prefix = Default::default();
    }
    pub fn resize(&mut self, cols: usize, rows: usize) {
        let size = Size::new(cols, rows);
        let mut t = self.term.lock();
        if t.columns() == size.columns() && t.screen_lines() == size.screen_lines() {
            return;
        }
        *self.events.size.lock().unwrap() = size.0;
        // On a fresh CMD screen ConPTY repaints from the top after a split.
        // Bottom-anchored reflow can push the same rows into history first.
        let top_anchored = size.columns() < t.columns()
            && size.screen_lines() == t.screen_lines()
            && self.remote.is_none()
            && self.cmd()
            && !t.mode().contains(TermMode::ALT_SCREEN)
            && t.history_size() == 0;
        t.resize(size);
        if top_anchored && t.history_size() != 0 {
            // Trade only unused rows below the cursor for the newly wrapped
            // rows. Never discard output, deduplicate text or resize the PTY twice.
            let grid = t.grid_mut();
            let height = grid.screen_lines();
            let cursor = grid.cursor.point.line.0.max(grid.saved_cursor.point.line.0);
            let spare = (cursor + 1..height as i32)
                .rev()
                .take(grid.history_size())
                .take_while(|&y| grid[Line(y)].is_clear())
                .count();
            if spare > 0 {
                grid.resize(true, height - spare, size.columns());
                grid.resize(true, height, size.columns());
            }
        }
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
        Self::render(&*self.term.lock(), logs::MODE.load(Ordering::Relaxed))
    }
    fn render<T: EventListener>(t: &Term<T>, mode: u8) -> Vec<Cell> {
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
        logs::paint(t, &mut cells, mode);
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
        if self.remote.is_some() || self.exited() || has_child(self.pid)? {
            return None;
        }
        let line = self.prompt()?;
        local_dir(prompt_path(&line, self.cmd())?)
    }
    pub fn directory_hint(&self, remote: bool) -> Option<String> {
        if !remote {
            return self.directory()?.into_os_string().into_string().ok();
        }
        if self.exited() {
            return None;
        }
        hints::visible(&self.term.lock())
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
mod hints {
    use alacritty_terminal::grid::Dimensions;
    use alacritty_terminal::index::{Column, Line};
    use alacritty_terminal::term::{
        cell::{Cell, Flags},
        TermMode,
    };
    use alacritty_terminal::Term;

    // Display text is only a suggestion. Never resolve '~', replay it or cache it.
    fn path(value: &str) -> Option<String> {
        if matches!(value, "/" | "~") {
            return Some(value.to_owned());
        }
        let tail = value
            .strip_prefix('/')
            .or_else(|| value.strip_prefix("~/"))?;
        if value.len() > 4096
            || value.contains(['\\', ':', '…', '┌', '┐', '─', '\u{fffd}'])
            || value.contains("...")
            // Debug escaping also escapes quotes and combining accents. Keep them
            // literal, but reject control/format characters, including U+034F.
            || value.chars().any(|c| {
                !matches!(c, '\'' | '"' | '\u{0300}'..='\u{034e}' | '\u{0350}'..='\u{036f}')
                    && c.escape_debug().count() != 1
            })
            || tail.split('/').enumerate().any(|(i, part)| {
                i >= 64 || part.len() > 255 || matches!(part, "" | "." | "..") || part.trim() != part
            })
        {
            return None;
        }
        Some(value.to_owned())
    }

    fn prompt(line: &str) -> Option<String> {
        let body = line.strip_suffix(['$', '#'])?;
        let (user, rest) = body.split_once('@')?;
        let (host, dir) = rest.split_once(':')?;
        let name = |s: &str, max| {
            (1..=max).contains(&s.chars().count())
                && s.chars()
                    .all(|c| c.is_alphanumeric() || matches!(c, '_' | '-' | '.'))
        };
        if !name(user, 128) || !name(host, 255) {
            return None;
        }
        path(dir)
    }

    fn text(cells: &[Cell]) -> Option<String> {
        let mut line = String::new();
        for c in cells {
            if c.flags
                .intersects(Flags::HIDDEN | Flags::WRAPLINE | Flags::LEADING_WIDE_CHAR_SPACER)
            {
                return None;
            }
            if c.flags.contains(Flags::WIDE_CHAR_SPACER) {
                continue;
            }
            line.push(c.c);
            // Zero-width sequences are not bounded by the column count.
            for ch in c.zerowidth().unwrap_or_default() {
                line.push(*ch);
                if line.len() > 4096 {
                    return None;
                }
            }
        }
        Some(line)
    }

    fn keybar(cells: &[Cell]) -> bool {
        if cells.iter().find(|c| c.c != ' ').is_none_or(|c| c.c != '1') {
            return false;
        }
        let Some(line) = text(cells) else {
            return false;
        };
        let mut rest = line.trim_start();
        for number in ['1', '2', '3'] {
            let Some(label) = rest.strip_prefix(number) else {
                return false;
            };
            let next = label
                .find(|c: char| c.is_ascii_digit())
                .unwrap_or(label.len());
            if label[..next].trim().is_empty() {
                return false;
            }
            rest = &label[next..];
        }
        true
    }

    fn frame(cells: &[Cell], colors: &super::Colors) -> Option<(String, bool)> {
        let line = text(cells)?;
        let dir = line
            .strip_prefix("┌<─ ")?
            .strip_suffix(".[^]>┐")?
            .trim_end_matches('─')
            .strip_suffix(' ')?;
        if dir.is_empty() || dir.contains(['┌', '┐']) {
            return None;
        }
        // MC highlights exactly " path ". Compare cell backgrounds including inverse
        // video, not fixed skin colors, cursor X, UTF-8 byte or character offsets.
        let bg = |c: &Cell| {
            super::rgb(
                if c.flags.contains(Flags::INVERSE) {
                    c.fg
                } else {
                    c.bg
                },
                colors,
            )
        };
        let end = cells.iter().rposition(|c| c.c == ' ')? + 1;
        let title = cells.get(3..end)?;
        let fill = bg(title.first()?);
        if title.iter().any(|c| bg(c) != fill) {
            return None;
        }
        let active = bg(cells.get(2)?) != fill && bg(cells.get(end)?) != fill;
        Some((dir.to_owned(), active))
    }

    fn panels(cells: &[Cell], colors: &super::Colors) -> Option<String> {
        let end = cells.iter().rposition(|c| c.c != ' ')? + 1;
        let mid = cells[..end].iter().position(|c| c.c == '┐')? + 1;
        let (left, l) = frame(&cells[..mid], colors)?;
        let (right, r) = frame(&cells[mid..end], colors)?;
        match (l, r) {
            _ if left == right => path(&left),
            (true, false) => path(&left),
            (false, true) => path(&right),
            _ => None,
        }
    }

    pub(super) fn visible<T>(term: &Term<T>) -> Option<String> {
        let (w, h) = (term.columns(), term.screen_lines());
        let grid = term.grid();
        let pos = grid.cursor.point;
        let (x, y) = (pos.column.0, usize::try_from(pos.line.0).ok()?);
        if !(1..=1024).contains(&w) || !(1..=512).contains(&h) || y >= h || x >= w {
            return None;
        }

        // A subshell prompt under MC may name a different directory. A partial
        // redraw (only a header or a key bar) must not expose that prompt.
        if h >= 7 && y == h - 2 {
            let header = [1, 0]
                .into_iter()
                .map(|i| &grid[Line(i)][..])
                .find(|row| row[0].c == '┌');
            match (header, keybar(&grid[Line(pos.line.0 + 1)][..])) {
                (Some(row), true) => return panels(row, term.colors()),
                (None, false) => (),
                _ => return None,
            }
        }

        // Read live grid coordinates, not the renderer's scrolled view or history.
        if x == 0
            || grid.cursor.input_needs_wrap
            || term.mode().contains(TermMode::ALT_SCREEN)
            || !term.mode().contains(TermMode::SHOW_CURSOR)
            || (y > 0
                && grid[Line(pos.line.0 - 1)][Column(w - 1)]
                    .flags
                    .contains(Flags::WRAPLINE))
        {
            return None;
        }
        // Find the first marker before the cursor. Require blanks to its right
        // (including after a moved cursor); never copy command input.
        let row = &grid[pos.line][..];
        let marker = row[..x].iter().position(|c| matches!(c.c, '$' | '#'))?;
        if row[marker + 1..].iter().any(|c| {
            c.c != ' '
                || c.zerowidth().is_some_and(|s| !s.is_empty())
                || c.flags.intersects(Flags::HIDDEN | Flags::WRAPLINE)
        }) {
            return None;
        }
        prompt(&text(&row[..=marker])?)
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
    fn OpenProcess(access: u32, inherit: i32, pid: u32) -> std::os::windows::io::RawHandle;
    fn GetProcessTimes(
        handle: std::os::windows::io::RawHandle,
        created: *mut u64,
        exited: *mut u64,
        kernel: *mut u64,
        user: *mut u64,
    ) -> i32;
}
fn creation_time(pid: u32) -> Option<u64> {
    use std::os::windows::io::{FromRawHandle, OwnedHandle};
    let (mut created, mut exited, mut kernel, mut user) = (0, 0, 0, 0);
    unsafe {
        let raw = OpenProcess(0x1000, 0, pid); // PROCESS_QUERY_LIMITED_INFORMATION
        if raw.is_null() {
            return None;
        }
        let _owned = OwnedHandle::from_raw_handle(raw);
        (GetProcessTimes(raw, &mut created, &mut exited, &mut kernel, &mut user) != 0)
            .then_some(created)
    }
}
fn possible_child(parent: Option<u64>, child: Option<u64>) -> bool {
    // A surviving orphan can refer to an older owner of the same PID. When
    // the times are inaccessible, keep the conservative close confirmation.
    !matches!((parent, child), (Some(p), Some(c)) if c < p)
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
            if entry.parent == pid && possible_child(creation_time(pid), creation_time(entry.pid)) {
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
pub(crate) fn local_dir(path: &str) -> Option<PathBuf> {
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
    use alacritty_terminal::{event::VoidListener, vte::ansi::Processor};

    #[track_caller]
    fn wait_until(seconds: u64, check: impl Fn() -> bool) {
        let until = std::time::Instant::now() + std::time::Duration::from_secs(seconds);
        while !check() {
            assert!(
                std::time::Instant::now() < until,
                "ConPTY fixture timed out"
            );
            std::thread::sleep(std::time::Duration::from_millis(40));
        }
    }

    fn fixture_visible(tab: &crate::Tab, marker: &str) -> bool {
        tab.pty.snapshot().chunks(160).any(|row| {
            row.iter()
                .filter_map(|c| char::from_u32(c.ch))
                .collect::<String>()
                .starts_with(marker)
        })
    }

    fn powershell_fixtures() -> [crate::Tab; 2] {
        [
            PathBuf::from(std::env::var_os("SystemRoot").unwrap())
                .join(r"System32\WindowsPowerShell\v1.0\powershell.exe"),
            crate::powershell7().expect("dual-edition ConPTY fixture requires PowerShell 7"),
        ]
        .map(|exe| crate::Tab {
            pty: Session::new(exe.to_str().unwrap(), 160, 30, || {}).unwrap(),
            view: vec![],
            copy: vec![],
        })
        .map(|tab| {
            wait_until(12, || fixture_visible(&tab, "VP_READY"));
            tab
        })
    }

    #[test]
    #[ignore = "isolated Windows ConPTY, both local PowerShell editions"]
    fn suggest_conpty() {
        use super::suggest::*;
        let mut tabs = powershell_fixtures();
        assert!(!vp_suggest_enabled());
        vp_suggest_enable(true);
        for tab in &mut tabs {
            let visible = |tab: &crate::Tab, text: &str| {
                tab.pty.snapshot().chunks(160).any(|row| {
                    row.iter()
                        .filter_map(|c| char::from_u32(c.ch))
                        .collect::<String>()
                        .contains(text)
                })
            };
            wait_until(5, || tab.pty.completion.as_ref().unwrap().editing());
            for c in b"docker compose " {
                tab.pty.input(&[*c]);
                vp_suggest_typed(tab, u32::from(*c));
            }
            wait_until(5, || visible(tab, "> docker compose "));
            wait_until(3, || vp_suggest_count(tab) >= 5);
            assert!(vp_suggest_accept(tab, 0));
            assert!(!vp_suggest_accept(tab, 0));
            wait_until(4, || visible(tab, "> docker compose logs"));
            tab.pty.input(b"#end");
            wait_until(4, || visible(tab, "> docker compose logs#end"));
            // A suffix after an edit or dismissal is not a new command.
            vp_suggest_reset(tab);
            for &b in b"git s" {
                tab.pty.input(&[b]);
                vp_suggest_typed(tab, u32::from(b));
            }
            wait_until(4, || visible(tab, "logs#endgit s"));
            assert_eq!(vp_suggest_count(tab), 0, "suffix after editor reset");
            assert!(!vp_suggest_accept(tab, 0));
            tab.pty.input(b"\x03");
            assert_eq!(vp_suggest_count(tab), 0);
            // ETX does not guarantee a new reader. Clear the synthetic line,
            // prove only a comment is pending and explicitly request a prompt.
            tab.pty.input(b"\x1b");
            wait_until(4, || !visible(tab, "logs#endgit s"));
            tab.pty.input(b"#VP_NEXT");
            wait_until(4, || visible(tab, "> #VP_NEXT"));
            tab.pty.input(b"\r");
            wait_until(5, || tab.pty.completion.as_ref().unwrap().editing());
            for &b in b"git s" {
                tab.pty.input(&[b]);
                vp_suggest_typed(tab, u32::from(b));
            }
            wait_until(4, || vp_suggest_count(tab) >= 2);
            assert!(vp_suggest_accept(tab, 1));
            wait_until(4, || visible(tab, "> git show"));
        }
        vp_suggest_enable(false);
    }

    #[test]
    #[ignore = "isolated Windows ConPTY, both PowerShell editions"]
    fn fix_layout_conpty() {
        let mut tabs = powershell_fixtures();
        for tab in &mut tabs {
            let visible = |tab: &crate::Tab, text: &str| {
                tab.pty.snapshot().chunks(160).any(|row| {
                    row.iter()
                        .filter_map(|c| char::from_u32(c.ch))
                        .collect::<String>()
                        .contains(text)
                })
            };
            tab.pty.input("'VP_FIXED:вщслук зы'".as_bytes());
            wait_until(5, || visible(tab, "'VP_FIXED:вщслук зы'"));
            // An unarmed terminal sequence must not act as the UI shortcut.
            tab.pty.input(b"\x1b[24;6~#");
            wait_until(4, || visible(tab, "'#"));
            assert!(visible(tab, "'VP_FIXED:вщслук зы'#"));
            tab.pty.select(0, 0, false);
            assert!(!crate::vp_fix_layout(tab));
            tab.pty.clear_selection();
            assert!(crate::vp_fix_layout(tab));
            wait_until(4, || visible(tab, "'VP_FIXED:docker ps'"));
            assert!(!fixture_visible(tab, "VP_FIXED:"));
            tab.pty.input(b"\r");
            assert!(!crate::vp_fix_layout(tab));
            wait_until(4, || fixture_visible(tab, "VP_FIXED:docker ps"));
            tab.pty.input("'VP_MIX:docker дщпы api'\x1b[D".as_bytes());
            wait_until(5, || visible(tab, "'VP_MIX:docker дщпы api'"));
            assert!(crate::vp_fix_layout(tab));
            wait_until(5, || visible(tab, "'VP_MIX:docker logs api'"));
            tab.pty.input(b"!\r");
            wait_until(4, || fixture_visible(tab, "VP_MIX:docker logs api!"));
            tab.pty
                .input(b"$s = Read-Host -Prompt VP_READ -AsSecureString; 'VP_LEN:' + $s.Length\r");
            wait_until(4, || fixture_visible(tab, "VP_READ:"));
            // The console flushes queued keys when enabling secure input.
            // Require a masked echo before exercising the negative path.
            std::thread::sleep(std::time::Duration::from_millis(450));
            tab.pty.input(b"abc");
            wait_until(4, || visible(tab, "***"));
            assert!(!crate::vp_fix_layout(tab));
            tab.pty.input(b"\r");
            wait_until(5, || fixture_visible(tab, "VP_LEN:3"));
            // Use an explicit editing action, not the console's SUB/EOF byte.
            tab.pty
                .input(b"Set-PSReadLineKeyHandler -Key F9 -Function Undo; 'VP_BOUND'\r");
            wait_until(4, || fixture_visible(tab, "VP_BOUND"));
            tab.pty.input("'VP_UNDO:пше ыефегы'".as_bytes());
            wait_until(4, || visible(tab, "'VP_UNDO:пше ыефегы'"));
            assert!(crate::vp_fix_layout(tab));
            wait_until(4, || visible(tab, "'VP_UNDO:git status'"));
            tab.pty.input(b"\x1b[20~");
            wait_until(4, || visible(tab, "'VP_UNDO:пше ыефегы'"));
            assert!(!fixture_visible(tab, "VP_UNDO:"));
            // A shell-local rebind must never turn the internal chord into Enter.
            tab.pty.input(b"\r");
            wait_until(4, || fixture_visible(tab, "VP_UNDO:пше ыефегы"));
            tab.pty.input(b"Set-PSReadLineKeyHandler -Chord Ctrl+Shift+F12 -Function AcceptLine; 'VP_REBIND'\r");
            wait_until(5, || fixture_visible(tab, "VP_REBIND"));
            tab.pty.input(b"'VP_INERT'");
            wait_until(5, || visible(tab, "'VP_INERT'"));
            assert!(!crate::vp_fix_layout(tab));
        }
    }

    #[test]
    #[ignore = "isolated Windows ConPTY, both PowerShell editions, real 10s threshold"]
    fn completion_conpty() {
        let mut tabs = powershell_fixtures();
        for tab in &mut tabs {
            assert_eq!(crate::take_completion(tab), 0);
            tab.pty
                .input(b"$Host.UI.RawUI.WindowTitle = 'VP_COMPLETION:1'; 'VP_SHORT'\r");
            tab.pty.input(
                b"if (!$env:VP_COMPLETION -and (prompt) -eq (& $global:__vpCompletion.Prompt)) \
                  { 'VP_ORIGINAL' }; Start-Sleep -Milliseconds 10200; 'VP_DONE'\r",
            );
        }
        for tab in &tabs {
            wait_until(4, || fixture_visible(tab, "VP_ORIGINAL"));
            assert!(fixture_visible(tab, "VP_SHORT"));
            assert_eq!(crate::take_completion(tab), 0);
        }
        for tab in &mut tabs {
            wait_until(18, || fixture_visible(tab, "VP_DONE"));
            tab.pty.select(0, 0, false);
            let before = tab.pty.selected().unwrap();
            wait_until(3, || crate::take_completion(tab) == 1);
            assert_eq!(tab.pty.selected().as_ref(), Some(&before));
            // Prompt redraws must not publish the same history entry again.
            tab.pty
                .input(b"$null = prompt; $null = prompt; 'VP_REDRAW'\r");
            wait_until(4, || fixture_visible(tab, "VP_REDRAW"));
            assert_eq!(crate::take_completion(tab), 0);
        }
    }

    #[test]
    #[ignore = "isolated Windows ConPTY, real native failure and terminating error"]
    fn completion_error() {
        let mut tabs = powershell_fixtures();
        for tab in &mut tabs {
            tab.pty
                .input(b"Start-Sleep -Milliseconds 10200; & $env:ComSpec /d /c exit 17\r");
        }
        for tab in &mut tabs {
            wait_until(17, || crate::take_completion(tab) == 2);
            assert_eq!(crate::take_completion(tab), 0);
            tab.pty.input(
                b"if ($LASTEXITCODE -eq 17) { 'VP_CODE' }; \
                  Start-Sleep -Milliseconds 10200; throw 'fixture'\r",
            );
        }
        for tab in &tabs {
            wait_until(4, || fixture_visible(tab, "VP_CODE"));
            wait_until(17, || crate::take_completion(tab) == 2);
            assert_eq!(crate::take_completion(tab), 0);
        }
    }

    #[test]
    #[ignore = "isolated Windows ConPTY, nonterminating PowerShell error"]
    fn completion_write_error() {
        let mut tabs = powershell_fixtures();
        for tab in &mut tabs {
            tab.pty
                .input(b"Start-Sleep -Seconds 11; Write-Error vp-private-error\r");
        }
        for tab in &mut tabs {
            wait_until(18, || crate::take_completion(tab) == 2);
            assert_eq!(crate::take_completion(tab), 0);
            // The typed command and the PowerShell diagnostic both remain visible.
            wait_until(4, || {
                tab.pty
                    .snapshot()
                    .chunks(160)
                    .filter(|row| {
                        row.iter()
                            .filter_map(|c| char::from_u32(c.ch))
                            .collect::<String>()
                            .contains("vp-private-error")
                    })
                    .count()
                    >= 2
            });
            tab.pty.input(b"if (!$?) { 'VP_FALSE' }\r");
            wait_until(4, || fixture_visible(tab, "VP_FALSE"));
        }
    }

    #[test]
    #[ignore = "isolated Windows ConPTY, synthetic disconnect exit code; no network"]
    fn completion_disconnect() {
        let mut tabs = powershell_fixtures();
        for tab in &mut tabs {
            tab.pty
                .input(b"Start-Sleep -Milliseconds 10200; & $env:ComSpec /d /c exit 255\r");
            tab.pty
                .input(b"if ($LASTEXITCODE -eq 255) { 'VP_DISCONNECT' }\r");
        }
        for tab in &tabs {
            wait_until(18, || fixture_visible(tab, "VP_DISCONNECT"));
            assert_eq!(crate::take_completion(tab), 0);
        }
    }

    #[test]
    #[ignore = "isolated Windows ConPTY, launcher must not pass down ignore-Ctrl+C"]
    fn completion_stopped() {
        let mut tabs = powershell_fixtures();
        for tab in &mut tabs {
            tab.pty.input(b"'VP_STARTED'; Start-Sleep -Seconds 40\r");
        }
        for tab in &tabs {
            wait_until(4, || fixture_visible(tab, "VP_STARTED"));
        }
        std::thread::sleep(std::time::Duration::from_millis(10300));
        for tab in &mut tabs {
            assert_eq!(crate::take_completion(tab), 0);
            tab.pty.input(b"\x03");
        }
        std::thread::sleep(std::time::Duration::from_millis(500));
        for tab in &mut tabs {
            tab.pty
                .input(b"'VP_' + (Get-History -Count 1).ExecutionStatus\r");
        }
        for tab in &tabs {
            wait_until(5, || fixture_visible(tab, "VP_Stopped"));
            assert_eq!(crate::take_completion(tab), 0);
        }
    }

    #[test]
    fn reused_pid_does_not_make_an_idle_shell_busy() {
        assert!(!possible_child(Some(200), Some(100)));
        assert!(possible_child(Some(200), Some(200)));
        assert!(possible_child(Some(200), None));
        assert!(possible_child(None, Some(100)));
        let cmd = std::path::PathBuf::from(std::env::var_os("SystemRoot").unwrap())
            .join(r"System32\cmd.exe");
        let parent = creation_time(std::process::id()).unwrap();
        let tab = Session::new(&cmd.to_string_lossy(), 120, 25, || {}).unwrap();
        let child = creation_time(tab.pid.unwrap()).unwrap();
        assert!(possible_child(Some(parent), Some(child)));
    }

    #[test]
    fn cmd_split_preserves_repeated_output() {
        let cmd = PathBuf::from(std::env::var_os("SystemRoot").unwrap()).join(r"System32\cmd.exe");
        let mut tab = Session::new(&cmd.to_string_lossy(), 120, 25, || {}).unwrap();
        let marker = "INFO vpRepeat";
        let rows = |tab: &Session| {
            let t = tab.term.lock();
            (t.grid().topmost_line().0..=t.grid().bottommost_line().0)
                .filter(|&y| {
                    marker
                        .chars()
                        .enumerate()
                        .all(|(i, ch)| t.grid()[Line(y)][Column(i)].c == ch)
                })
                .collect::<Vec<_>>()
        };
        tab.input(format!("prompt {}$G\r", "P".repeat(56)).as_bytes());
        tab.input(b"cls & echo INFO vpRepeat& echo INFO vpRepeat& echo ERROR vpEnd\r");
        wait_until(6, || {
            rows(&tab) == [0, 1] && tab.term.lock().grid().cursor.point.column.0 == 57
        });
        let prompt_row = tab.term.lock().grid().cursor.point.line.0;
        for width in [50, 120, 25, 120] {
            let revision = tab.events.output_revision.load(Ordering::Relaxed);
            tab.resize(width, 25);
            wait_until(6, || {
                let t = tab.term.lock();
                tab.events.output_revision.load(Ordering::Relaxed) != revision
                    && t.grid()[Line(2)][Column(0)].c == 'E'
                    && t.grid().cursor.point.column.0 == 57 % width
                    && t.grid().cursor.point.line.0 == prompt_row + (57 / width) as i32
            });
            assert_eq!(
                rows(&tab),
                [0, 1],
                "resize must not add a copy to scrollback"
            );
        }
    }

    #[test]
    fn cmd_idle_and_pause() {
        let cmd = std::path::PathBuf::from(std::env::var_os("SystemRoot").unwrap())
            .join(r"System32\cmd.exe");
        let mut tab = Session::new(&cmd.to_string_lossy(), 120, 25, || {}).unwrap();
        assert!(tab.completion.is_none());
        assert!(!tab.fix_layout());
        assert_eq!(tab.take_completion(), 0);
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
        // A managed tab must never offer a local destination, even for a CMD-like prompt.
        tab.remote = Some(crate::ssh::Target::parse("lab@box", 0, "").unwrap());
        assert!(tab.directory().is_none());
        tab.remote = None;
        tab.input(b"pause\r");
        wait(&|| tab.busy() && tab.directory().is_none());
        tab.input(b" ");
        wait(&|| !tab.busy());
    }

    #[test]
    fn directory_hint_utf16() {
        let cmd = PathBuf::from(std::env::var_os("SystemRoot").unwrap()).join(r"System32\cmd.exe");
        let mut tab = crate::Tab {
            pty: Session::new(&cmd.to_string_lossy(), 120, 25, || {}).unwrap(),
            view: vec![],
            copy: vec![],
        };
        for _ in 0..100 {
            if tab.pty.directory().is_some() {
                break;
            }
            std::thread::sleep(std::time::Duration::from_millis(40));
        }
        let local = tab.pty.directory().unwrap();
        let check = |tab: &mut crate::Tab, remote, expected: &str| {
            let ptr = crate::directory_hint(tab, remote);
            assert_eq!(ptr, tab.copy.as_ptr());
            assert_eq!(
                tab.copy,
                expected.encode_utf16().chain([0]).collect::<Vec<_>>()
            );
        };
        check(&mut tab, false, local.to_str().unwrap());
        check(&mut tab, true, "");
        // Synthetic VT output goes to the grid only, never to the shell.
        let mut vte: Processor = Default::default();
        vte.advance(
            &mut *tab.pty.term.lock(),
            "\r\x1b[Klab@box:~/Папка 1$ ".as_bytes(),
        );
        check(&mut tab, true, "~/Папка 1"); // manual SSH
        tab.pty.remote = Some(crate::ssh::Target::parse("lab@box", 0, "").unwrap());
        check(&mut tab, true, "~/Папка 1"); // managed SSH
        check(&mut tab, false, "");
        vte.advance(&mut *tab.pty.term.lock(), b"cd /elsewhere");
        check(&mut tab, true, "");
    }

    fn grid(cols: usize, rows: usize, output: &str) -> Term<VoidListener> {
        let mut term = Term::new(Config::default(), &Size::new(cols, rows), VoidListener);
        let mut parser: Processor = Default::default();
        parser.advance(&mut term, output.as_bytes());
        term
    }

    #[test]
    fn log_modes_only_decorate_level() {
        let t = grid(48, 4, "14:20:28  ERROR Database timeout\r\n[INFO] ok\r\n");
        let off = Session::render(&t, 0);
        let a = Session::render(&t, 1);
        let b = Session::render(&t, 2);
        for (i, c) in off.iter().enumerate() {
            let hot = (10..15).contains(&i);
            let expected = if hot {
                0xff8487
            } else if (49..53).contains(&i) {
                0x80caff
            } else {
                c.fg
            };
            assert_eq!(a[i].fg, expected);
            assert_eq!(b[i].fg, expected);
            assert_eq!(a[i].bg, c.bg);
            assert_eq!(b[i].bg != c.bg, hot);
            assert_eq!((b[i].ch, b[i].flags), (c.ch, c.flags));
        }
    }

    #[test]
    fn log_guard_and_copy() {
        for text in [
            "\x1b[32mERROR green\r\n",
            "\x1b[41mFATAL bg\r\n",
            "\x1b[?1049hERROR alt\r\n",
            "\x1b[?1000hERROR mouse\r\n",
            "ERROR active",
            "echo ERROR\r\n",
            "ERROR_CODE\r\n",
            "abcdefghijklmnopERROR next\r\n",
            "INFOx\r\n",
            "\x1b[7mWARN inv\r\n",
        ] {
            let t = grid(16, 5, text);
            let original = Session::render(&t, 0);
            assert!(
                Session::render(&t, 2)
                    .iter()
                    .zip(original)
                    .all(|(a, b)| (a.fg, a.bg) == (b.fg, b.bg)),
                "{text:?}"
            );
        }
        let mut t = grid(60, 4, "[2026-12-19T10:20:30.001Z] [FATAL] сбой\r\n");
        let mut selection = Selection::new(
            SelectionType::Simple,
            Point::new(Line(0), Column(0)),
            Side::Left,
        );
        selection.update(Point::new(Line(0), Column(38)), Side::Right);
        t.selection = Some(selection);
        let before = t.selection_to_string().unwrap();
        assert!(before.contains("[FATAL] сбой"));
        let a = Session::render(&t, 2);
        assert_eq!(before, t.selection_to_string().unwrap());
        t.selection = None;
        let b = Session::render(&t, 2);
        assert_eq!(b.iter().filter(|c| c.fg == 0xe0a1ff).count(), 5);
        assert!(!a.iter().any(|c| c.fg == 0xe0a1ff));
    }

    fn mc(left: &str, right: &str) -> String {
        format!(
            "\x1b[?1049h\x1b[2;1H\x1b[44m┌<─{left}──────.[^]>┐┌<─{right}──────.[^]>┐\x1b[0m\
             \x1b[12;1H 1Помощь  2Меню  3Просмотр  4Правка\x1b[11;1Hlab@box:/wrong$ "
        )
    }

    #[test]
    fn hint_mc_changes_side_by_background_only() {
        let left = mc("\x1b[46m /mnt \x1b[44m", " /opt ");
        let mut term = grid(90, 12, &left);
        assert_eq!(hints::visible(&term).as_deref(), Some("/mnt"));
        let right = mc(" /mnt ", "\x1b[7m /opt \x1b[27m");
        let mut parser: Processor = Default::default();
        parser.advance(
            &mut term,
            right.trim_start_matches("\x1b[?1049h").as_bytes(),
        );
        assert_eq!(hints::visible(&term).as_deref(), Some("/opt"));
        parser.advance(&mut term, b"\x1b[?1049l");
        assert_eq!(hints::visible(&term), None);

        let top = mc(" /mnt ", "\x1b[48;2;1;2;3m ~/资料 1 \x1b[44m")
            .replace("\x1b[?1049h\x1b[2;1H", "\x1b[H");
        assert_eq!(
            hints::visible(&grid(90, 12, &top)).as_deref(),
            Some("~/资料 1")
        );
        let same = mc(" /same ", " /same ");
        assert_eq!(
            hints::visible(&grid(90, 12, &same)).as_deref(),
            Some("/same")
        );
    }

    #[test]
    fn hint_mc_never_guesses_or_uses_subshell_prompt() {
        for output in [
            mc(" /mnt ", " /opt "),
            mc("\x1b[46m /mnt \x1b[44m", "\x1b[46m /opt \x1b[44m"),
            mc(" /mnt ", " \x1b[46m/opt\x1b[44m "),
            mc(" /mnt ", "\x1b[46m /…/opt \x1b[44m"),
            mc(" /mnt ", "\x1b[46m /opt \x1b[44m").replace("3Просмотр", "X"),
            mc(" /mnt ", "\x1b[46m /opt \x1b[44m").replace(".[^]>┐", ""),
            mc(" /mnt ", " /opt ").replace("\x1b[?1049h", ""),
            mc(" /mnt ", "\x1b[46m /opt \x1b[44m")
                .replace("\x1b[?1049h", "")
                .replace("3Просмотр", "X"),
            mc(" \x1b[46m/mnt\x1b[44m ", "\x1b[46m /opt \x1b[44m"),
        ] {
            assert_eq!(hints::visible(&grid(90, 12, &output)), None);
        }
    }

    #[test]
    fn hint_shell_requires_a_complete_live_prompt() {
        for (line, expected) in [
            ("root@box:/mnt# ", "/mnt"),
            ("a_b@host.test:~$", "~"),
            ("dev@dev:/$ ", "/"),
            ("\x1b[32mя@сервер\x1b[0m:~/папка 1$ ", "~/папка 1"),
            ("me@box:/資料/l'été# ", "/資料/l'été"),
            ("me@box:~/cafe\u{301}$ ", "~/cafe\u{301}"),
        ] {
            assert_eq!(
                hints::visible(&grid(90, 12, line)).as_deref(),
                Some(expected)
            );
        }
        for bad in [
            "lab@lab:/opt$ cd /mnt",
            "lab@lab:/opt$ echo /tmp$ ",
            "lab@lab:/opt$ abc\x1b[3D",
            "lab@lab:/opt$ \r",
            "lab@lab:~$ \x1b[?25l",
            "lab@lab:/opt\x1b[8mxyz\x1b[0m$ ",
            "\x1b[?1049hlab@lab:/opt$ ",
            "lab@lab:/opt$ \r\nPassword: ",
            "PS D:\\dir> ",
            "/root",
            "debug: /mnt",
            "box:~# ",
            "@box:~$ ",
            "lab@:~# ",
            "x lab@box:~# ",
        ] {
            assert_eq!(hints::visible(&grid(90, 12, bad)), None);
        }
        let mut term = grid(80, 3, "u@h:/old$ \r\ntext\r\ntext\r\nu@h:/new$ ");
        term.scroll_display(Scroll::Top);
        assert_eq!(hints::visible(&term).as_deref(), Some("/new"));
        assert_eq!(hints::visible(&grid(12, 3, "123456789012u@h:/new$ ")), None);
        assert_eq!(hints::visible(&grid(1025, 3, "u@h:/bad$ ")), None);
        assert_eq!(hints::visible(&grid(20, 513, "u@h:/bad$ ")), None);
    }

    #[test]
    fn hint_paths_are_bounded_and_unambiguous() {
        for invalid in [
            ".",
            "~user",
            "~/",
            "//mnt",
            "/home/",
            "/a/.",
            "/a/../etc",
            "/a//b",
            "/a/…",
            "/.../x",
            "/abc/\\x02",
            "/a/\u{202e}foo",
            "/a/\u{200b}b",
            "/a/\u{fffd}b",
            "/a /b",
            "/a/ b",
            "/vfs:other",
            "/a/─",
            "/a/┌",
            "~/$(x)",
            "/tmp# cd /elsewhere",
            &format!("/{}", "я".repeat(128)),
            &"/x".repeat(65),
            &format!("/a{}", "\u{301}".repeat(4100)),
        ] {
            let line = format!("lab@host:{invalid}$ ");
            assert_eq!(hints::visible(&grid(512, 3, &line)), None, "{invalid:?}");
        }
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
