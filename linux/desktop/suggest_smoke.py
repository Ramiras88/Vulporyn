"""Opt-in offline Mint snapshot: real XKB groups, XTest, GTK and VTE."""

import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

if not (sys.platform == 'linux' and os.getuid() == 1000 and os.uname().nodename == 'mint-lab'
        and Path('/etc/mint-lab').read_text().strip() == 'MINT_LAB_V1'
        and os.listdir('/sys/class/net') == ['lo'] and Path('/app/case').read_text().strip() == 'keys'):
    raise SystemExit('Use only a disposable offline Mint LinuxLab test snapshot')

from Xlib import X, XK, display
from Xlib.ext import xtest

from vp_gtk import Gdk, GdkPixbuf, GLib, Gtk
from vulporyn import Desktop

from vp_core import Endpoint, Shortcuts
from vp_suggest import ROW, enabled

root = Path(tempfile.mkdtemp(dir='/home/lab'))
os.environ.update(XDG_CONFIG_HOME=str(root), HISTFILE='/dev/null', SHELL='/bin/bash')
context = GLib.MainContext.default()
keyboard = display.Display()
chord = ('Control_L', 'space')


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


def key(*names):
    codes = [keyboard.keysym_to_keycode(XK.string_to_keysym(n)) for n in names]
    assert all(codes), names
    for code in codes:
        xtest.fake_input(keyboard, X.KeyPress, code)
    for code in reversed(codes):
        xtest.fake_input(keyboard, X.KeyRelease, code)
    keyboard.sync()
    pump(.09)


def type_text(text):
    for c in text:
        key('space' if c == ' ' else c)


def prompt(pane):
    wait(lambda: pane.pid and pane.event_fd is not None and pane.events.editing
         and pane.events.prompt and pane.term.has_focus(), 'local prompt')
    pump(.18)


def setup(pane, cmd):
    old = pane.events.prompt
    pane.term.feed_child(cmd.encode() + b'\r')
    wait(lambda: pane.events.prompt != old, 'new cycle')
    prompt(pane)


proofs = []


def snapshot(pane, height):
    t = pane.term
    x, y = t.translate_coordinates(app.window, 0, 0)
    proofs.append(Gdk.pixbuf_get_from_window(app.window.get_window(), x, y,
                                              min(600, t.get_allocated_width()), height))
    proof = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 600,
                                 sum(p.get_height() + 6 for p in proofs))
    proof.fill(0x273149ff)
    top = 0
    for p in proofs:
        p.copy_area(0, 0, p.get_width(), p.get_height(), proof, 0, top)
        top += p.get_height() + 6
    proof.savev('/tmp/desktop.png', 'png', [], [])


def toggle_menu(title):
    term = app.ws.focus.term

    def open_menu(_term, event):
        if event.keyval == Gdk.KEY_F8:
            app.menu(event)
            return True
        return False

    handler = term.connect('key-press-event', open_menu)
    key('F8')
    term.disconnect(handler)
    wait(lambda: app.popup and app.popup.get_mapped(), 'menu')
    toggle = next(item for item in app.popup.get_children() if item.get_label() == title)
    if title == 'Подсказки команд':
        toggle = next(item for item in toggle.get_submenu().get_children() if item.get_label() == 'Включить подсказки')
    toggle.activate()
    app.popup.popdown()
    pump(.35)


def raw_reader(pane, name):
    dest = root / name
    # Unhandled Ctrl+Space can produce NUL, which Bash read -N ignores.
    # A binary sink and a final NUL barrier prove the observation is exact.
    pane.term.feed_child(f'stty raw -echo; cat >{dest}\r'.encode())
    wait(dest.exists, name)
    key(*chord)
    assert not dest.stat().st_size, name
    type_text('git s')
    key(*chord)
    assert not pane.suggest or (not pane.suggest.visible and not pane.suggest.prefix)
    pane.term.feed_child(b'X\x00')
    wait(lambda: dest.read_bytes().endswith(b'X\x00'), name)
    assert dest.read_bytes() == b'git sX\x00', name
    print('PASS SUGGEST zero shortcut bytes', name)


