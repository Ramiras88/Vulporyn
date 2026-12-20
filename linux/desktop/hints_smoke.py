"""XTest + real VTE. Run only as lab in a disposable offline LinuxLab keys guest."""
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
from vp_suggest import Options, enabled, profile_id
from vulporyn import Desktop

root = Path(tempfile.mkdtemp(dir='/home/lab'))
os.environ.update(XDG_CONFIG_HOME=str(root), HISTFILE='/dev/null', SHELL='/bin/bash')
context = GLib.MainContext.default()
keyboard = display.Display()
history = Path('/home/lab/.bash_history')
first = SSHProfile(Endpoint.parse('lab@127.0.0.1:22101'), 'fixture')
second = Endpoint.parse('lab@127.0.0.1:22102')
left_data = (b'git show --stat\ngit show --stat\ngit status\ngit switch dev\n'
             b'git login\ncat <<EOF\ngit switch hidden\nEOF\n')
right_data = b'docker ps\ngit show main\n'
chord = ('Control_L', 'space')


def stage(data):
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


def key(*names):
    codes = [keyboard.keysym_to_keycode(XK.string_to_keysym(n)) for n in names]
    assert all(codes)
    for code in codes:
        xtest.fake_input(keyboard, X.KeyPress, code)
    for code in reversed(codes):
        xtest.fake_input(keyboard, X.KeyRelease, code)
    keyboard.sync()
    pump()


def type_text(text):
    for c in text:
        key('space' if c == ' ' else c)


