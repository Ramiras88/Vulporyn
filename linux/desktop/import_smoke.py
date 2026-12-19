"""Disposable LinuxLab only. Real GTK, XTest and unbuffered Bash PTYs; no network."""

import os
import sys
import tempfile
import time
from pathlib import Path

if not (sys.platform == 'linux' and os.getuid() == 1000 and os.uname().nodename == 'mint-lab'
        and Path('/etc/mint-lab').read_text().strip() == 'MINT_LAB_V1'
        and os.listdir('/sys/class/net') == ['lo'] and Path('/app/case').read_text().strip() == 'keys'):
    raise SystemExit('Use only a disposable offline Mint LinuxLab test snapshot')

from Xlib import X, XK, display
from Xlib.ext import xtest
from vp_core import Endpoint, SSHBook, SSHProfile, profile_file
from vp_gtk import Gdk, GdkPixbuf, GLib, Gtk
from vulporyn import Desktop

root = Path(tempfile.mkdtemp(dir='/home/lab'))
os.environ['XDG_CONFIG_HOME'] = str(root)
path = profile_file()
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


def key(*names, hold=.01):
    codes = [keyboard.keysym_to_keycode(XK.string_to_keysym(n)) for n in names]
    for code in codes:
        xtest.fake_input(keyboard, X.KeyPress, code)
    keyboard.sync()
    pump(hold)
    for code in reversed(codes):
        xtest.fake_input(keyboard, X.KeyRelease, code)
    keyboard.sync()
    pump()


def click(button):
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


def capture():
    pump(.3)
    x, y = app.bar.translate_coordinates(app.window, 0, 0)
    return Gdk.pixbuf_get_from_window(app.window.get_window(), x, y,
                                      app.overlay.get_allocated_width(),
                                      app.overlay.get_allocated_height() + 30)


def proof(*pictures):
    out = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8,
                               max(p.get_width() for p in pictures), sum(p.get_height() for p in pictures))
    out.fill(0x101421ff)
    y = 0
    for pic in pictures:
        pic.copy_area(0, 0, pic.get_width(), pic.get_height(), out, 0, y)
        y += pic.get_height()
    out.savev('/tmp/desktop.png', 'png', [], [])


def raw(pane, name):
    # Bash itself remains the foreground receiver. Record each byte, including CR.
    dest = root / name
    pane.term.feed_child((f'stty raw -echo; : >{dest}; while IFS= read -r -N1 ch; do '
                          f'printf %s "$ch" >>{dest}; done\r').encode())
    wait(dest.exists, 'raw reader')
    return dest


def choose(manager, path=None):
    click(manager.import_button)
    dialog = manager.chooser
    assert dialog.get_modal() and dialog.get_local_only() and not dialog.get_select_multiple()
    wait(dialog.is_active, 'native file chooser')
    if path is None:
        key('Escape')
    else:
        assert dialog.set_filename(str(path))
        wait(lambda: dialog.get_filename() == str(path), 'chooser selection')
        pump(.25)
        dialog.response(Gtk.ResponseType.OK)
    wait(lambda: manager.chooser is None and app.window.is_active(), 'back from chooser')
    pump(.4)
    return manager.preview


def fits(manager, *widgets):
    w, h = app.overlay.get_allocated_width(), app.overlay.get_allocated_height()
    for widget in (manager.panel, *widgets):
        x, y = widget.translate_coordinates(app.overlay, 0, 0)
        a, b = widget.get_allocated_width(), widget.get_allocated_height()
        if not (widget.get_mapped() and 0 <= x <= w-a and 0 <= y <= h-b and min(a, b) > 10):
            proof(capture())
            raise AssertionError((widget, widget.get_mapped(), x, y, a, b, w, h))
    print('PASS FRAME', w, h, manager.panel.get_allocated_width(), manager.panel.get_allocated_height())


