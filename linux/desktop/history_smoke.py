"""Synthetic SSH history proof; only in LinuxLab's disposable offline keys guest."""
import os
import sys
import tempfile
import time
from pathlib import Path

if not (__debug__ and sys.platform == 'linux' and os.getuid() == 1000 and os.uname().nodename == 'mint-lab'
        and Path('/etc/mint-lab').read_text().strip() == 'MINT_LAB_V1'
        and os.listdir('/sys/class/net') == ['lo'] and Path('/app/case').read_text().strip() == 'keys'
        and Path.home() == Path('/home/lab') and Path.home().resolve() == Path.home()):
    raise SystemExit('Use only a disposable offline Mint LinuxLab test snapshot')

from Xlib import X, XK, display
from Xlib.ext import xtest
from vp_gtk import Gdk, GLib, Gtk
from vp_core import Endpoint, SSHProfile
from vulporyn import Desktop

root = Path(tempfile.mkdtemp(dir='/home/lab'))
os.environ.update(XDG_CONFIG_HOME=str(root), HISTFILE='/dev/null', SHELL='/bin/bash')
context = GLib.MainContext.default()
keyboard = display.Display()
history = Path('/home/lab/.bash_history')
left_data = (b'#1740000000\nsystemctl status nginx\n ls -la\ngit status --short\nls --token hidden\n'
             b'journalctl -u nginx\ngit status --short\ncat <<EOF\nls /srv\nEOF\n')
right_data = b'docker ps\nls -la /srv\n'


def stage(data):
    # Both loopback daemons use the same synthetic lab account. Replace the
    # fixture atomically between requests; never read an existing user file.
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as fresh:
        fresh.write(data)
    os.replace(fresh.name, history)


def pump(seconds=.12):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not context.iteration(False):
            time.sleep(.005)


def wait(test, why):
    end = time.monotonic() + 12
    while not test():
        assert time.monotonic() < end, why
        pump(.04)


def click(widget):
    device = Gdk.Display.get_default().get_default_seat().get_pointer()

    def ready():
        if not widget.get_mapped() or widget.get_allocated_width() <= 12:
            return False
        _, x, y = app.window.get_window().get_origin()
        dx, dy = widget.translate_coordinates(app.window, 12, 12)
        xtest.fake_input(keyboard, X.MotionNotify, x=x + dx, y=y + dy)
        keyboard.sync()
        pump(.08)
        return device.get_window_at_position()[0] == widget.get_event_window()

    wait(ready, 'Cinnamon pointer')
    for event in (X.ButtonPress, X.ButtonRelease):
        xtest.fake_input(keyboard, event, 1)
    keyboard.sync()
    pump()


def key(*names):
    codes = [keyboard.keysym_to_keycode(XK.string_to_keysym(n)) for n in names]
    for code in codes:
        xtest.fake_input(keyboard, X.KeyPress, code)
    for code in reversed(codes):
        xtest.fake_input(keyboard, X.KeyRelease, code)
    keyboard.sync()
    pump()


def raw(pane, name):
    wait(lambda: pane.monitor_route() and pane.term.is_focus(), 'managed master')
    dest = root / name
    pane.term.feed_child((f'unset HISTFILE; stty raw -echo; clear; : >{dest}; '
                          f'while IFS= read -r -N1 ch; do printf %s "$ch" >>{dest}; '
                          'if [[ $ch == Z ]]; then exit; fi; done\r').encode())
    wait(dest.exists, 'remote raw reader')
    return dest


def menu(*, save=False, absent=False):
    click(app.chevron)
    rows = [item for item in app.popup.get_children() if item.get_label() == 'История Bash…']
    if absent:
        assert not rows
    else:
        assert len(rows) == 1
    if save or absent:
        app.popup.popdown()
        pump()
        return rows[0] if rows else None
    app.popup.select_item(rows[0])
    key('Return')
    wait(lambda: app.history and app.history.panel.get_mapped(), 'history prompt')
    h = app.history
    assert h.state == 'ask' and not h.worker and not h.items and not h.draft.get_mapped()
    assert h.host == app.ws.focus.endpoint.label and app.bar.get_allocated_height() == 30
    # Inspect the original buffer, not a disposed GTK widget after close.
    h.proof_buffer = h.draft.get_buffer()
    return h


def load(expected='ready'):
    h = menu()
    click(h.grant)
    wait(lambda: h.state not in ('ask', 'loading'), 'history response')
    assert h.state == expected, h.state
    assert not h.worker.is_alive() and h.worker.child.poll() is not None
    assert h.worker.result is None
    if expected == 'ready':
        wait(lambda: h.draft.get_mapped() and h.draft.is_focus(), 'draft focus')
        assert not h.draft.get_text() and not h.hits
    return h