def click(widget, x=None, y=None):
    pointer = Gdk.Display.get_default().get_default_seat().get_pointer()

    def ready():
        if not widget.get_mapped() or widget.get_allocated_width() <= 1:
            return False
        _, left, top = app.window.get_window().get_origin()
        dx, dy = widget.translate_coordinates(app.window, x if x is not None else widget.get_allocated_width() // 2,
                                              y if y is not None else widget.get_allocated_height() // 2)
        xtest.fake_input(keyboard, X.MotionNotify, x=left + dx, y=top + dy)
        keyboard.sync()
        pump(.08)
        return x is not None or pointer.get_window_at_position()[0] == widget.get_event_window()

    wait(ready, 'Cinnamon pointer')
    for event in (X.ButtonPress, X.ButtonRelease):
        xtest.fake_input(keyboard, event, 1)
    keyboard.sync()
    pump()


def menu(title, *, option=False):
    click(app.chevron)
    wait(lambda: app.popup and app.popup.get_mapped(), 'menu')
    parent = app.popup
    if option:
        root_item = next(item for item in parent.get_children() if item.get_label() == 'Подсказки команд')
        parent = root_item.get_submenu()
    row = next(item for item in parent.get_children() if item.get_label() == title)
    if option:
        row.activate()
        app.popup.popdown()
        pump(.25)
        assert Options.load(app.suggest_path) == app.hints
        assert enabled(app.suggest_path) == app.suggestions
    else:
        parent.select_item(row)
        key('Return')


def raw(pane, name):
    # A binary single-byte barrier: NUL would end this session as well.
    wait(lambda: pane.monitor_route() and pane.term.is_focus(), 'managed master')
    dest = root / name
    pane.term.feed_child((f'unset HISTFILE; stty raw -echo; clear; '
                          f'dd bs=1 count=1 of={dest} status=none; exit\r').encode())
    wait(dest.exists, 'remote raw reader')
    return dest


def opened(grant=None, *, shortcut=chord):
    if shortcut:
        key(*shortcut)
    else:
        menu('Подсказки в строке…')
    wait(lambda: app.history and app.history.panel.get_mapped(), 'inline active')
    h = app.history
    assert h.inline and h.host == app.ws.focus.endpoint.label and not h.worker
    if grant is not None:
        assert h.state == 'ask' and not h.items
        click(h.grant if grant else h.cancel)
    wait(lambda: h.state == 'ready' and h.draft.is_focus() and h.geometry and h.line.get_mapped(), 'draft ready')
    pump()
    assert not h.draft.get_text() and app.bar.get_allocated_height() == 30
    h.proof = h.draft.get_buffer()
    if grant:
        assert not h.worker.is_alive() and h.worker.result is None and h.worker.child.poll() == 0
    else:
        assert not h.worker
    return h


def gone(h):
    assert app.history is None and h.state == 'off' and not h.items and not h.hits
    assert h.proof.get_length() == 0


def bounds(h):
    pump(.25)
    assert h.expanded and 1 <= sum(b.get_mapped() for b in h.buttons) <= 5
    t = h.origin.term
    for widget in (h.line, h.pick):
        x, y = widget.translate_coordinates(t, 0, 0)
        assert 0 <= x and x + widget.get_allocated_width() <= t.get_allocated_width(), 'horizontal clamp'
        assert 0 <= y and y + widget.get_allocated_height() <= t.get_allocated_height(), 'vertical clamp'


def exercise():
    app.window.present()
    app.window.resize(850, 530)
    local = app.ws.focus
    wait(lambda: app.window.is_active() and local.events.prompt and local.term.is_focus(), 'local prompt')
    assert not app.suggestions and app.hints == Options()
    menu('Включить подсказки', option=True)
    menu('От 4 символов', option=True)
    menu('Кнопка с числом вариантов', option=True)
    assert app.suggestions and app.hints.minimum == 4 and app.hints.count
    old = local.events.prompt
    marker = root / 'local'
    local.term.feed_child((f'function git {{ printf %s "$*" >{marker}; }}; PS1="lab> "\r').encode())
    wait(lambda: local.events.prompt and local.events.prompt != old and local.term.is_focus(), 'fresh Bash')
    pump()
    type_text('git')
    s = local.suggest
    assert not s.visible
    type_text(' s')
    wait(lambda: s.visible and s.badge_box, 'local count')
    x, y, w, h = s.badge_box
    click(local.term, x + w//2, y + h//2)
    wait(lambda: s.visible and s.expanded and s.box, 'local count click')
    assert 1 <= s.box[3] <= 5
    key('Down')
    key('Tab')
    assert not marker.exists()
    key('Return')
    wait(lambda: marker.exists() and marker.read_bytes() == b'show', 'only explicit Return')
    menu('Кнопка с числом вариантов', option=True)
    menu('От 2 символов', option=True)
    menu('Включить подсказки', option=True)
    assert not app.suggestions and app.hints == Options()
    print('PASS HINTS settings, local minimum, count click, Tab, explicit Return only')
    app.catalog_book().save(first)
    app.new(first)
    a = app.ws.focus
    left = raw(a, 'left')
    key(*chord)
    assert not app.history and not left.read_bytes()
    menu('Включить подсказки', option=True)
    menu('Отключить для этого профиля SSH', option=True)
    assert profile_id(a) in app.hints.muted
    key(*chord)
    assert not app.history
    menu('Отключить для этого профиля SSH', option=True)
    menu('Отключить в этой вкладке', option=True)
    key(*chord)
    assert not app.history
    menu('Отключить в этой вкладке', option=True)
    clips = [Gtk.Clipboard.get(atom) for atom in (Gdk.SELECTION_PRIMARY, Gdk.SELECTION_CLIPBOARD)]
    changes = []
    for clip in clips:
        clip.connect('owner-change', lambda *_: changes.append(1))
    h = opened(shortcut=None)
    type_text('git s')
    wait(lambda: h.ghost.get_mapped(), 'popular ghost')
    assert h.ghost.get_text() == 'tatus' and not h.badge.get_visible()
    key('Left')
    assert not h.ghost.get_visible()
    key('Right')
    key('Tab')
    key('Return')
    assert h.draft.get_text() == 'git s'
    key('Right')
    assert h.draft.get_text() == 'git status'
    key('Escape')
    gone(h)
    menu('История сервера', option=True)
    h = opened(False)
    assert 'git show --stat' not in dict(h.items) and 'vp_history_probe' not in sys.modules
    key('Escape')
    gone(h)
    print('PASS HINTS master, profile, tab, SSH popular, decline, no probe')
    menu('Кнопка с числом вариантов', option=True)
    stage(left_data)
    h = opened(True)
    assert h.items[:3] == (('git show --stat', 'История'), ('git switch dev', 'История'), ('git status', 'История'))
    worker = h.worker
    stage(right_data)
    type_text('git s')
    wait(lambda: h.badge.get_mapped(), 'SSH count')
    assert h.ghost.get_text() == 'how --stat'
    click(h.badge)
    bounds(h)
    key('Escape')
    assert h.draft.is_focus() and not h.expanded
    key(*chord)
    key('Down')
    key('Tab')
    assert h.draft.get_text() == 'git switch dev' and not h.expanded
    h.draft.set_text('STAT')
    h.draft.set_position(-1)
    key(*chord)
    click(h.more)
    assert h.details and h.hits[0][0] == 'git show --stat' and h.worker is worker
    click(h.buttons[0])
    assert h.draft.get_text() == 'git show --stat'
    key('x')
    assert h.draft.get_text() == 'git show --statx'
    code = keyboard.keysym_to_keycode(XK.string_to_keysym('Return'))
    xtest.fake_input(keyboard, X.KeyPress, code)
    keyboard.sync()
    pump()
    click(h.cancel)
    pump(.9)
    xtest.fake_input(keyboard, X.KeyRelease, code)
    keyboard.sync()
    pump()
    gone(h)
    assert not changes and not left.read_bytes()
    print('PASS HINTS one grant, ranked, count, list, details, click, edit, held Return, empty PTY and selections')
    menu('Сначала популярные', option=True)
    app.keys.assign('suggest', 'F9')
    h = opened(True, shortcut=('F9',))
    type_text('git s')
    assert h.hits[0][0] == 'git status'
    key('F9')
    bounds(h)
    app.split('horizontal', second)
    gone(h)
    b = app.ws.focus
    right = raw(b, 'right')
    app.window.resize(536, 332)
    pump(.45)
    app.change_hints(popular=False)
    h = opened(True, shortcut=('F9',))
    assert h.items == (('git show main', 'История'), ('docker ps', 'История'))
    type_text('git')
    key('F9')
    bounds(h)
    app.set_locked(app.ws.page, True)
    gone(h)
    app.set_locked(app.ws.page, False)
    key('F9')
    wait(lambda: app.history and app.history.state == 'ask', 'new grant')
    click(app.history.cancel)
    assert not app.history
    h = opened(True, shortcut=('F9',))
    app.change_hints(history=False)
    gone(h)
    key('F9')
    assert not app.history and not changes and not left.read_bytes() and not right.read_bytes()
    menu('История Bash…')
    assert app.history and not app.history.inline and app.history.state == 'ask'
    key('Escape')
    app.change_hints(history=True)
    h = opened(True, shortcut=('F9',))
    type_text('git')
    b.term.feed_child(b'Z')
    wait(lambda: not b.live and app.ws.focus is a and not app.history, 'SSH exit')
    gone(h)
    a.term.feed_child(b'A')
    wait(lambda: left.read_bytes() == b'A' and right.read_bytes() == b'Z', 'exact raw bytes')
    assert not changes and history.read_bytes() == right_data
    print('PASS HINTS priority, F9, narrow split, isolation, lock, disable, old command, disconnect, exact bytes')


stage(left_data)
app = Desktop()
try:
    exercise()
finally:
    app.shutdown()
    history.unlink(missing_ok=True)
    keyboard.close()
print('VP_HINTS_PASS')