def exercise():
    pane = app.ws.focus
    app.window.present()
    app.window.resize(850, 530)
    wait(lambda: pane.command_target() and app.window.is_active(), 'local terminal')
    data = raw(pane, 'input')
    book = SSHBook(path)
    book.save(SSHProfile(Endpoint.parse('dev@dev.example'), 'dev-box', 'Работа'))
    before = book.path.read_bytes()
    source = root / 'config'
    source.write_text('Host web-prod\n User ops\n HostName web.example\n Port 2222\n'
                      'Host backup\n User sync\n HostName 192.0.2.24\n'
                      'Host dev-box\n User dev\n HostName dev.example\n'
                      'Host staging\n User qa\n HostName stage.example\n'
                      'Host db-internal\n User db\n HostName db.example\n ProxyJump jump\n'
                      'Host files\n User ops\n IdentityFile HIDDEN\nHost no-user\n')
    invalid = root / 'unsupported'
    invalid.write_text('Host hidden\nMatch exec HIDDEN\n')
    pictures = []
    for mode in ('palette', 'drawer', 'catalog'):
        app.ssh(view=mode)
        manager = app.manager
        pump(.4)
        assert manager.query.is_focus() and manager.add.get_mapped()
        assert hasattr(manager, 'import_button'), 'missing manager import entry'
        assert manager.import_button.get_mapped() and app.bar.get_allocated_height() == 30
        fits(manager, manager.import_button, manager.add)
        if mode == 'palette':
            assert choose(manager) is None
            assert choose(manager, invalid) is None
            assert manager.error.get_visible() and 'Match' in manager.error.get_text()
            assert 'HIDDEN' not in manager.error.get_text()
            click(manager.add)
            assert manager.editing and not manager.import_button.get_mapped()
            key('Escape')
        view = choose(manager, source)
        assert view and view.tree.is_focus() and not view.expanded
        assert view.model.selected == {0, 1, 3} and view.group.get_active_text() == 'OpenSSH'
        assert view.filename.get_text() == 'config'
        fits(manager, view.tree, view.save, view.group, view.mode)
        if mode == 'palette':
            pictures.append(capture())
            proof(*pictures)
        key('space')
        assert view.model.selected == {1, 3}
        view.group.set_active(1)
        for _ in range(4):
            key('Down')
        assert view.index == 4 and 'ProxyJump' in view.message.get_text()
        key('space')
        key('Return')
        key('Control_L', 'n')
        assert manager.preview is view and not manager.editing and view.model.selected == {1, 3}
        click(view.mode)
        assert view.expanded and view.index == 4 and view.group.get_active_text() == 'Работа'
        assert 'ProxyJump' in view.reason.get_text() and view.address.get_text() == 'db@db.example'
        assert view.filename.get_text() == 'config' and view.model.selected == {1, 3}
        if mode == 'palette':
            pictures.append(capture())
            proof(*pictures)
            app.window.resize(480, 300)
            wait(lambda: app.overlay.get_allocated_width() == 480, 'narrow width')
            pump(.5)
            pictures.append(capture())
            proof(*pictures)
            fits(manager, view.tree, view.mode, view.save, view.group, view.reason)
            # Details must not describe a row scrolled out of the shrunken list.
            start, end = view.tree.get_visible_range()
            assert start.get_indices()[0] <= view.index <= end.get_indices()[0], (
                'selection outside viewport', start.to_string(), end.to_string(), view.index)
        click(view.mode)
        assert not view.expanded and view.index == 4 and view.model.selected == {1, 3}
        assert view.filename.get_text() == 'config' and view.group.get_active_text() == 'Работа'
        fits(manager, view.tree, view.mode, view.save)
        click(view.bulk)
        assert not view.model.selected and not view.save.get_sensitive()
        click(view.bulk)
        assert view.model.selected == {0, 1, 3}
        view.tree.grab_focus()
        key('Down')
        assert 'ключ' in view.message.get_text() and 'HIDDEN' not in view.message.get_text()
        key('space')
        assert view.model.selected == {0, 1, 3, 5}
        key('Down')
        key('space')
        assert 'Не указан User' in view.message.get_text() and 6 not in view.model.selected
        assert book.path.read_bytes() == before and not data.read_bytes()
        if mode == 'catalog':
            click(view.save)
            after = SSHBook(path)
            assert [p.name for p in after.items] == ['dev-box', 'web-prod', 'backup', 'staging', 'files']
            assert all(p.group == 'Работа' and not p.key for p in after.items)
            assert b'HIDDEN' not in book.path.read_bytes() and manager.current().name == 'web-prod'
        else:
            if mode == 'drawer':
                click(view.cancel)
            else:
                key('Escape')
            assert book.path.read_bytes() == before
        assert manager.preview is None and manager.view == mode and manager.import_button.is_focus()
        key('Escape')
        assert not app.manager and pane.term.is_focus() and app.ws.focus is pane and pane.live
        assert len(app.ws.pages) == len(app.ws.page.panes) == 1 and not data.read_bytes()
        print('PASS MODE', mode, 'no PTY input, no connect, focus restored')
        app.window.resize(850, 530)
        pump(.4)
    # Exercise a stale successful-looking selection against a newly written book.
    app.ssh(view='palette')
    pump(.4)
    manager = app.manager
    source.write_text('User qa\nHost ' + ' '.join(f'n{i}' for i in range(4096)))
    view = choose(manager, source)
    assert len(view.model.selected) == 4096
    key('End')
    assert view.index == 4095
    click(view.bulk)
    key_before = book.path.read_bytes()
    assert not view.model.selected and not view.save.get_sensitive()
    view.tree.grab_focus()
    key('space')
    assert view.model.selected == {4095}
    other = SSHBook(path)
    other.set_view('drawer')
    assert key_before != other.snapshot
    click(view.save)
    assert manager.preview is view and manager.error.get_visible() and 'изменен' in manager.error.get_text()
    assert book.path.read_bytes() == other.snapshot and not data.read_bytes()
    key('Escape')
    key('Escape')
    assert not app.manager and pane.term.is_focus()
    print('PASS IMPORT chooser cancel, invalid, compact, details, narrow, opt-in, saved selection, 4096, stale')


app = Desktop()
try:
    exercise()
finally:
    app.shutdown()
