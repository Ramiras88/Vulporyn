//! Opt-in local hints. Only an index into a static dictionary, a length and
//! a count of unmatched characters are retained; there is no command buffer.
use super::{Completion, Session, TermMode};
use crate::Tab;
use std::sync::{
    atomic::{AtomicU64, Ordering},
    OnceLock,
};

static MODE: AtomicU64 = AtomicU64::new(0);
// Zero disables the local catalog without disabling SSH history drafts.
static MINIMUM: AtomicU64 = AtomicU64::new(2);

#[no_mangle]
pub extern "C" fn vp_hint_policy(popular: bool, minimum: i32) {
    let next = if popular {
        minimum.clamp(2, 4) as u64
    } else {
        0
    };
    if MINIMUM.swap(next, Ordering::Relaxed) != next {
        MODE.fetch_add(2, Ordering::Relaxed);
    }
}
const DATA: &str = include_str!("../../linux/desktop/suggestions.tsv");

fn rows() -> impl Iterator<Item = (&'static str, &'static str)> {
    DATA.lines()
        .filter_map(|line| {
            let (cmd, hint) = line.split_once('\t')?;
            ((2..64).contains(&cmd.len())
                && cmd.as_bytes()[0].is_ascii_alphanumeric()
                && cmd
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, b' ' | b'-'))
                && !hint.is_empty()
                && !hint.chars().any(char::is_control))
            .then_some((cmd, hint))
        })
        .take(256)
}

// Embedded in the profile-free startup script as inert, strictly allowlisted
// constants. No user text, history, file paths or environment in this table.
pub(super) fn commands() -> String {
    rows().map(|(cmd, _)| cmd).collect::<Vec<_>>().join("|")
}
struct Entry {
    command: &'static str,
    full: Vec<u16>,
    hint: Vec<u16>,
}
fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain([0]).collect()
}
fn catalog() -> &'static [Entry] {
    static ENTRIES: OnceLock<Vec<Entry>> = OnceLock::new();
    ENTRIES.get_or_init(|| {
        rows()
            .map(|(command, hint)| Entry {
                command,
                full: wide(command),
                hint: wide(hint),
            })
            .collect()
    })
}

pub(crate) fn popular_commands() -> &'static [&'static [u16]] {
    static WIDE: OnceLock<Vec<&[u16]>> = OnceLock::new();
    WIDE.get_or_init(|| catalog().iter().map(|e| e.full.as_slice()).collect())
}