def cleared(h):
    assert app.history is None and h.state == 'off' and not h.items and not h.hits
    assert h.proof_buffer.get_length() == 0


def exercise():
    app.window.present()
    app.window.resize(850, 530)
    wait(lambda: app.ws.focus.command_target() and app.window.is_active(), 'local shell')
    menu(absent=True)
    first = SSHProfile(Endpoint.parse('lab@127.0.0.1:22101'), 'fixture')
    second = Endpoint.parse('lab@127.0.0.1:22102')
    app.new(first)
    a = app.ws.focus
    left = raw(a, 'left')
    assert 'vp_history' not in sys.modules and 'vp_history_probe' not in sys.modules
    h = menu()
    click(h.cancel)
    cleared(h)
    assert 'vp_history_probe' not in sys.modules and not left.read_bytes()
    print('PASS HISTORY lazy, exact endpoint, decline, no probe')
    clips = [Gtk.Clipboard.get(atom) for atom in (Gdk.SELECTION_PRIMARY, Gdk.SELECTION_CLIPBOARD)]
    changes = []
    for clip in clips:
        clip.connect('owner-change', lambda *_: changes.append(1))
    h = load()
    assert h.items == ('git status --short', 'journalctl -u nginx', 'systemctl status nginx')
    for letter in 'tat':
        key(letter)
    assert h.hits == ('git status --short', 'systemctl status nginx')
    key('Down')
    key('Tab')
    assert h.draft.get_text() == 'systemctl status nginx'
    key('x')
    assert h.draft.get_text() == 'systemctl status nginxx'
    key('Return')
    key('Control_L', 'a')
    key('Control_L', 'c')
    h.draft.set_text('nginx')
    pump()
    click(h.buttons[0])
    assert h.draft.get_text() == 'journalctl -u nginx'
    code = keyboard.keysym_to_keycode(XK.string_to_keysym('Return'))
    xtest.fake_input(keyboard, X.KeyPress, code)
    keyboard.sync()
    pump()
    click(h.cancel)
    pump(.9)
    xtest.fake_input(keyboard, X.KeyRelease, code)
    keyboard.sync()
    pump()
    cleared(h)
    assert not changes and not left.read_bytes() and history.read_bytes() == left_data
    print('PASS HISTORY mux, filtering, substring, Tab/click, edit, held Enter, PTY and selections empty')
    h = load()
    h.draft.set_text('nginx')
    app.split('horizontal', second)
    b = app.ws.focus
    cleared(h)
    right = raw(b, 'right')
    stage(right_data)
    h = load()
    assert h.items == ('ls -la /srv', 'docker ps') and h.route[0] != a.socket
    h.draft.set_text('nginx')
    assert not h.hits
    h.draft.set_text('docker')
    key('Tab')
    assert h.draft.get_text() == 'docker ps'
    app.set_locked(app.ws.page, True)
    cleared(h)
    menu(absent=True)
    app.set_locked(app.ws.page, False)
    assert not app.history and not left.read_bytes() and not right.read_bytes()
    print('PASS HISTORY split, port isolation, lock, no restoration')
    stage(b'  hidden\n#1234567890\nls --token hidden\n')
    h = load('empty')
    key('Escape')
    cleared(h)
    history.unlink()
    h = load('unavailable')
    key('Escape')
    cleared(h)
    stage(right_data)
    stale = menu(save=True)
    h = load()
    h.draft.set_text('docker')
    b.term.feed_child(b'Z')
    wait(lambda: not b.live and app.ws.focus is a and not app.history, 'SSH exit')
    cleared(h)
    app.split('horizontal', second)
    c = app.ws.focus
    third = raw(c, 'replacement')
    stale.activate()
    pump()
    assert not app.history and not third.read_bytes()
    assert right.read_bytes() == b'Z' and not left.read_bytes()
    a.term.feed_child(b'A')
    c.term.feed_child(b'C')
    wait(lambda: left.read_bytes() == b'A' and third.read_bytes() == b'C', 'fresh markers')
    pump()
    assert left.read_bytes() == b'A' and third.read_bytes() == b'C' and right.read_bytes() == b'Z'
    assert history.read_bytes() == right_data
    print('PASS HISTORY empty, missing, disconnect, replacement, exact PTY bytes')
    h = load()
    app.shutdown()
    cleared(h)
    print('VP_HISTORY_PASS')


stage(left_data)
app = Desktop()
try:
    exercise()
finally:
    app.shutdown()
    history.unlink(missing_ok=True)
