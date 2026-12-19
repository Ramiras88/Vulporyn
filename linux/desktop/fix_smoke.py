"""Opt-in offline Mint snapshot: real XKB groups, XTest, GTK and VTE."""

import ctypes
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if not (sys.platform == 'linux' and os.getuid() == 1000 and os.uname().nodename == 'mint-lab'
        and Path('/etc/mint-lab').read_text().strip() == 'MINT_LAB_V1'
        and os.listdir('/sys/class/net') == ['lo'] and Path('/app/case').read_text().strip() == 'keys'):
    raise SystemExit('Use only a disposable offline Mint LinuxLab test snapshot')

from Xlib import XK, display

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


chord = ('Control_L', 'Shift_L', 'y')


def pending(pane, name, text, left=0):
    marker = root / name
    data = f"printf %s '{text}' >{marker}"
    if left:
        left += len(str(marker)) + 3
    pane.term.feed_child(data.encode() + b'\x1b[D' * left)
    pump(.25)
    assert not marker.exists()
    return marker


def accept(marker, expected):
    assert not marker.exists(), 'unexpected execution'
    key('Return')
    wait(marker.exists, 'explicit Return')
    assert marker.read_text() == expected, marker.name
    pump(.15)


def denied_reader(pane, name, mode):
    dest = root / name
    pane.term.feed_child((f': >{dest}; IFS= read {mode} -r x; printf %s "$x" >{dest}\r').encode())
    wait(dest.exists, name)
    pump(.15)
    key(*chord)
    pane.term.feed_child(b'fresh\r')
    wait(lambda: dest.stat().st_size, name)
    assert dest.read_bytes() == b'fresh', name
    pump(.2)


def denied_raw(pane, name):
    dest = root / name
    pane.term.feed_child((f'stty raw -echo; : >{dest}; while IFS= read -r -N1 ch; do '
                          f'printf %s "$ch" >>{dest}; done\r').encode())
    wait(dest.exists, name)
    key(*chord)
    assert not dest.stat().st_size, name
    pane.term.feed_child(b'X')
    pump(.25)
    assert dest.read_bytes() == b'X', name
    print('PASS FIX zero shortcut bytes', name)


