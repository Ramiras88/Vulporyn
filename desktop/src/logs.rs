//! Presentation only: inspect a bounded ASCII prefix, never change PTY data.
use super::*;
use alacritty_terminal::vte::ansi::NamedColor;
use std::sync::atomic::AtomicU8;

pub(super) static MODE: AtomicU8 = AtomicU8::new(1);
#[no_mangle]
extern "C" fn vp_log_mode(value: u8) {
    if value <= 2 {
        MODE.store(value, Ordering::Relaxed);
    }
}

fn digits(s: &[u8], n: usize) -> Option<&[u8]> {
    s.get(..n)?.iter().all(u8::is_ascii_digit).then(|| &s[n..])
}
fn clock(s: &[u8]) -> Option<&[u8]> {
    let mut t = s;
    if t.get(4) == Some(&b'-') {
        t = digits(
            digits(digits(t, 4)?.strip_prefix(b"-")?, 2)?.strip_prefix(b"-")?,
            2,
        )?;
        t = t.strip_prefix(b"T").or_else(|| t.strip_prefix(b" "))?;
    }
    t = digits(
        digits(digits(t, 2)?.strip_prefix(b":")?, 2)?.strip_prefix(b":")?,
        2,
    )?;
    if matches!(t.first(), Some(b'.' | b',')) {
        t = digits(&t[1..], 1)?;
        while t.first().is_some_and(u8::is_ascii_digit) {
            t = &t[1..];
        }
    }
    if matches!(t.first(), Some(b'+' | b'-')) {
        t = digits(digits(&t[1..], 2)?.strip_prefix(b":")?, 2)?;
    } else if let Some(rest) = t.strip_prefix(b"Z") {
        t = rest;
    }
    Some(t)
}
fn marker(prefix: &[u8]) -> Option<(usize, usize, u32, bool)> {
    let mut s = prefix.trim_ascii_start();
    let inner = s.strip_prefix(b"[").unwrap_or(s);
    if inner.first()?.is_ascii_digit() {
        let mut rest = clock(inner)?;
        if inner.len() != s.len() {
            rest = rest.strip_prefix(b"]")?;
        }
        if !matches!(rest.first(), Some(b' ' | b'[')) {
            return None;
        }
        s = rest.trim_ascii_start();
    }
    let token = s.strip_prefix(b"[").unwrap_or(s);
    let n = token.iter().take_while(|c| c.is_ascii_uppercase()).count();
    let (fg, hot) = match &token[..n] {
        b"DEBUG" => (0x9caac0, false),
        b"INFO" => (0x80caff, false),
        b"WARN" | b"WARNING" => (0xffcb72, false),
        b"ERROR" => (0xff8487, true),
        b"FATAL" => (0xe0a1ff, true),
        _ => return None,
    };
    if token.len() != s.len() {
        if token.get(n) != Some(&b']') {
            return None;
        }
    } else if !matches!(token.get(n), None | Some(b' ' | b':')) {
        return None;
    }
    Some((prefix.len() - token.len(), n, fg, hot))
}
fn tint(bg: u32, fg: u32) -> u32 {
    [0, 8, 16]
        .into_iter()
        .map(|k| ((((bg >> k) & 255u32) * 81 + ((fg >> k) & 255u32) * 19) / 100) << k)
        .sum()
}
pub(super) fn paint<T: EventListener>(term: &Term<T>, cells: &mut [Cell], mode: u8) {
    if mode == 0
        || term
            .mode()
            .intersects(TermMode::ALT_SCREEN | TermMode::MOUSE_MODE)
    {
        return;
    }
    let grid = term.grid();
    let cols = term.columns();
    for (index, row) in cells.chunks_exact_mut(cols).enumerate() {
        let line = Line(index as i32 - grid.display_offset() as i32);
        if line == grid.cursor.point.line
            || (line.0 > -(grid.history_size() as i32)
                && grid[Line(line.0 - 1)][Column(cols - 1)]
                    .flags
                    .contains(Flags::WRAPLINE))
        {
            continue;
        }
        let mut buf = [0u8; 64];
        let size = cols.min(buf.len());
        for (byte, c) in buf.iter_mut().zip(row.iter()) {
            *byte = u8::try_from(c.ch).unwrap_or(255);
        }
        let Some((start, n, fg, hot)) = marker(&buf[..size]) else {
            continue;
        };
        if start + n == size
            && (size < cols || grid[line][Column(cols - 1)].flags.contains(Flags::WRAPLINE))
        {
            continue;
        }
        if (start..start + n).any(|i| {
            let c = &grid[line][Column(i)];
            c.fg != Color::Named(NamedColor::Foreground)
                || c.bg != Color::Named(NamedColor::Background)
                || !c.flags.is_empty()
                || row[i].flags != 0
                || c.zerowidth().is_some()
        }) {
            continue;
        }
        for c in &mut row[start..start + n] {
            c.fg = fg;
            if mode == 2 && hot {
                c.bg = tint(c.bg, fg);
            }
        }
    }
}