#[derive(Default)]
pub(super) struct Prefix {
    mode: u64,
    row: usize,
    used: usize,
    extra: usize,
    blocked: bool,
}
impl Prefix {
    // An invalidated edit stays invalid until PSReadLine opens another
    // reader. Neither enabling hints mid-line nor a later matching suffix
    // may revive it. Consume the signal even for non-text input.
    pub(super) fn before_input(&mut self, hook: &Completion, data: &[u8]) {
        let mode = MODE.load(Ordering::Relaxed);
        if hook.take_fresh() {
            *self = Self {
                mode,
                ..Self::default()
            };
        }
        if self.mode != mode
            || mode & 1 == 0
            || MINIMUM.load(Ordering::Relaxed) == 0
            || !matches!(data, [8 | 32..=126])
        {
            *self = Self::default();
        }
    }
    fn prefix(&self) -> &'static str {
        &catalog()[self.row].command[..self.used]
    }
    fn step(&mut self, key: u32, mode: u64) {
        if self.mode != mode || self.blocked || catalog().is_empty() {
            return;
        }
        if key == 8 || key == 127 {
            if self.extra > 0 {
                self.extra -= 1;
            } else {
                self.used = self.used.saturating_sub(1);
            }
            return;
        }
        if !(32..127).contains(&key) {
            self.blocked = true;
            return;
        }
        if self.extra == 0 {
            let prefix = self.prefix();
            if let Some(i) = catalog().iter().position(|e| {
                e.command.starts_with(prefix)
                    && e.command.as_bytes().get(self.used) == Some(&(key as u8))
            }) {
                self.used += 1;
                self.row = i;
                return;
            }
        }
        self.extra = self.extra.saturating_add(1);
    }
    fn candidates(&self) -> impl Iterator<Item = (usize, &'static Entry)> {
        let prefix = self.prefix();
        catalog()
            .iter()
            .enumerate()
            .filter(move |(_, e)| e.command.len() > prefix.len() && e.command.starts_with(prefix))
    }
    fn valid(&self) -> bool {
        let minimum = MINIMUM.load(Ordering::Relaxed) as usize;
        self.mode & 1 == 1
            && self.mode == MODE.load(Ordering::Relaxed)
            && !self.blocked
            && self.extra == 0
            && minimum != 0
            && self.used >= minimum
    }
}
impl Session {
    fn suggestion_ready(&self) -> bool {
        if self.remote.is_some()
            || self.exited()
            || !self.completion.as_ref().is_some_and(Completion::editing)
        {
            return false;
        }
        let t = self.term.lock();
        t.selection.is_none()
            && t.grid().display_offset() == 0
            && !t.mode().contains(TermMode::ALT_SCREEN)
    }
    fn matches_input(&self) -> bool {
        if !self.prefix.valid() || !self.suggestion_ready() {
            return false;
        }
        // A veto, not a way to discover input. Do not propose over lagging
        // echo, a moved cursor, wrapped text, a prediction or a hidden cell.
        let t = self.term.lock();
        let grid = t.grid();
        let pos = grid.cursor.point;
        let x = pos.column.0;
        let n = self.prefix.used;
        if x < n || grid.cursor.input_needs_wrap || !t.mode().contains(TermMode::SHOW_CURSOR) {
            return false;
        }
        let row = &grid[pos.line][..];
        x < row.len()
            && row[x - n..x]
                .iter()
                .zip(self.prefix.prefix().bytes())
                .all(|(c, b)| {
                    c.c == char::from(b)
                        && c.zerowidth().is_none()
                        && !c.flags.contains(super::Flags::HIDDEN)
                })
            && row[x..]
                .iter()
                .all(|c| c.c == ' ' && c.zerowidth().is_none())
    }
}
#[no_mangle]
pub extern "C" fn vp_suggest_enabled() -> bool {
    MODE.load(Ordering::Relaxed) & 1 == 1
}
#[no_mangle]
pub extern "C" fn vp_suggest_enable(on: bool) {
    // Epoch prevents an inactive pane from reviving a suggestion on re-enable.
    if vp_suggest_enabled() != on {
        MODE.fetch_add(1, Ordering::Relaxed);
    }
}
#[no_mangle]
pub extern "C" fn vp_suggest_reset(p: &mut Tab) {
    p.pty.prefix = Prefix::default();
}
#[no_mangle]
pub extern "C" fn vp_suggest_typed(p: &mut Tab, key: u32) {
    let mode = MODE.load(Ordering::Relaxed);
    if mode & 1 == 1 && MINIMUM.load(Ordering::Relaxed) != 0 && p.pty.suggestion_ready() {
        p.pty.prefix.step(key, mode)
    } else {
        vp_suggest_reset(p)
    }
}
#[no_mangle]
pub extern "C" fn vp_suggest_count(p: &Tab) -> u32 {
    if p.pty.matches_input() {
        p.pty.prefix.candidates().count() as u32
    } else {
        0
    }
}
// Borrowed immutable UTF-16 strings. No cell or selection buffer is reused.
#[no_mangle]
pub extern "C" fn vp_suggest_text(p: &Tab, index: u32, field: u32) -> *const u16 {
    const EMPTY: &[u16] = &[0];
    let s = &p.pty.prefix;
    if !s.valid() {
        return EMPTY.as_ptr();
    }
    let Some((_, entry)) = s.candidates().nth(index as usize) else {
        return EMPTY.as_ptr();
    };
    match field {
        0 => entry.full.as_ptr(),
        1 => entry.full[s.used..].as_ptr(),
        2 => entry.hint.as_ptr(),
        _ => EMPTY.as_ptr(),
    }
}
#[no_mangle]
pub extern "C" fn vp_suggest_accept(p: &mut Tab, index: u32) -> bool {
    let session = &mut p.pty;
    let ok = session.matches_input();
    let state = std::mem::take(&mut session.prefix);
    if !ok {
        return false;
    }
    let Some((row, _)) = state.candidates().nth(index as usize) else {
        return false;
    };
    if !session
        .completion
        .as_mut()
        .is_some_and(|c| c.arm_suggestion(row, state.used))
    {
        return false;
    }
    session.send_editor_key()
}

#[cfg(test)]
#[path = "suggest_tests.rs"]
mod tests;
