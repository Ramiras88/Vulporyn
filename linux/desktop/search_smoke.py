"""Opt-in disposable, offline LinuxLab only: real VTE PTYs, GTK and XTEST."""

import os
import sys
import time
from pathlib import Path

if not (sys.platform == 'linux' and os.getuid() == 1000 and os.uname().nodename == 'mint-lab'
        and Path('/etc/mint-lab').read_text().strip() == 'MINT_LAB_V1'
        and os.listdir('/sys/class/net') == ['lo'] and Path('/app/case').is_file()):
    raise SystemExit('Use only a disposable offline Mint LinuxLab test snapshot')

from Xlib import X, XK, display
from Xlib.ext import xtest
from vp_gtk import Gdk, GdkPixbuf, GLib, Gtk, Vte
from vulporyn import Desktop

context = GLib.MainContext.default()
keyboard = display.Display()


def pump(seconds=.12):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not context.iteration(False):
            time.sleep(.005)


def wait(test, why):
    end = time.monotonic() + 10
    while not test():
        assert time.monotonic() < end, why
        pump(.04)


def key(*names):
    codes = [keyboard.keysym_to_keycode(XK.string_to_keysym(n)) for n in names]
    for code in codes:
        xtest.fake_input(keyboard, X.KeyPress, code)
    for code in reversed(codes):
        xtest.fake_input(keyboard, X.KeyRelease, code)
    keyboard.sync()
    pump()


def menu():
    button = app.chevron
    device = Gdk.Display.get_default().get_default_seat().get_pointer()

    def pointer_ready():
        _, x, y = app.window.get_window().get_origin()
        dx, dy = button.translate_coordinates(app.window, 12, 12)
        xtest.fake_input(keyboard, X.MotionNotify, x=x + dx, y=y + dy)
        keyboard.sync()
        pump(.06)
        return device.get_window_at_position()[0] == button.get_event_window()

    wait(pointer_ready, 'Cinnamon has not released pointer')
    xtest.fake_input(keyboard, X.ButtonPress, 1)
    xtest.fake_input(keyboard, X.ButtonRelease, 1)
    keyboard.sync()
    pump()
    assert app.popup and app.popup.get_mapped()
    choices = [item for item in app.popup.get_children()
               if (item.get_label() or '').startswith('Поиск по выводу')]
    assert len(choices) == 1, 'No output search in chevron menu'
    app.popup.select_item(choices[0])
    key('Return')
    wait(lambda: app.search, 'search overlay')
    return app.search


def visible(pane):
    text = pane.term.get_text_format(Vte.Format.TEXT)
    return text if isinstance(text, str) else text[0]


def capture():
    pump(.35)
    x, y = app.bar.translate_coordinates(app.window, 0, 0)
    return Gdk.pixbuf_get_from_window(app.window.get_window(), x, y,
                                      app.overlay.get_allocated_width(),
                                      app.overlay.get_allocated_height() + 30)


def release(v):
    assert app.search is None and not v.rows and not v.hits and not v.watch
    assert not v.query.get_text() and not v.preview.get_text() and not len(v.store)
    assert app.ws.focus.term.is_focus()


