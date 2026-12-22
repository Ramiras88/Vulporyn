"""Focused offline Cinnamon test. Never run on a user's desktop or start a shell."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import patch

if not (__debug__ and sys.platform == 'linux' and os.getuid() == 1000
        and os.uname().nodename == 'mint-lab' and os.listdir('/sys/class/net') == ['lo']
        and Path('/etc/mint-lab').read_text().strip() == 'MINT_LAB_V1'
        and Path('/app/case').read_text().strip() == 'keys' and Path.home() == Path('/home/lab')):
    raise SystemExit('Disposable offline LinuxLab test snapshot required')

from Xlib import X, XK, display
from Xlib.ext import xtest
from vp_gtk import Gdk, GLib, Gtk
from vulporyn import Desktop, Pane
from test_updates import DATA, release
import vp_updates as u

keyboard = display.Display()
context = GLib.MainContext.default()


def pump(seconds=.15):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not context.iteration(False):
            time.sleep(.005)


def wait(test, why):
    end = time.monotonic() + 8
    while not test():
        assert time.monotonic() < end, why
        pump(.04)
    pump()


def key(name):
    code = keyboard.keysym_to_keycode(XK.string_to_keysym(name))
    assert code
    for action in (X.KeyPress, X.KeyRelease):
        xtest.fake_input(keyboard, action, code)
    keyboard.sync()
    pump(.4)


def geometry(panel):
    widget = panel.card
    # GTK maps an overlay before its first allocation under a busy compositor.
    wait(lambda: widget.get_mapped() and widget.get_allocated_width() > 1, 'card allocation')
    size = widget.get_allocated_width(), widget.get_allocated_height()
    x, y = widget.translate_coordinates(app.overlay, 0, 0)
    print('CARD', size, x, y, 'scale', widget.get_scale_factor())
    assert size == (254, 68) and x >= 0 and y >= 0
    assert x + size[0] == app.overlay.get_allocated_width() - 7
    assert y + size[1] == app.overlay.get_allocated_height() - 7
    assert app.bar.get_allocated_height() == 30


def source(url, *args):
    assert threading.current_thread() is not threading.main_thread()
    calls.append(url)
    if url == u.API + '/latest':
        return io.BytesIO(json.dumps(release(body='## Новости **GTK**')).encode())
    assert url.startswith(u.BASE)
    return io.BytesIO(DATA)


with tempfile.TemporaryDirectory(dir='/home/lab') as tmp, patch.object(Pane, 'spawn', lambda _: False), \
        patch.object(u, '_open', source):
    os.environ['XDG_CONFIG_HOME'] = tmp
    calls = []
    app = Desktop()
    term = app.ws.focus.term
    wait(lambda: app.window.is_active() and term.has_focus(), 'VTE focus')
    dims = term.get_column_count(), term.get_row_count()
    def over_chevron():
        _, left, top = app.window.get_window().get_origin()
        dx, dy = app.chevron.translate_coordinates(app.window, 12, 14)
        xtest.fake_input(keyboard, X.MotionNotify, x=left + dx, y=top + dy)
        keyboard.sync()
        pump(.08)
        pointer = Gdk.Display.get_default().get_default_seat().get_pointer()
        return pointer.get_window_at_position()[0] == app.chevron.get_event_window()

    wait(over_chevron, 'Cinnamon pointer')
    for action in (X.ButtonPress, X.ButtonRelease):
        xtest.fake_input(keyboard, action, 1)
    keyboard.sync()
    wait(lambda: app.popup and app.popup.get_mapped(), 'chevron')
    item, = [w for w in app.popup.get_children() if w.get_label() == 'Обновления…']
    app.popup.popdown()
    item.activate()
    pump()
    ui = app.updates
    assert not calls and ui.primary.has_focus()
    geometry(ui)
    key('Return')
    wait(lambda: ui.item and not ui.busy, 'manual')
    geometry(ui)
    assert dims == (term.get_column_count(), term.get_row_count())
    assert len(calls) == 1 and not ui.store.read().auto
    print('PASS manual, unchanged VTE', dims)
    x, y = ui.card.translate_coordinates(app.window, 0, 0)
    image = Gdk.pixbuf_get_from_window(app.window.get_window(), x-20, y-20, 284, 98)
    image.savev('/tmp/desktop.png', 'png', [], [])
    ui.more.clicked()
    pump()
    assert ui.auto.get_mapped() and 'Новости' in ui.notes.get_text()
    ui.auto.set_active(True)
    ui.skip.clicked()
    pump()
    assert not ui.card.get_visible() and term.has_focus() and ui.store.read().skip == 'v1.10.0'
    def tick():
        assert app.update_timer, 'no scheduled check in this session'
        timer = context.find_source_by_id(app.update_timer)
        assert timer is not None
        timer.set_ready_time(0)
        pump()
        wait(lambda: not ui.busy, 'deferred release check')

    tick()
    assert len(calls) == 2 and not ui.card.get_visible() and term.has_focus(), 'opt-in after opening menu'
    last = ui.store.read().last
    for delta, expected in [(86399, 2), (86400, 3), (86401, 3)]:
        with patch.object(u.time, 'time', return_value=last + delta):
            tick()
            assert len(calls) == expected and not ui.card.get_visible() and term.has_focus()
    print('PASS deferred after opening menu, day boundary, no duplicate')
    ui.open()
    ui.primary.clicked()
    wait(lambda: ui.item and not ui.busy, 'manual skipped')
    assert len(calls) == 4
    print('PASS skip, 24h, manual override')
    ui.primary.clicked()
    wait(lambda: ui.chooser and ui.chooser.get_mapped(), 'chooser')
    ui.chooser.response(Gtk.ResponseType.CANCEL)
    pump()
    assert len(calls) == 4 and not ui.busy
    ui.primary.clicked()
    wait(lambda: ui.chooser and ui.chooser.get_mapped(), 'chooser twice')
    ui.chooser.set_current_folder(tmp)
    wait(lambda: ui.chooser.get_current_folder() == tmp, 'selected')
    ui.chooser.response(Gtk.ResponseType.ACCEPT)
    wait(lambda: ui.path or ui.error, 'download')
    assert ui.path and ui.path.read_bytes() == DATA, ui.error
    assert 'без подписи' in ui.size.get_text().lower() and ui.primary.get_label() == 'Путь к файлу'
    ui.primary.clicked()
    pump()
    assert ui.saved.get_mapped() and ui.saved.get_text() == str(ui.path)
    print('PASS chooser cancel, download, path')
    key('Escape')
    key('Escape')
    assert term.has_focus() and not ui.card.get_visible()
    ui.store.change(skip='', last=0)
    tick()
    wait(lambda: ui.card.get_mapped(), 'auto notice')
    assert term.has_focus()
    app.window.resize(480, 300)
    pump(.5)
    geometry(ui)
    ui.more.clicked()
    pump()
    assert ui.card.get_allocated_height() <= app.overlay.get_allocated_height() - 7
    ui.auto.set_active(False)
    assert not app.update_timer and not ui.store.read().auto
    ui.close()
    ui.open()
    with patch.object(u, '_open', side_effect=OSError('private')):
        ui.primary.clicked()
        wait(lambda: ui.error, 'offline')
        assert ui.error == u.OFFLINE
    event = threading.Event()
    with patch.object(u, 'check', side_effect=lambda *args: event.wait(3) and u.select(release(), '1.0.0', u.package())):
        ui.primary.clicked()
        assert ui.busy
        ui.primary.clicked()
        event.set()
        pump(.35)
        assert not ui.item and not ui.busy
    assert not app.jobs and not app.ws.focus.pid
    print('PASS unfocused auto, narrow layout, offline and stale cancellation')
    from test_update_install import KIND, OLD, SAMPLE, TEST_PUBLIC, SIGNATURES, signed_release, install
    from vulporyn import run_desktop, VERSION
    folder = Path(tmp)
    target = folder / 'Vulporyn.AppImage'
    target.write_bytes(OLD)
    target.chmod(0o700)
    with patch('vp_update_key.PUBLIC_KEY', TEST_PUBLIC), patch.object(install, '_type2', return_value=True):
        def finish_download(kind):
            ui.close()
            ui.open()
            ui.kind = kind
            ui.item = u.select([signed_release(kind)], VERSION, kind, True)
            ui.draw()
            ui.primary.clicked()
            wait(lambda: ui.chooser and ui.chooser.get_mapped(), 'signed chooser')
            ui.chooser.set_current_folder(tmp)
            wait(lambda: ui.chooser.get_current_folder() == tmp, 'signed folder')
            replies = [io.BytesIO(SAMPLE), io.BytesIO(bytes.fromhex(SIGNATURES[kind]))]
            with patch.object(u, '_open', side_effect=replies) as transport:
                ui.chooser.response(Gtk.ResponseType.ACCEPT)
                wait(lambda: not ui.busy and ui.path, 'signed download')
                assert [call.args[0] for call in transport.call_args_list] == [ui.item.url, ui.item.url + '.sig']
            geometry(ui)
            assert 'Подпись' in ui.size.get_text() and ui.path.read_bytes() == SAMPLE
            return ui.path

        for kind in ('amd64.deb', 'linux-desktop.tar.gz', KIND):
            file = finish_download(kind)
            assert ui.primary.get_label() == 'Путь к файлу' and not ui.install.get_visible()
        print('PASS signed DEB/tar/unpacked manual only')
        file.unlink()
        with patch.object(install, '_running', install._pin(target)):
            file = finish_download(KIND)
            assert not ui.install.has_focus() and ui.install.get_mapped()
            assert ui.install.get_label() == 'Обновить при выходе'
            x, y = ui.card.translate_coordinates(app.window, 0, 0)
            image = Gdk.pixbuf_get_from_window(app.window.get_window(), x-20, y-20, 284, 98)
            image.savev('/tmp/desktop.png', 'png', [], [])
            ui.primary.clicked()  # stale activation cannot schedule
            assert not ui.pending
            ui.install.grab_focus()
            key('Return')
            assert ui.pending and not app.closed and target.read_bytes() == OLD
            key('Return')
            assert ui.pending and not app.closed
            ui.close()
            ui.open()
            geometry(ui)
            assert ui.undo.get_mapped()
            ui.undo.clicked()
            assert not ui.pending and target.read_bytes() == OLD
            ui.more.clicked()
            pump()
            assert ui.saved.get_mapped() and ui.saved.get_text() == str(file)
            ui.more.clicked()
            ui.install.clicked()
            with patch('vulporyn.alert', return_value=False):
                app.close_window()
            assert ui.pending and not app.closed and target.read_bytes() == OLD
            def ordinary_close():
                with patch('vulporyn.alert', return_value=True):
                    app.close_window()
                return False
            GLib.idle_add(ordinary_close)
            run_desktop(app)
            assert app.clean_exit and not ui.pending and target.read_bytes() == SAMPLE
            assert (folder / (target.name + '.previous-' + VERSION)).read_bytes() == OLD
            print('PASS signed AppImage, no repeat, undo, declined close, ordinary close swap + backup')
    pump()
    print('VP_UPDATES_PASS')