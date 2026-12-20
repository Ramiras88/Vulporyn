use super::*;
use crate::session::{Selection, SelectionType, Side, Size};
use alacritty_terminal::{
    event::VoidListener,
    grid::Scroll,
    index::{Column, Point},
    term::Config,
    vte::ansi::Processor,
};

fn grid(cols: usize, rows: usize, text: &str) -> Term<VoidListener> {
    let mut t = Term::new(Config::default(), &Size::new(cols, rows), VoidListener);
    let mut parser: Processor = Default::default();
    parser.advance(&mut t, text.as_bytes());
    t
}

fn check_line(s: &Snapshot, row: u32, text: &str) {
    let want: Vec<_> = text.encode_utf16().chain([0]).collect();
    let ptr = vp_search_line(s, row);
    assert!(!ptr.is_null());
    assert_eq!(s.rows[row as usize].text.len(), want.len());
    assert_eq!(unsafe { std::slice::from_raw_parts(ptr, want.len()) }, want);
}

#[test]
fn synchronized_output_is_atomic_across_read_boundaries() {
    let mut t = grid(50, 5, "ready");
    let mut parser: Processor = Default::default();
    for suffix in ["first", "second"] {
        parser.advance(&mut t, b"\x1b[?2026h");
        // A synchronized frame larger than a single PTY read, without
        // filling the scrollback. No partial frame should reach search.
        for _ in 0..5 {
            parser.advance(&mut t, &[0; 65536]);
        }
        parser.advance(&mut t, b"\r\n");
        parser.advance(&mut t, suffix.as_bytes());
        assert!(parser.sync_bytes_count() > 256 * 1024);
        assert_eq!(find(&mut capture(&t, 5, 0), suffix, 0, 4), 0);
        parser.advance(&mut t, b"\x1b[?202");
        parser.advance(&mut t, b"6l");
        assert_eq!(parser.sync_bytes_count(), 0);
        assert_eq!(find(&mut capture(&t, 5, 0), suffix, 0, 4), 1);
    }
}

#[test]
fn last_logical_rows_ignore_viewport_and_preserve_selection() {
    let mut t = grid(6, 2, "old\r\nabcdef12\r\n\r\nlast");
    t.scroll_display(Scroll::Top);
    let offset = t.grid().display_offset();
    assert!(offset > 0);
    let mut sel = Selection::new(
        SelectionType::Simple,
        Point::new(Line(1), Column(0)),
        Side::Left,
    );
    sel.update(Point::new(Line(1), Column(3)), Side::Right);
    t.selection = Some(sel);
    let s = capture(&t, 3, 0);
    assert_eq!(t.grid().display_offset(), offset);
    assert_eq!(t.selection_to_string().as_deref(), Some("last"));
    assert_eq!(vp_search_rows(&capture(&t, 0, 0)), 0);
    drop(t);
    assert_eq!(vp_search_rows(&s), 3);
    check_line(&s, 0, "abcdef12");
    check_line(&s, 1, "");
    check_line(&s, 2, "last");
    assert!(vp_search_line(&s, 3).is_null());
    unsafe {
        vp_search_free(Box::into_raw(Box::new(s)));
        vp_search_free(std::ptr::null_mut());
    }
}

#[test]
fn visible_text_skips_wide_spacers_hidden_data_and_unused_rows() {
    let t = grid(6, 8, "abcde界🍎e\u{301}\r\na\x1b[8mXY\u{301}\x1b[0mb");
    let s = capture(&t, 2, 0);
    assert_eq!(vp_search_rows(&s), 2);
    check_line(&s, 0, "abcde界🍎e\u{301}");
    check_line(&s, 1, "a  b");
    assert_eq!(vp_search_rows(&capture(&grid(6, 8, ""), 2, 0)), 0);
}

#[test]
fn history_is_bounded_even_for_large_limits() {
    let t = grid(4, 3, &format!("{}tail", "a\r\n".repeat(10_002)));
    let s = capture(&t, u32::MAX, 0);
    assert_eq!(vp_search_rows(&s), 10_000);
    check_line(&s, 9_999, "tail");
}

#[test]
fn oversized_cell_keeps_a_bounded_utf16_suffix_and_the_newer_line() {
    let mut t = grid(6, 2, "xend\r\nnew");
    let c = &mut t.grid_mut()[Line(0)][Column(0)];
    for _ in 0..600_000 {
        c.push_zerowidth('\u{e0100}');
    }
    let s = capture(&t, 2, 0);
    assert_eq!(vp_search_rows(&s), 2);
    let size = s.rows.iter().map(|r| r.text.len() * 2).sum::<usize>();
    assert!((1_000_000..=2 * 1024 * 1024).contains(&size));
    assert!(String::from_utf16(&s.rows[0].text)
        .unwrap()
        .ends_with("end\0"));
    check_line(&s, 1, "new");
}

fn find(s: &mut Snapshot, query: &str, filter: u32, cap: u32) -> u32 {
    let q: Vec<_> = query.encode_utf16().collect();
    unsafe { vp_search_find(s, q.as_ptr(), q.len() as u32, filter, cap) }
}

fn hit(s: &Snapshot, n: u32) -> (u32, u32, u32) {
    let (mut start, mut end) = (0, 0);
    let row = unsafe { vp_search_hit(s, n, &mut start, &mut end) };
    (row, start, end)
}

