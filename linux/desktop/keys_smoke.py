"""Opt-in offline Mint snapshot: real XKB groups, XTest, GTK and VTE."""

import ctypes
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if not (sys.platform == 'linux' and os.getuid() == 1000 and os.uname().nodename == 'mint-lab'
        and Path('/etc/mint-lab').read_text().strip() == 'MINT_LAB_V1'
        and os.listdir('/sys/class/net') == ['lo'] and Path('/app/case').read_text().strip() == 'keys'):
    raise SystemExit('Use only a disposable offline Mint LinuxLab test snapshot')

from Xlib import XK, display

from vp_edit import Document
from vp_edit_ui import Editor
from vp_core import Shortcuts
from vp_gtk import Gdk, GLib, Gtk
from vulporyn import Desktop

root = Path(tempfile.mkdtemp(dir='/home/lab'))
os.environ['XDG_CONFIG_HOME'] = str(root)
context = GLib.MainContext.default()
x11 = ctypes.CDLL('libX11.so.6')
x11.XOpenDisplay.restype = ctypes.c_void_p
connection = ctypes.c_void_p(x11.XOpenDisplay(None))
assert connection


def pump(seconds=.10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not context.iteration(False):
            time.sleep(.005)


def wait(test, why):
    end = time.monotonic() + 8
    while not test():
        assert time.monotonic() < end, why
        pump(.04)


def layout(order, group):
    global active_group
    subprocess.run(['setxkbmap', '-option', '', '-layout', order], check=True)
    pump(.35)
    query = subprocess.check_output(['setxkbmap', '-query'], text=True)
    assert order in query.split(), query
    active_group = group


def key(*names):
    # Cinnamon can restore its own group between a switch and the first key.
    x11.XGrabServer(connection)
    try:
        assert x11.XkbLockGroup(connection, 0x0100, active_group)
        state = (ctypes.c_ubyte * 64)()
        assert x11.XkbGetState(connection, 0x0100, state) == 0
        assert state[0] == active_group, (active_group, list(state[:5]))
        for name in names:
            assert xtest.XTestFakeKeyEvent(connection, codes[name], 1, 0)
        for name in reversed(names):
            assert xtest.XTestFakeKeyEvent(connection, codes[name], 0, 0)
    finally:
        x11.XUngrabServer(connection)
        x11.XSync(connection, 0)
    pump()


def check_editor():
    # Exercise the actual modal GTK editor; replace only remote I/O.
    route = ('ssh', '-S', '/unused', 'sftp')
    pin = ('/unused', None)
    pane = SimpleNamespace(remote=route, live=True)
    panel = SimpleNamespace(pane=pane, app=app, edit_pin=lambda: pin, usable=lambda: False)
    with patch('vp_edit_ui.File.load', return_value=Document(None, b'')), \
            patch('vp_edit_ui.File.save', side_effect=lambda _, text: Document(None, text.encode())) as save:
        win = Editor(panel, 'fixture', pin, '/example')
        wait(lambda: win.doc and win.window.is_active() and win.view.is_focus(), 'editor focus')
        missed = []
        for order, group in layouts:
            layout(order, group)
            key('s')
            assert win.buffer.get_modified()
            expected = win.text()
            before = save.call_count
            key('Control_L', 's')
            wait(lambda: not win.busy, 'editor save')
            if save.call_count != before + 1 or win.doc.text != expected or win.buffer.get_modified():
                missed.append((order, group))
        layout('de', 0)
        key('s')
        before = save.call_count
        key('Control_L', 'Alt_R', 's')
        if save.call_count != before or not win.buffer.get_modified():
            missed.append('AltGr')
        win.buffer.set_modified(False)
        key('Escape')
        wait(lambda: not app.file_editor and app.window.is_active(), 'editor closed')
        return missed


layouts = [('us,ru', 0), ('us,ru', 1), ('ru,us', 0), ('ru,us', 1), ('ru', 0)]


def record(cmd, *names):
    e = app.editor
    row = next(r for r in e.rows.get_children() if r.cmd == cmd)
    e.rows.select_row(row)
    key('Return')
    assert e.recording and e.current() == cmd
    key(*names)
    assert e.note.get_mapped() and not e.note.get_layout().is_ellipsized(), e.note.get_text()
    return e.note.get_text()


def copy_or_pass(term, path, chord, payload):
    before = path.read_bytes()
    clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    clipboard.set_text('before', -1)
    term.select_all()
    assert term.get_has_selection()
    key(*chord)
    assert 'MARKER' in clipboard.wait_for_text() and path.read_bytes() == before
    term.unselect_all()
    key(*chord)
    assert path.read_bytes() == before + payload, (chord, path.read_bytes()[len(before):])


def remap(term, path):
    layout('de,ru', 0)
    before = path.read_bytes()
    key('Alt_R', 'q')
    assert path.read_bytes() == before + b'@'
    key('Control_L', 'Shift_L', 'comma')
    assert record('search', 'Control_L', 'Shift_L', 'z') == 'Занято: Исправить ввод RU → EN'
    assert app.keys.mapping['fix'] == 'Ctrl+Shift+Y'
    key('Escape')
    key('Escape')
    print('PASS KEYS DE primary QWERTZ and AltGr+Q')
    layout('ru,us', 0)
    copy_or_pass(term, path, ('Control_L', 'c'), b'\x03')
    key('Control_L', 'Shift_L', 'comma')
    e = app.editor
    assert record('selection', 'F8') == 'Сохранено'
    assert 'F8' == e.rows.get_selected_row().key_label.get_text()
    key('Escape')
    copy_or_pass(term, path, ('F8',), b'\x1b[19~')
    print('PASS KEYS selection Ctrl+C and F8: copy or pass to PTY')
    key('Control_L', 'Shift_L', 'comma')
    e = app.editor
    for combo, text in [(('F9',), 'F9'), (('Control_L', 'x'), 'Ctrl+X')]:
        hint = record('search', *combo)
        assert text in hint and 'Vulporyn' in hint and 'терминал' in hint, hint
        assert not e.recording and e.rows.get_selected_row().key_label.get_text() == text
    before = app.key_path.read_bytes()
    assert record('new', 'Control_L', 'x') == 'Занято: Поиск по выводу'
    assert e.recording and app.key_path.read_bytes() == before
    assert Shortcuts(app.key_path).index['Ctrl+X'] == 'search'
    assert app.keys.mapping['new'] == 'Ctrl+Shift+T'
    key('Escape')
    key('Escape')
    print('PASS KEYS RU capture F9/Ctrl+X, hint, visible owner, duplicate refused')
    before = path.read_bytes()
    for order, group in layouts:
        layout(order, group)
        key('Control_L', 'x')
        assert app.search and app.search.query.is_focus(), (order, group)
        key('Escape')
        assert not app.search and term.is_focus() and path.read_bytes() == before
    app.set_locked(app.ws.page, True)
    assert not term.get_input_enabled()
    key('Control_L', 'x')
    assert app.search
    key('Escape')
    key('Control_L', 'c')
    key('s')
    key('F8')
    app.set_locked(app.ws.page, False)
    key('s')
    assert path.read_bytes() == before + 'ы'.encode()
    print('PASS KEYS remapped search all groups; lock, no input replay')


def exercise():
    term = app.ws.focus.term
    app.window.present()
    wait(lambda: app.window.is_active() and app.ws.focus.ready(), 'local terminal')
    path = root / 'raw'
    term.feed_child(f'stty raw -echo; printf "MARKER"; cat > {path}\r'.encode())
    wait(path.exists, 'raw reader')
    pump(.6)
    seen = []
    term.connect('key-press-event', lambda _, ev: seen.append((ev.group, Gdk.keyval_name(ev.keyval))))
    failures = []
    for order, group in layouts:
        layout(order, group)
        seen.clear()
        before = path.stat().st_size
        key('s')
        ru = order.split(',')[group] == 'ru'
        assert seen[-1] == (group, 'Cyrillic_yeru' if ru else 's'), (order, group, seen)
        for name in ('c', 'x', 'o'):
            key('Control_L', name)
        key('F2')
        key('F8')
        raw = path.read_bytes()[before:]
        print('PTY', order, group, raw)
        expected = ('ы' if ru else 's').encode() + b'\x03\x18\x0f\x1bOQ\x1b[19~'
        if raw != expected:
            failures.append(('PTY', order, group, raw))
        key('Control_L', 'Shift_L', 'l')
        if app.search:
            key('Escape')
        else:
            failures.append(('search', order, group))
        key('Control_L', 'k')
        if app.manager:
            key('Escape')
        else:
            failures.append(('manager', order, group))
        key('Control_L', 'Shift_L', 'comma')
        if not app.editor:
            failures.append(('Ctrl+Shift+,', order, group))
        else:
            key('Escape')
    missed = check_editor()
    assert not failures and not missed, ('Desktop', failures, 'Ctrl+S', missed)
    print('PASS KEYS Ctrl+Shift+comma, search, manager, editor Ctrl+S, AltGr guard')
    remap(term, path)
    print('PASS KEYS')


app = Desktop()
try:
    xtest = ctypes.CDLL('libXtst.so.6')
    layout('us', 0)
    # Resolve positions once, before changing the layout (also works with RU alone).
    keyboard = display.Display()
    codes = {name: keyboard.keysym_to_keycode(XK.string_to_keysym(name))
             for name in [*'abcdefghijklmnopqrstuvwxyz', 'Control_L', 'Shift_L', 'Alt_L', 'Alt_R',
                          'F2', 'F8', 'F9', 'Escape', 'Return', 'comma', 'period']}
    assert all(codes.values())
    exercise()
finally:
    app.shutdown()
    x11.XCloseDisplay(connection)