def denied(a):
    for reader in ('-s', '-e', ''):
        dest = root / ('reader' + reader)
        a.term.feed_child((f': >{dest}; IFS= read {reader} -r x; printf %s "$x" >{dest}').encode())
        pump(.2)
        seen = []

        def transition(term, event):
            if event.keyval == Gdk.KEY_Return:
                seen.append((a.events.editing, a.suggest.clean))
                app.run('suggest')
            return False

        handler = a.term.connect('key-press-event', transition)
        key('Return')
        a.term.disconnect(handler)
        assert seen == [(False, False)], seen
        wait(dest.exists, 'reader')
        type_text('git s')
        key(*chord)
        assert not a.suggest.visible and not a.suggest.prefix
        a.term.feed_child(b'X\r')
        wait(lambda: dest.stat().st_size, 'fresh bytes')
        assert dest.read_bytes() == b'git sX', reader
        prompt(a)
    print('PASS SUGGEST immediate Enter, read -s / read -e / read')
    raw_reader(a, 'local-raw')
    app.new()
    b = app.ws.focus
    prompt(b)
    b.term.feed_child(b'ssh lab-one\r')
    wait(lambda: b.foreground()[0], 'manual SSH master')
    pump(.5)
    raw_reader(b, 'manual-ssh')
    # Managed SSH now has its own explicit draft when enabled (hints_smoke).
    # The disabled binding must still not leak NUL to its raw reader.
    toggle_menu('Подсказки команд')
    assert not app.suggestions
    app.new(Endpoint.parse('lab@127.0.0.1:22102'))
    c = app.ws.focus
    wait(lambda: c.ready() and c.term.has_focus(), 'managed SSH')
    pump(.5)
    raw_reader(c, 'managed-ssh')