def exercise():
    wait(lambda: app.ws.focus.pid and app.window.is_active(), 'shell')
    assert app.bar.get_allocated_height() == 30
    viewer = menu()
    assert viewer.query.is_focus() and not viewer.drawer
    key('Escape')
    assert app.search is None and app.ws.focus.term.is_focus()
    print('VP45_MENU_OK')
    api = app.ws.focus
    app.ws.page.title = 'api'
    app.split('horizontal')
    worker = app.ws.focus
    wait(lambda: worker.pid and worker.term.get_mapped(), 'visible split')
    pump(.35)
    app.new()
    db = app.ws.focus
    app.ws.page.title = 'database'
    app.restyle()
    panes = [api, worker, db]
    wait(lambda: all(p.pid for p in panes), 'PTYs')
    assert len({p.pid for p in panes}) == 3
    for pane in panes:
        pane.term.feed_child(b'stty -echo; unset HISTFILE; PS1=; clear\r')
    pump(.45)
    api.term.feed_child(b"printf '14:20:10 INFO Listening on :8080\\n14:20:12 WARN Connection Timeout after 3s\\n14:20:14 INFO Retrying in 2s\\n14:20:16 ERROR Database timeout on db-01\\n14:20:18 DEBUG Pool size: 12\\n'; IFS= read -r line; echo INPUT_LEAK\r")
    worker.term.feed_child(b"printf 'WARN Job timeout after 5s\\nERROR Worker timeout on batch #419\\n'; IFS= read -r line; echo INPUT_LEAK\r")
    db.term.feed_child(b"printf 'INFO <tag> & context\\nERROR Lock timeout on orders\\nINFO Rollback complete\\nFATAL Replica timeout on db-02\\n'; while [ ! -e /tmp/vp45-clock ]; do sleep .05; done; printf 'ERROR timeout live\\n'; IFS= read -r line; echo INPUT_LEAK\r")
    pump(.6)
    print('PTY ready (cols, rows, visible length, sample present):',
          [(p.term.get_column_count(), p.term.get_row_count(), len(visible(p)),
            'timeout' in visible(p)) for p in panes])
    wait(lambda: all('timeout' in visible(p) for p in panes), 'prepare local output')
    owners = [Gtk.Clipboard.get(atom) for atom in (Gdk.SELECTION_PRIMARY, Gdk.SELECTION_CLIPBOARD)]
    changes = []
    for owner in owners:
        owner.connect('owner-change', lambda *_: changes.append(1))
    key('Control_L', 'Shift_L', 'l')
    v = app.search
    assert v and v.query.is_focus()
    for char in 'timeout':
        key(char)
    assert v.query.get_text() == 'timeout'
    assert len(v.hits) == 2, 'active pane only'
    assert '<tag> & context' in v.preview.get_text() and 'Rollback' in v.preview.get_text()
    v.scope.set_active(1)
    pump()
    assert [h[0] for h in v.hits] == [api, api, worker, worker, db, db]
    assert app.ws.focus is api
    key('Return')
    assert v.index == 1 and 'Database' in v.preview.get_text()
    compact = capture()
    assert v.tools.get_allocated_height() <= 46 and app.bar.get_allocated_height() == 30
    key('Return')
    assert app.ws.focus is worker and v.query.is_focus()
    key('Shift_L', 'Return')
    assert app.ws.focus is api and v.index == 1
    v.switcher.clicked()
    pump()
    assert v.drawer and len(v.store) == 6 and 'database' in v.store[5][0]
    assert 'Worker' in v.store[3][0]
    drawer = capture()
    out = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, compact.get_width(),
                               compact.get_height() + drawer.get_height())
    for pic, y in ((compact, 0), (drawer, compact.get_height())):
        pic.copy_area(0, 0, pic.get_width(), pic.get_height(), out, 0, y)
    out.savev('/tmp/desktop.png', 'png', [], [])
    v.tree.row_activated(Gtk.TreePath.new_from_indices([5]), v.tree.get_column(0))
    pump()
    assert app.ws.focus is db and v.index == 5
    key('Return')
    assert app.ws.focus is api and v.index == 0
    print('VP45_MULTI_SPLIT_OK 2 tabs, 3 PTYs, 6 matches, wrap, Enter, Shift+Enter, A/B, 30px')
    v.query.set_text('')
    for group, n in [(1, 6), (2, 4), (3, 4), (4, 1)]:
        v.level.set_active(group)
        assert len(v.hits) == n, (group, len(v.hits))
    assert 'Database' not in v.preview.get_text()
    v.level.set_active(2)
    v.query.set_text('timeout')
    v.pause.clicked()
    old = v.rows[db].copy()
    Path('/tmp/vp45-clock').touch()
    wait(lambda: 'timeout live' in visible(db), 'ingestion during pause')
    pump(.6)
    assert v.rows[db] == old and len(v.hits) == 4 and 'Новый вывод' in v.note.get_text()
    v.pause.clicked()
    wait(lambda: len(v.hits) == 5, 'resume')
    db.term.feed(b'\r\nERROR timeout fresh\r\n')
    wait(lambda: len(v.hits) == 6, 'unpaused update')
    key('Control_L', 'a')
    key('Shift_L', 'Left')
    key('Control_L', 'c')
    assert not changes, 'clipboard selection changed'
    assert not any('INPUT_LEAK' in visible(p) for p in panes)
    app.window.resize(495, 380)
    pump(.4)
    assert v.tools.get_allocated_width() <= app.overlay.get_allocated_width()
    assert v.tree.get_mapped() and v.preview.get_mapped()
    key('Escape')
    release(v)
    assert not app.key_path.exists()
    print('VP45_PAUSE_OK levels, new output, real PTY ingestion, no clipboard change or input, narrow, cleanup')
    app.window.resize(1024, 620)
    pump(.3)
    key('Control_L', 'Shift_L', 'comma')
    e = app.editor
    assert len(e.rows.get_children()) == len(app.keys.mapping) == 48
    e.query.set_text('Ctrl+Shift+L')
    assert e.current() == 'search'
    key('Return')
    key('F8')
    key('Escape')
    assert app.keys.lookup('F8') == 'search' and app.keys.lookup('l', True, True) is None
    key('F8')
    v = app.search
    assert not v.drawer and not v.query.get_text()
    v.scope.set_active(1)
    v.query.set_text('Job timeout')
    assert app.ws.focus is worker
    v.pause.clicked()
    app.drop(worker)
    pump()
    assert app.search is v and worker not in v.rows and not v.hits and v.query.is_focus()
    key('Escape')
    release(v)
    assert not worker.live and app.ws.focus is api
    assert b'timeout' not in app.key_path.read_bytes()
    print('VP45_SEARCH_OK editor F8, 48 bindings, stale split released')
    api.term.feed(b'\r\nINFO [old.*] marker\r\n' + b'DEBUG padding\r\n' * 110)
    pump(.4)
    assert '[old.*]' not in visible(api)
    key('F8')
    v = app.search
    v.query.set_text('[OLD.*]')
    assert len(v.hits) == 1 and 'marker' in v.preview.get_text()
    api.term.feed(b'\r\n' + b'hit ' * 520 + b'\r\n')
    v.query.set_text('hit')
    wait(lambda: v.more and len(v.hits) == 500, 'bounded results, VTE wraps')
    v.switcher.clicked()
    pump(.3)
    assert len(v.store) == 500
    key('Shift_L', 'Return')
    assert v.index == 499
    app.window.resize(860, 325)
    pump(.3)
    text = v.preview.get_text()
    match = text.index('hit ') + 4 * v.index
    pos = v.preview.get_layout().index_to_pos(len(text[:match].encode()))
    adjustment = v.scroll.get_vadjustment()
    print('Long match: index Y, top, page size', pos.y // 1024, adjustment.get_value(), adjustment.get_page_size())
    assert adjustment.get_value() <= pos.y // 1024 <= adjustment.get_value() + adjustment.get_page_size()
    key('Escape')
    release(v)
    print('VP45_HISTORY_OK literal scrollback, soft wrap, 500 result ceiling, reverse wrap')

    # Keep one GTK loop alive across repeated destruction and late fade frames.
    import gc
    for i in range(24):
        key('F8')
        view = app.search
        assert view and view.query.is_focus()
        view.query.set_text('hit')
        if i % 2:
            view.switcher.clicked()
        pump(.08)
        assert view.hits and view.scroll.get_mapped()
        key('Escape')
        release(view)
        del view
        gc.collect()
    pump(2.5)
    print('PASS SEARCH 24 close cycles, list and preview, focus restored')


app = Desktop()
try:
    exercise()
finally:
    app.shutdown()