#[test]
fn literal_hits_are_utf16_ranges_in_unchanged_lines() {
    let t = grid(7, 2, "İ🍎e\u{301}СбОй.*сБОЙ.*\r\nСБОЙ!!\r\nсбой.*");
    let mut s = capture(&t, 3, 0);
    let line = vp_search_line(&s, 0);
    assert_eq!(find(&mut s, "сбой.*", 0, u32::MAX), 3);
    assert_eq!(hit(&s, 0), (0, 5, 11));
    assert_eq!(hit(&s, 1), (0, 11, 17));
    assert_eq!(hit(&s, 2), (2, 0, 6));
    assert_eq!(find(&mut s, "СБОЙ", 0, 1), 1);
    assert_eq!(hit(&s, 0), (0, 5, 9));
    assert_eq!(hit(&s, 1).0, u32::MAX);
    assert_eq!(find(&mut s, "🍎", 0, 2), 1);
    assert_eq!(hit(&s, 0), (0, 1, 3));
    assert_eq!(find(&mut s, "", 0, 4), 0);
    assert_eq!(hit(&s, 0).0, u32::MAX);
    assert_eq!(find(&mut s, "сбой", 0, 0), 0);
    assert_eq!(find(&mut s, "!!сб", 0, 9), 0);
    assert_eq!(vp_search_line(&s, 0), line);
    check_line(&s, 0, "İ🍎e\u{301}СбОй.*сБОЙ.*");
    unsafe {
        assert_eq!(vp_search_find(&mut s, ptr::null(), 3, 0, 1), 0);
        assert_eq!(vp_search_find(&mut s, [0xd800].as_ptr(), 1, 0, 1), 0);
        assert_eq!(
            vp_search_hit(&s, u32::MAX, ptr::null_mut(), ptr::null_mut()),
            u32::MAX
        );
    }
}

#[test]
fn filters_apply_to_whole_logical_lines_before_the_hit_cap() {
    let t = grid(
        12,
        3,
        "DEBUG x\r\n[INFO] x\r\n14:20:28  WARN: x\r\n[WARNING] x\r\n\
        [2026-12-19T10:20:30.001Z] [ERROR] x\r\nFATAL x\r\n\
        echo ERROR x\r\nERROR_CODE x\r\nINFOx\r\n[WARN x\r\nnotatime ERROR x",
    );
    let mut s = capture(&t, 100, 0);
    let levels: Vec<_> = (0..vp_search_rows(&s))
        .map(|row| vp_search_level(&s, row))
        .collect();
    assert_eq!(levels, [1, 2, 3, 3, 4, 5, 0, 0, 0, 0, 0]);
    assert_eq!(vp_search_level(&s, u32::MAX), 0);
    for (filter, expected) in [(0, 11), (1, 4), (2, 2), (3, 1), (4, 1)] {
        assert_eq!(find(&mut s, "x", filter, 30), expected, "filter {filter}");
    }
    assert_eq!(find(&mut s, "x", 2, 1), 1);
    assert_eq!(hit(&s, 0).0, 4);
    assert_eq!(find(&mut s, "", 1, 3), 0);
}

#[test]
fn dirty_flag_tracks_output_not_scrolling_or_selection() {
    use super::super::{Event, EventListener, Listener, Session};
    let cmd =
        std::path::PathBuf::from(std::env::var_os("SystemRoot").unwrap()).join(r"System32\cmd.exe");
    let mut tab = crate::Tab {
        pty: Session::new(&cmd.to_string_lossy(), 80, 5, || {}).unwrap(),
        view: vec![],
        copy: vec![],
    };
    // Stop the disposable child before explicitly delivering events, so the
    // check never races with a prompt redraw. No fixture output is logged.
    tab.pty.tx.send(super::super::Msg::Shutdown).unwrap();
    tab.pty.worker.take().unwrap().join().unwrap();
    let listener = Listener(tab.pty.events.clone());
    let mut term = Term::new(Config::default(), &Size::new(80, 5), listener.clone());
    let mut parser: Processor = Default::default();
    parser.advance(&mut term, b"sample");
    *tab.pty.term.lock() = term;
    let raw = vp_search_capture(&tab, 5);
    let s = unsafe { &*raw };
    tab.pty.scroll(2);
    tab.pty.select(0, 0, false);
    assert!(!vp_search_changed(&tab, s));
    listener.send_event(Event::Wakeup);
    assert!(vp_search_changed(&tab, s));
    let fresh = vp_search_capture(&tab, 5);
    assert!(!vp_search_changed(&tab, unsafe { &*fresh }));
    drop(tab);
    check_line(s, 0, "sample");
    unsafe {
        vp_search_free(raw);
        vp_search_free(fresh);
    }
}

#[test]
fn case_variants_keep_original_scalar_boundaries() {
    let t = grid(28, 2, "𐐀 ΜΣ µς μσ ß ẞ");
    let mut s = capture(&t, 1, 0);
    assert_eq!(find(&mut s, "𐐨", 0, 5), 1);
    assert_eq!(hit(&s, 0), (0, 0, 2));
    assert_eq!(find(&mut s, "μσ", 0, 5), 3);
    assert_eq!(hit(&s, 1), (0, 6, 8));
    assert_eq!(find(&mut s, "ß", 0, 5), 2);
}
