//! Main-thread search over an owned copy of the active terminal grid.
use super::{Dimensions, Flags, Line, Ordering, Term};
use alacritty_terminal::term::cell::{Cell, LineLength};
use std::ptr;

const MAX_ROWS: usize = 10_000;
const MAX_BYTES: usize = 2 * 1024 * 1024;

struct Row {
    text: Box<[u16]>,
    level: u32,
}

struct Snapshot {
    rows: Box<[Row]>,
    hits: Vec<(u32, u32, u32)>,
    revision: u64,
}

// Read backwards so an arbitrarily long wrap chain (or even one cell with
// millions of combining marks) never needs to be copied before truncation.
fn append_reversed(text: &mut Vec<u16>, cells: &[Cell], units: usize) -> bool {
    for cell in cells.iter().rev() {
        if cell
            .flags
            .intersects(Flags::WIDE_CHAR_SPACER | Flags::LEADING_WIDE_CHAR_SPACER)
        {
            continue;
        }
        let hidden = cell.flags.contains(Flags::HIDDEN);
        let base = if hidden || cell.c.is_control() {
            ' '
        } else {
            cell.c
        };
        let extra = if hidden { None } else { cell.zerowidth() };
        for ch in extra
            .unwrap_or_default()
            .iter()
            .rev()
            .copied()
            .chain([base])
        {
            if text.len() + ch.len_utf16() > units {
                return false;
            }
            text.extend(ch.encode_utf16(&mut [0; 2]).iter().rev());
        }
    }
    true
}

fn capture<T>(term: &Term<T>, limit: u32, revision: u64) -> Snapshot {
    let grid = term.grid();
    let top = grid.topmost_line().0;
    let limit = MAX_ROWS.min(limit as usize);
    let mut budget = MAX_BYTES - size_of::<Snapshot>();
    let mut rows = Vec::new();
    let mut text = vec![0]; // becomes the terminator after reversal
    for y in (top..=grid.bottommost_line().0).rev() {
        if rows.len() == limit || budget < size_of::<Row>() + 2 {
            break;
        }
        let row = &grid[Line(y)];
        let units = (budget - size_of::<Row>()) / 2;
        let full = append_reversed(&mut text, &row[..row.line_length()], units);
        if full
            && y > top
            && grid[Line(y - 1)][grid.last_column()]
                .flags
                .contains(Flags::WRAPLINE)
        {
            continue;
        }
        // Ignore screen padding at the bottom, but keep interior blank lines.
        if text.len() == 1 && !full {
            break;
        }
        if text.len() == 1 && rows.is_empty() {
            continue;
        }
        text.reverse();
        budget -= size_of::<Row>() + text.len() * 2;
        let level = if full { level(&text).unwrap_or(0) } else { 0 };
        rows.push(Row {
            text: text.into_boxed_slice(),
            level,
        });
        if !full {
            break;
        }
        text = vec![0];
    }
    rows.reverse();
    Snapshot {
        rows: rows.into_boxed_slice(),
        hits: Vec::new(),
        revision,
    }
}

#[no_mangle]
extern "C" fn vp_search_capture(tab: &crate::Tab, limit: u32) -> *mut Snapshot {
    let snapshot = capture(
        &tab.pty.term.lock(),
        limit,
        tab.pty.events.output_revision.load(Ordering::Relaxed),
    );
    Box::into_raw(Box::new(snapshot))
}

#[no_mangle]
extern "C" fn vp_search_changed(tab: &crate::Tab, s: &Snapshot) -> bool {
    tab.pty.events.output_revision.load(Ordering::Relaxed) != s.revision
}

#[no_mangle]
unsafe extern "C" fn vp_search_free(s: *mut Snapshot) {
    if !s.is_null() {
        drop(Box::from_raw(s));
    }
}

#[no_mangle]
extern "C" fn vp_search_rows(s: &Snapshot) -> u32 {
    s.rows.len() as u32
}

#[no_mangle]
extern "C" fn vp_search_line(s: &Snapshot, row: u32) -> *const u16 {
    s.rows
        .get(row as usize)
        .map_or(ptr::null(), |r| r.text.as_ptr())
}