def exercise():
    a = app.ws.focus
    app.window.present()
    wait(lambda: app.window.is_active() and a.ready(), 'local terminal')
    pump(.5)
    assert hasattr(a, 'suggest') and a.suggest, 'missing Bash suggestion gate'
    prompt(a)
    s = a.suggest
    assert not app.suggestions and not enabled(app.suggest_path)
    marker = root / 'result'
    setup(a, f'function git {{ printf "%s" "$*" >{marker}; }}; PS1="test> "')
    type_text('git s')
    key(*chord)
    assert not s.visible and not s.prefix
    key('Control_L', 'u')
    key('Return')
    pump(.25)
    toggle_menu('Подсказки команд')
    assert app.suggestions and enabled(app.suggest_path)
    setup(a, ':')
    with patch('os.tcgetpgrp', wraps=os.tcgetpgrp) as fg, patch('os.write', wraps=os.write) as writes:
        key('g')
        assert not s.visible
        type_text('it s')
        assert not fg.called and not writes.called, 'no PTY probes or writes on typing'
    wait(lambda: s.visible, 'ghost after git s')
    assert not s.expanded and s.suffix == 'tatus'
    snapshot(a, 100)
    key('Right')
    assert not marker.exists() and not s.visible
    key('Return')
    wait(marker.exists, 'explicit Return')
    assert marker.read_bytes() == b'status', marker.read_bytes()
    print('PASS SUGGEST ghost, persisted opt-in, explicit Return only')

    marker.unlink()
    prompt(a)
    type_text('git s')
    wait(lambda: s.visible, 'before Ctrl+Space')
    key(*chord)
    wait(lambda: s.expanded and s.visible, 'Ctrl+Space list')
    assert s.index == 0 and s.box
    key('Down')
    assert s.index == 1 and s.suffix == 'how'
    key('Tab')
    assert not marker.exists() and not s.visible
    key('Return')
    wait(marker.exists, 'explicit Return after Tab')
    assert marker.read_bytes() == b'show', marker.read_bytes()
    marker.unlink()
    prompt(a)
    app.keys.assign('suggest', 'F9')
    assert Shortcuts(app.key_path).lookup('F9') == 'suggest'
    type_text('git ')
    key('F9')
    key('Up')
    assert s.expanded and s.index == len(s.prefix.matches) - 1 and s.box[-1] > 0
    snapshot(a, 280)
    key('Escape')
    assert not s.visible and not s.prefix
    key('Control_L', 'u')
    setup(a, 'bind \'"\\C-i":"TAB"\'')
    type_text('git s')
    key('Tab')
    key('Return')
    wait(marker.exists, 'ordinary Tab')
    assert marker.read_bytes() == b'sTAB', marker.read_bytes()
    marker.unlink()
    app.keys.assign('suggest', 'Ctrl+Space')
    print('PASS SUGGEST list, Tab, normal Tab, Escape, remap and scroll')

    prompt(a)
    setup(a, 'shopt -s nocasematch')
    for stale, expected in [(b'\x15git S', b'S'), (b'\x15git a', b'a'), (b'x\x1b[D', b'sx')]:
        type_text('git s')
        wait(lambda: s.visible, 'before stale edit')
        # Bypass GTK: the display cursor still matches the expected cell.
        a.term.feed_child(stale)
        pump(.2)
        assert s.visible
        key('Right')
        assert not marker.exists() and not s.visible
        key('Return')
        wait(marker.exists, 'unchanged stale line')
        assert marker.read_bytes() == expected, marker.read_bytes()
        marker.unlink()
        prompt(a)
    print('PASS SUGGEST stale same size, case and midline refused in Bash')
    setup(a, 'false')
    setup(a, f'printf %s "$?" >{marker}')
    assert marker.read_bytes() == b'1'
    setup(a, 'false | true')
    setup(a, f'printf %s "${{PIPESTATUS[*]}}" >{marker}')
    assert marker.read_bytes() == b'1 0', marker.read_bytes()
    marker.unlink()
    type_text('git s')
    key('Left')
    key('Right')
    key(*chord)
    assert not s.prefix and not s.visible
    key('Return')
    wait(marker.exists, 'unchanged after movement')
    assert marker.read_bytes() == b's'
    marker.unlink()
    prompt(a)
    type_text('git s')
    key(*chord)
    assert s.visible and s.expanded
    key('Return')
    wait(marker.exists, 'Return never accepts')
    assert marker.read_bytes() == b's'
    marker.unlink()
    prompt(a)
    type_text('git s')
    app.set_locked(app.ws.page, True)
    key(*chord)
    key('Right')
    app.set_locked(app.ws.page, False)
    assert not s.visible and not s.prefix
    key('Return')
    wait(marker.exists, 'locked line')
    assert marker.read_bytes() == b's'
    prompt(a)
    setup(a, "printf '\\e[?1049h'")
    type_text('git s')
    key(*chord)
    assert not s.visible and not s.prefix
    key('Control_L', 'u')
    setup(a, "printf '\\e[?1049l'")
    print('PASS SUGGEST status, PIPESTATUS, movement, Return, lock, alternate')
    toggle_menu('Без подсказок в этой области')
    assert s.muted and enabled(app.suggest_path)
    setup(a, ':')
    type_text('git s')
    key(*chord)
    assert not s.prefix and not s.visible
    key('Control_L', 'u')
    app.window.resize(540, 340)
    pump(.4)
    app.split('horizontal')
    b = app.ws.focus
    prompt(b)
    setup(b, r"PS1='dev> '; printf '%s\n' {1..100}")
    type_text('git ')
    key(*chord)
    wait(lambda: b.suggest.visible and b.suggest.expanded, 'narrow split')
    x, y, w, h = b.suggest.anchor()
    left, top, size, rows, first = b.suggest.box
    assert 0 <= left < left + size <= b.term.get_allocated_width() < 357
    assert 0 <= top < top + 8 + rows * ROW <= y
    snapshot(b, b.term.get_allocated_height())
    assert s.muted and not s.visible and app.bar.get_allocated_height() == 30
    print('PASS SUGGEST bottom, narrow, independent mute', b.suggest.box, 'cursor', x, y)
    key('Escape')
    key('Control_L', 'u')
    setup(b, ':')
    marker.unlink()
    setup(b, f'function git {{ printf "%s" "$*" >{marker}; }}; '
             'printf -v PS1 \'%*s\' "$((COLUMNS - 8))" ""')
    for popup in (False, True):
        type_text('git s')
        pump(.2)
        x, y, w, h = b.suggest.anchor()
        assert x + w <= b.term.get_allocated_width() < x + w * len(b.suggest.suffix)
        assert not b.suggest.visible, 'partial ghost must stay hidden'
        if popup:
            key(*chord)
            wait(lambda: b.suggest.expanded and b.suggest.visible, 'popup without inline room')
            key('Tab')
        else:
            key('Right')
        assert not marker.exists()
        key('Return')
        wait(marker.exists, 'near right edge')
        assert marker.read_bytes() == (b'status' if popup else b's'), marker.read_bytes()
        marker.unlink()
        prompt(b)
    print('PASS SUGGEST right edge: partial ghost hidden, Right native, popup Tab still works')
    setup(b, "PS1='dev> '")
    denied(b)


app = Desktop()
try:
    exercise()
finally:
    app.shutdown()
    keyboard.close()