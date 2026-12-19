"""Opt-in disposable, offline LinuxLab only: real VTE PTYs, GTK and XTEST."""

import os
import sys
import tempfile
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

os.environ['XDG_CONFIG_HOME'] = tempfile.mkdtemp(dir='/home/lab')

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


def pointer(widget, x, y, button=0, drag=0):
    _, left, top = app.window.get_window().get_origin()
    dx, dy = widget.translate_coordinates(app.window, x, y)
    xtest.fake_input(keyboard, X.MotionNotify, x=left + dx, y=top + dy)
    keyboard.sync()
    pump(.08)
    if button:
        xtest.fake_input(keyboard, X.ButtonPress, button)
        if drag:
            for i in range(1, 6):
                xtest.fake_input(keyboard, X.MotionNotify, x=left + dx + drag * i // 5, y=top + dy)
                keyboard.sync()
                pump(.03)
        xtest.fake_input(keyboard, X.ButtonRelease, button)
        keyboard.sync()
        pump()


def menu(caption, context=False):
    tab = app.buttons[app.ws.page][0]
    widget = tab if context else app.chevron
    device = Gdk.Display.get_default().get_default_seat().get_pointer()

    def ready():
        pointer(widget, 12, 12)
        target = tab.get_window() if context else app.chevron.get_event_window()
        return device.get_window_at_position()[0] == target

    wait(ready, 'Cinnamon has not released pointer')
    pointer(widget, 12, 12, 3 if context else 1)
    assert app.popup and app.popup.get_mapped(), 'menu not visible'
    choices = [item for item in app.popup.get_children() if item.get_label() == caption]
    assert len(choices) == 1, 'missing menu action: ' + caption
    app.popup.select_item(choices[0])
    key('Return')
    wait(lambda: not app.popup.get_mapped(), 'menu did not close')


def exercise():
    wait(lambda: app.ws.focus.pid and app.window.is_active(), 'shell')
    page = app.ws.page
    app.split('horizontal')
    wait(lambda: page.current.pid and page.current.term.get_mapped(), 'mapped split')
    pump(.4)
    paths = [Path('/tmp/lock-first'), Path('/tmp/lock-second')]
    for i, (p, path) in enumerate(zip(page.panes, paths)):
        modes = r'\033[?1003h\033[?1006h' if i else ''
        p.term.feed_child(("seq 130; stty raw -echo; printf '\\033[H\\033[2JLOCKTEST\\r\\n" + modes
                           + "'; { while [ ! -f /tmp/lock-go ]; do sleep .05; done; "
                           + "printf 'Live output after lock\\r\\n' >/dev/tty; cat; } > "
                           + str(path) + "\r").encode())
    wait(lambda: all(path.exists() for path in paths), 'raw readers')
    pump(.25)
    tab = app.buttons[page][0]
    size = tab.get_allocated_width(), tab.get_allocated_height()
    menu('Только просмотр', True)
    assert all(not p.term.get_input_enabled() for p in page.panes)
    Path('/tmp/lock-go').touch()
    wait(lambda: all('Live output after lock' in str(p.term.get_text_format(Vte.Format.TEXT))
                     for p in page.panes), 'live output frozen')
    assert size == (tab.get_allocated_width(), tab.get_allocated_height()) and size[1] == 30
    assert 'Только просмотр' in tab.get_tooltip_text()
    clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    for p, path in zip(page.panes, paths):
        term = p.term
        term.grab_focus()
        pump()
        assert term.is_focus() and app.ws.focus is p
        clipboard.set_text('blocked', -1)
        key('x')
        assert app.note and app.note.get_mapped(), 'no feedback'
        key('Return')
        key('Control_L', 'c')
        key('Control_L', 'v')
        key('Shift_L', 'Insert')
        pointer(term, 21, 40, 2)
        pointer(term, 42, 52, 1)
        pointer(term, 45, 54, 4)
        assert not path.read_bytes(), ('PTY leak', path.read_bytes())
        adj = term.get_vadjustment()
        assert adj.get_value() < adj.get_upper() - adj.get_page_size(), 'wheel did not scroll'
        adj.set_value(adj.get_upper())
        pump()
        # Reflow after search can leave different initial rows in each split.
        text = term.get_text_format(Vte.Format.TEXT)
        row = (text if isinstance(text, str) else text[0]).splitlines().index('LOCKTEST')
        pointer(term, 3, row * term.get_char_height() + 8, 1, term.get_char_width() * 8)
        assert term.get_has_selection(), ('no mouse selection', path, path.read_bytes())
        key('Control_L', 'c')
        copied = clipboard.wait_for_text()
        print('X11 selection', path, repr(copied[:80]))
        assert 'LOCKTEST' in copied, (path, copied[:80])
        key('Control_L', 'Shift_L', 'l')
        wait(lambda: app.search and app.search.query.is_focus(), 'search')
        key('l')
        wait(lambda: app.search.hits, 'no hits')
        key('Escape')
        assert not path.read_bytes(), ('selection/search leaked', path.read_bytes())
    key('x')
    pump(.2)
    x, y = app.bar.translate_coordinates(app.window, 0, 0)
    Gdk.pixbuf_get_from_window(app.window.get_window(), x, y, app.overlay.get_allocated_width(),
                               app.overlay.get_allocated_height() + 30).savev('/tmp/desktop.png', 'png', [], [])
    wait(lambda: not app.note, 'feedback never expires')
    assert all(not path.read_bytes() for path in paths)
    menu('Снять блокировку')
    assert all(p.term.get_input_enabled() for p in page.panes)
    key('z')
    assert [path.read_bytes() for path in paths] == [b'', b'z'], [p.read_bytes() for p in paths]
    print('PASS LOCK PTY two raw readers, X11 clipboard, mouse 1003/1006, scroll, search, zero bytes, unlock z only', size)


def drop_uri(ssh, path):
    # External URI source in a second GTK window, real Xdnd and Shift+drop.
    origin = Gtk.Window(transient_for=app.window)
    btn = Gtk.Button(label='URI')
    origin.add(btn)
    origin.set_default_size(110, 75)
    origin.move(5, 65)
    btn.drag_source_set(Gdk.ModifierType.BUTTON1_MASK,
                        [Gtk.TargetEntry.new('text/uri-list', 0, 1)], Gdk.DragAction.COPY)
    btn.connect('drag-data-get', lambda w, ctx, data, *a: data.set_uris([path.as_uri()]))
    began, reviews = [], []
    btn.connect('drag-begin', lambda *_: began.append(1))
    origin.show_all()
    pump(.4)
    _, x, y = origin.get_window().get_origin()
    x, y = x + 45, y + 30
    _, left, top = app.window.get_window().get_origin()
    dx, dy = ssh.term.translate_coordinates(app.window, 400, 76)
    shift = keyboard.keysym_to_keycode(XK.string_to_keysym('Shift_L'))

    def reject():
        for dlg in Gtk.Window.list_toplevels():
            if isinstance(dlg, Gtk.MessageDialog) and dlg.get_visible():
                reviews.append(dlg.get_property('text'))
                dlg.response(Gtk.ResponseType.NO)
        return True

    timer = GLib.timeout_add(35, reject)
    for modified in (False, True):
        xtest.fake_input(keyboard, X.MotionNotify, x=x, y=y)
        xtest.fake_input(keyboard, X.ButtonPress, 1)
        for i in range(1, 21):
            if modified and i == 6:
                xtest.fake_input(keyboard, X.KeyPress, shift)
            xtest.fake_input(keyboard, X.MotionNotify, x=x + (left + dx - x) * i // 20,
                             y=y + (top + dy - y) * i // 20)
            keyboard.sync()
            pump(.04)
        pump(.2)
        xtest.fake_input(keyboard, X.ButtonRelease, 1)
        keyboard.sync()
        pump(.25)
        if modified:
            xtest.fake_input(keyboard, X.KeyRelease, shift)
            keyboard.sync()
        pump(.4)
    GLib.source_remove(timer)
    origin.destroy()
    assert len(began) == 2, began
    assert not reviews and not app.jobs, reviews
    print('PASS LOCK Xdnd plain/Shift no review or write')


def loopback():
    from unittest.mock import patch
    from vp_core import Endpoint, SSHProfile
    from vp_files import Job

    root = Path(os.environ['XDG_CONFIG_HOME'])
    src, dst = root / 'src', root / 'dst'
    src.mkdir()
    dst.mkdir()
    name = 'example.txt'
    (src / name).write_bytes(b'allow only after unlock')
    profile = SSHProfile(Endpoint.parse('lab@127.0.0.1:22101'), color='rose')
    app.new(profile)
    page, ssh = app.ws.page, app.ws.focus
    wait(ssh.ready, 'first master')
    app.new(Endpoint.parse('lab@127.0.0.1:22102'))
    other = app.ws.focus
    wait(other.ready, 'second master')
    app.pick_tab(page)
    pump(.3)
    menu('Только просмотр')
    tab = app.buttons[page][0]
    assert tab.get_style_context().has_class('profile-rose')
    dialogs = []

    def cancel_picker():
        for dlg in Gtk.Window.list_toplevels():
            if isinstance(dlg, Gtk.FileChooserDialog) and dlg.get_visible():
                dialogs.append(dlg.get_title())
                dlg.response(Gtk.ResponseType.CANCEL)
        return True

    timer = GLib.timeout_add(45, cancel_picker)
    app.run('upload')
    GLib.source_remove(timer)
    try:
        drop_uri(ssh, src / name)
    finally:
        assert not dialogs, dialogs
    app.window.present()
    pump(.25)
    ssh.files()
    wait(lambda: ssh.panel and not ssh.panel.loading, 'initial list')
    ssh.panel.open(str(src))
    wait(lambda: not ssh.panel.loading and ssh.panel.rows, 'list over SFTP')
    ssh.panel.tree.grab_focus()
    ssh.panel.cursor(0)
    pump()
    key('F4')
    assert not app.file_editor, 'editor opened with a locked SSH master'
    app.toggle_compact()
    right = app.compact.sides[1]
    wait(lambda: right.usable() and right.rows, 'compact list over SFTP')
    assert right.pane is ssh and right.edit_target(0)
    app.pick_tab(app.ws.owner(other))
    right.edit_file(0)
    assert not app.file_editor, 'unlocked tab edited a locked panel'
    tr = app.transfers
    with patch('vp_files.alert', return_value=True) as confirm:
        right.receive((other, str(src), (name,)), str(dst))
        tr.submit(ssh, str(src), (name,), other, str(dst))
        job = Job(None, str(src), (name,), ssh, str(dst))
        tr.pause(job)
        tr.resume(job)
        assert job in tr.paused and not tr.pending and not list(dst.iterdir())
        confirm.assert_not_called()
        tr.paused.remove(job)
        app.compact.close()
        app.pick_tab(page)
        menu('Снять блокировку', True)
        tr.submit(other, str(src), (name,), ssh, str(dst))
        assert tr.pending
        app.set_locked(page, True)
        assert not page.locked
        wait(lambda: not tr.pending, 'relay after unlock')
        assert (dst / name).read_bytes() == (src / name).read_bytes()
    print('PASS LOCK SSH two masters, list, compact, F4, relay both ways, resume, real copy after unlock')


def manual_master():
    from unittest.mock import patch

    page, origin = app.ws.page, app.ws.focus
    wait(origin.ready, 'manual shell')
    origin.term.feed_child(b'ssh lab-one\r')
    wait(lambda: origin.foreground()[0], 'manual master')
    key = origin.foreground()[0]
    app.open_sessions(origin, key)
    wait(lambda: app.sessions and not app.sessions.busy, 'manual session list')
    app.sessions.open_tab()
    borrowed = app.ws.focus
    wait(borrowed.ready, 'borrowed SSH')
    assert borrowed is not origin and borrowed.socket == key and origin.socket is None
    app.set_locked(page, True)
    assert page.locked and app.ws.focus is borrowed
    root = Path(os.environ['XDG_CONFIG_HOME'])
    src, dst = root / 'manual-src', root / 'manual-dst'
    src.mkdir()
    dst.mkdir()
    name = 'shared.txt'
    (src / name).write_bytes(b'manual lock')
    borrowed.files()
    panel = borrowed.panel
    wait(lambda: not panel.loading, 'borrowed list')
    panel.open(str(src))
    wait(lambda: not panel.loading and panel.edit_target(0), 'borrowed edit target')
    panel.edit_file(0)
    assert not app.file_editor
    with patch('vp_files.alert', return_value=True) as confirm:
        app.transfers.submit(None, str(src), (name,), borrowed, str(dst))
        confirm.assert_not_called()
        assert not app.jobs and not list(dst.iterdir())
        app.set_locked(page, False)
        app.transfers.submit(None, str(src), (name,), borrowed, str(dst))
        wait(lambda: not app.jobs, 'manual upload after unlock')
        assert (dst / name).read_bytes() == (src / name).read_bytes()
    print('PASS LOCK MANUAL uncached master, borrowed SFTP edit/upload refused, fresh upload after unlock')


def retry_close():
    from vp_core import Endpoint

    # No listener on this loopback port: a real OpenSSH error leaves the retry bar.
    app.new(Endpoint.parse('lab@127.0.0.1:22109'))
    page, pane = app.ws.page, app.ws.focus
    wait(lambda: pane.retry_bar and pane.retry_bar.get_mapped(), 'interrupted SSH')
    app.set_locked(page, True)
    close, = [w for w in pane.retry_bar.get_children() if isinstance(w, Gtk.Button) and w.get_label() == '×']
    close.clicked()
    assert page.locked and app.ws.owner(pane) is page and pane.retry_bar
    menu('Ручное переподключение SSH')
    assert not app.reconnect_policy.enabled() and not pane.retry_bar and not pane.retry_button
    assert pane.live and page.locked and app.ws.owner(pane) is page
    app.set_locked(page, False)
    assert not pane.term.get_input_enabled() and pane.live
    app.close_page(page)
    assert not pane.live and page not in app.ws.pages
    print('PASS LOCK RETRY OpenSSH error, close refused, disable cleared bar, explicit close after unlock')


def run(test):
    global app
    app = Desktop()
    try:
        test()
    finally:
        app.shutdown()


try:
    run(exercise)
finally:
    run(loopback)
run(manual_master)
run(retry_close)