// Follow the renderer's bounded prefix grammar, but classify logical lines
// independent of presentation (highlight mode, selection or ANSI colors).
fn level(text: &[u16]) -> Option<u32> {
    fn consume<'a>(s: &'a [u8], pattern: &[u8]) -> Option<&'a [u8]> {
        let (part, rest) = s.split_at_checked(pattern.len())?;
        part.iter()
            .zip(pattern)
            .all(|(&c, &p)| match p {
                b'#' => c.is_ascii_digit(),
                _ => c == p,
            })
            .then_some(rest)
    }
    let mut prefix = [0u8; 65];
    for (out, &unit) in prefix.iter_mut().zip(text) {
        *out = u8::try_from(unit).unwrap_or(255);
    }
    let mut s = prefix.trim_ascii_start();
    let mut stamp = s.strip_prefix(b"[").unwrap_or(s);
    if stamp.first()?.is_ascii_digit() {
        if let Some(after) = consume(stamp, b"####-##-##") {
            stamp = after
                .strip_prefix(b"T")
                .or_else(|| after.strip_prefix(b" "))?;
        }
        stamp = consume(stamp, b"##:##:##")?;
        if matches!(stamp.first(), Some(b'.' | b',')) {
            stamp = consume(&stamp[1..], b"#")?;
            while stamp.first().is_some_and(u8::is_ascii_digit) {
                stamp = &stamp[1..];
            }
        }
        if matches!(stamp.first(), Some(b'+' | b'-')) {
            stamp = consume(&stamp[1..], b"##:##")?;
        } else if let Some(rest) = stamp.strip_prefix(b"Z") {
            stamp = rest;
        }
        if s.starts_with(b"[") {
            stamp = stamp.strip_prefix(b"]")?;
        }
        if !matches!(stamp.first(), Some(b' ' | b'[')) {
            return None;
        }
        s = stamp.trim_ascii_start();
    }
    let word = s.strip_prefix(b"[").unwrap_or(s);
    let n = word.iter().take_while(|c| c.is_ascii_uppercase()).count();
    if word.len() != s.len() {
        word[n..].strip_prefix(b"]")?;
    } else if !matches!(word.get(n), Some(b' ' | b':' | 0)) {
        return None;
    }
    match &word[..n] {
        b"DEBUG" => Some(1),
        b"INFO" => Some(2),
        b"WARN" | b"WARNING" => Some(3),
        b"ERROR" => Some(4),
        b"FATAL" => Some(5),
        _ => None,
    }
}

#[no_mangle]
extern "C" fn vp_search_level(s: &Snapshot, row: u32) -> u32 {
    s.rows.get(row as usize).map_or(0, |r| r.level)
}

// Use a single case-insensitive scalar per input scalar, not an expanding
// lowercase string (e.g. İ). This preserves the original UTF-16 offsets.
fn folded(c: char) -> char {
    if c.is_ascii() {
        return c.to_ascii_lowercase();
    }
    // Both σ and ς uppercase to Σ. Ignore multi-scalar expansions such as ß → SS.
    let mut upper = c.to_uppercase();
    let first = upper.next().unwrap_or(c);
    let base = if upper.next().is_none() { first } else { c };
    let lower = base.to_lowercase().next().unwrap_or(c);
    if lower.len_utf16() == c.len_utf16() {
        lower
    } else {
        c
    }
}

// The caller supplies len readable UTF-16 units. The hit list is replaced
// on each call; line allocations never move, even when the list grows.
#[no_mangle]
unsafe extern "C" fn vp_search_find(
    s: &mut Snapshot,
    query: *const u16,
    len: u32,
    filter: u32,
    cap: u32,
) -> u32 {
    s.hits.clear();
    if query.is_null() || len == 0 || len as usize > MAX_BYTES / 2 || cap == 0 {
        return 0;
    }
    let Ok(query) = String::from_utf16(std::slice::from_raw_parts(query, len as usize)) else {
        return 0;
    };
    let needle: String = query.chars().map(folded).collect();
    let mut line = String::new();
    for (row, r) in s.rows.iter().enumerate() {
        let include = match filter {
            0 => true,
            1 => r.level >= 3,
            2 => r.level >= 4,
            3 => r.level == 2,
            4 => r.level == 1,
            _ => false,
        };
        if !include || r.text.len() <= len as usize {
            continue;
        }
        line.clear();
        let units = &r.text[..r.text.len() - 1];
        line.extend(
            char::decode_utf16(units.iter().copied())
                .flatten()
                .map(folded),
        );
        // Count only the gap after the previous hit, never rescan a prefix.
        let (mut byte, mut offset) = (0, 0);
        for (i, matched) in line.match_indices(needle.as_str()) {
            let start = offset + line[byte..i].encode_utf16().count() as u32;
            offset = start + len;
            byte = i + matched.len();
            s.hits.push((row as u32, start, offset));
            if s.hits.len() == cap as usize {
                return cap;
            }
        }
    }
    s.hits.len() as u32
}

#[no_mangle]
unsafe extern "C" fn vp_search_hit(s: &Snapshot, n: u32, start: *mut u32, end: *mut u32) -> u32 {
    let Some(&(row, a, b)) = s.hits.get(n as usize) else {
        return u32::MAX;
    };
    if !start.is_null() {
        *start = a;
    }
    if !end.is_null() {
        *end = b;
    }
    row
}

#[cfg(test)]
#[path = "search_tests.rs"]
mod tests;