def exercise():
    a = app.ws.focus
    app.window.present()
    wait(lambda: app.window.is_active() and a.ready(), 'local terminal')
    pump(.4)
    print('READLINE', a.events.editing, Path(f'/proc/{a.pid}/wchan').read_text(),
          a.term.get_cursor_position(), a.term.get_vadjustment().get_upper())
    changes = []
    owners = [Gtk.Clipboard.get(atom) for atom in (Gdk.SELECTION_PRIMARY, Gdk.SELECTION_CLIPBOARD)]
    for owner in owners:
        owner.connect('owner-change', lambda *_: changes.append(1))
    marker = pending(a, 'first', 'вщслук зы')
    layout('ru', 0)
    key(*chord)
    assert not changes and app.bar.get_allocated_height() == 30
    w = app.window.get_window()
    Gdk.pixbuf_get_from_window(w, 0, 0, w.get_width(), w.get_height()).savev('/tmp/desktop.png', 'png', [], [])
    accept(marker, 'docker ps')
    print('PASS FIX physical Ctrl+Shift+Y in Russian, explicit Return only')
    layout('us,ru', 1)
    marker = pending(a, 'middle', 'docker дщпы api', 4)
    key(*chord)
    a.term.feed_child(b'!')
    accept(marker, 'docker logs! api')
    marker = pending(a, 'upper', 'жЁЖЭХЪБЮ,./?аб')
    key(*chord)
    accept(marker, ';~:"{}<>,./?f,')
    print('PASS FIX mixed, cursor before suffix, shifted punctuation')
    layout('us', 0)
    marker = pending(a, 'locked', 'ф')
    app.set_locked(app.ws.page, True)
    key(*chord)
    app.set_locked(app.ws.page, False)
    accept(marker, 'ф')
    a.term.feed_child(b"printf '\\e[?1049h'\r")
    pump(.3)
    marker = pending(a, 'alternate', 'ф')
    key(*chord)
    accept(marker, 'ф')
    a.term.feed_child(b"printf '\\e[?1049l'\r")
    pump(.3)
    marker = pending(a, 'original', 'пше ыефегы')
    app.split('horizontal')
    b = app.ws.focus
    wait(lambda: b.ready() and b.term.has_focus(), 'split')
    changed = pending(b, 'split', 'пше ыефегы')
    app.keys.assign('fix', 'F9')
    key('F9')
    accept(changed, 'git status')
    app.keys.assign('fix', 'Ctrl+Shift+Y')
    app.ws.page.current = a
    app.activate()
    pump()
    accept(marker, 'пше ыефегы')
    assert not changes
    print('PASS FIX lock, alternate, split, F9, no auto-change or clipboard writes')
    denied_reader(a, 'secret', '-s')
    denied_reader(a, 'normal', '')
    denied_reader(a, 'readline', '-e')
    print('PASS FIX read -s / ordinary read / read -e fresh input only')
    # A VTE-queued Return can precede PS0. The very next shortcut must not
    # leave bytes for the incoming reader, even if the UI hasn't run its FIFO watch.
    dest = root / 'immediate'
    a.term.feed_child(f'IFS= read -rs x; printf %s "$x" >{dest}'.encode())
    pump(.15)
    seen = []

    def transition(term, event):
        if Gdk.keyval_name(event.keyval) == 'Return':
            seen.append(a.events.editing)
            app.run('fix')
        return False

    handler = a.term.connect('key-press-event', transition)
    key('Return')
    a.term.disconnect(handler)
    assert seen == [False], seen
    key(*chord)
    a.term.feed_child(b'fresh\r')
    wait(dest.exists, 'immediate read')
    assert dest.read_bytes() == b'fresh'
    pump(.2)
    dest = root / 'continued'
    a.term.feed_child(f"printf %s 'first\rф' >{dest}".encode())
    pump(.3)
    key(*chord)
    accept(dest, 'first\nф')
    dest = root / 'multi'
    a.term.feed_child(f"\x1b[200~printf %s 'ф\nф' >{dest}\x1b[201~".encode())
    pump(.3)
    key(*chord)
    accept(dest, 'ф\nф')
    print('PASS FIX immediate Enter, continuation prompt, multiline paste')
    dest = root / 'foreground'
    a.term.feed_child(f'stty raw -echo; cat >{dest}\r'.encode())
    wait(lambda: dest.exists() and os.tcgetpgrp(a.term.get_pty().get_fd()) != a.pid, 'foreground job')
    key(*chord)
    a.term.feed_child(b'X')
    pump(.2)
    assert dest.read_bytes() == b'X'
    print('PASS FIX foreground raw cat')
    app.ws.page.current = b
    app.activate()
    pump()
    dest = root / 'login'
    b.term.feed_child((f'ssh -o "ProxyCommand=sleep 2" lab-one; '
                       f'IFS= read -rs x; printf %s "$x" >{dest}\r').encode())
    wait(lambda: b.foreground()[0] is False, 'SSH login')
    key(*chord)
    wait(lambda: b.foreground()[0] is None, 'SSH login exited')
    pump(.2)
    b.term.feed_child(b'fresh\r')
    wait(dest.exists, 'fresh after login')
    assert dest.read_bytes() == b'fresh'
    print('PASS FIX pending SSH, no replay after exit')
    pump(.2)
    denied_raw(b, 'bash-raw')
    app.new(program='/bin/sh')
    c = app.ws.focus
    wait(lambda: c.ready() and c.term.has_focus(), 'sh')
    denied_reader(c, 'unsupported', '')
    print('PASS FIX sh fresh input only')
    app.new()
    d = app.ws.focus
    wait(lambda: d.ready() and d.term.has_focus(), 'manual SSH')
    d.term.feed_child(b'ssh lab-one\r')
    wait(lambda: d.foreground()[0], 'manual SSH master')
    pump(.4)
    denied_raw(d, 'manual-ssh')
    from vp_core import Endpoint
    app.new(Endpoint.parse('lab@127.0.0.1:22102'))
    e = app.ws.focus
    wait(lambda: e.ready() and e.term.has_focus(), 'managed SSH')
    pump(.5)
    denied_raw(e, 'managed-ssh')
    print('PASS FIX')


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