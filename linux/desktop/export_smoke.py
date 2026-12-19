"""Genuine XTest → Nemo. Only in a throwaway offline LinuxLab snapshot."""

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if not (sys.platform == 'linux' and os.getuid() == 1000 and os.uname().nodename == 'mint-lab'
        and Path('/etc/mint-lab').read_text().strip() == 'MINT_LAB_V1'
        and os.listdir('/sys/class/net') == ['lo'] and Path('/app/case').is_file()):
    raise SystemExit('Use only a disposable offline Mint LinuxLab test snapshot')

import gi

gi.require_version('Wnck', '3.0')
from gi.repository import Wnck
from Xlib import X, display
from Xlib.ext import xtest
from vp_gtk import Gdk, GLib, Gtk
from vulporyn import Desktop
from vp_export import XDS

os.environ['XDG_CONFIG_HOME'] = tempfile.mkdtemp(dir='/home/lab')
x = display.Display()
screen = Wnck.Screen.get_default()
root = Gdk.get_default_root_window()
width, height = root.get_width(), root.get_height()


def spin(seconds=.1):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not GLib.MainContext.default().iteration(False):
            time.sleep(.005)


def snap():
    Gdk.pixbuf_get_from_window(root, 0, 0, width, height).savev('/tmp/desktop.png', 'png', [], [])


def wait(test, why):
    end = time.monotonic() + 8
    while time.monotonic() < end:
        spin(.04)
        result = test()
        if result:
            return result
    snap()
    raise AssertionError(why)


def nemo():
    screen.force_update()
    return next((w for w in screen.get_windows() if dest.name in w.get_name()), None)


def move(a, b):
    xtest.fake_input(x, X.MotionNotify, x=int(a), y=int(b))
    x.sync()
    spin(.025)


def observe(tree, ctx):
    offers.append([a.name() for a in ctx.list_targets()])
    print('Drag targets', offers[-1])
    # Read the property from a second X client, after GTK has flushed its write.
    ctx.get_source_window().get_display().sync()
    win = x.create_resource_object('window', ctx.get_source_window().get_xid())
    prop = win.get_full_property(x.intern_atom(XDS), X.AnyPropertyType)
    probes.append(prop.value if prop else None)
    print('Offer probe', probes[-1])
    ctx.connect('drop-performed', lambda c, t: print('Drop', c.get_selected_action()))


def drag(index, accept, names, intervene=None, failure=False):
    dialogs = []
    errors = []
    before = list(dest.iterdir())

    def reply():
        for dlg in Gtk.Window.list_toplevels():
            if not isinstance(dlg, Gtk.MessageDialog) or not dlg.get_visible():
                continue
            msg = dlg.get_property('secondary-text') or ''
            if failure and dlg.get_property('text') == 'Копирование остановлено':
                errors.append(msg)
                dlg.response(Gtk.ResponseType.CLOSE)
                continue
            for widget in dlg.get_message_area().get_children():
                if isinstance(widget, Gtk.ScrolledWindow):
                    msg = widget.get_child().get_child().get_text()
            print('Review:', msg)
            valid = (dlg.get_response_for_widget(dlg.get_default_widget()) == Gtk.ResponseType.NO
                     and all(t in msg for t in ('lab-one', str(src), str(dest), *names))
                     and list(dest.iterdir()) == before and not app.jobs)
            dialogs.append(valid)
            if intervene and valid:
                intervene()
            if accept and valid and len(names) == 2:
                spin(.8)
                snap()
            dlg.response(Gtk.ResponseType.YES if accept and valid else Gtk.ResponseType.NO)
        return True

    timer = GLib.timeout_add(75, reply)
    try:
        _, a, b = view.tree.get_bin_window().get_origin()
        rect = view.tree.get_background_area(Gtk.TreePath.new_from_indices([index]), None)
        sx, sy = a + 118, b + rect.y + rect.height // 2
        nx, ny, nw, nh = window.get_geometry()
        ex, ey = nx + nw - 115, ny + nh - 130
        move(sx, sy)
        spin(.2)
        xtest.fake_input(x, X.ButtonPress, 1)
        x.sync()
        spin(.15)
        try:
            for i in range(1, 36):
                move(sx + (ex - sx) * i / 35, sy + (ey - sy) * i / 35)
            spin(.3)
            assert not dialogs and not app.jobs and list(dest.iterdir()) == before
        finally:
            xtest.fake_input(x, X.ButtonRelease, 1)
            x.sync()
        wait(lambda: dialogs, 'no export review')
        if failure:
            wait(lambda: errors, 'missing failure alert')
            assert len(errors) == 1 and 'Тип выбранного объекта изменился' in errors[0], errors
        spin(.35)
        assert dialogs == [True] and not app.drag, dialogs
        assert offers[-1] == ['application/x-vulporyn-files', XDS], offers
        assert probes[-1] and b'/' not in probes[-1] and all(n.encode() not in probes[-1] for n in names)
        if not accept or intervene or failure:
            assert not app.jobs and list(dest.iterdir()) == before
    finally:
        GLib.source_remove(timer)


src = Path(tempfile.mkdtemp(dir='/tmp', prefix='SFTP-'))
dest = Path(tempfile.mkdtemp(dir='/home/lab', prefix='Nemo Тест # '))
item = src / 'данные 1.bin'
folder = src / 'Каталог'
folder.mkdir()
(folder / 'empty').mkdir()
child = folder / 'nested'
data, nested = os.urandom(133123), os.urandom(4231)
item.write_bytes(data)
child.write_bytes(nested)
app = Desktop()
pane = app.ws.focus
wait(pane.ready, 'shell')
pane.term.feed_child(b'ssh lab-one\r')
wait(lambda: pane.foreground()[0] and pane.sync_files() and pane.remote, 'SSH login')
pane.files()
view = pane.panel
view.open(str(src))
wait(lambda: not view.loading and view.path == str(src), 'SFTP listing')
assert [r[0] for r in view.rows] == [folder.name, item.name]
app.window.unmaximize()
app.window.resize(width // 2 - 8, 530)
spin(.4)
app.window.move(width // 2, 105)
spin(.5)
subprocess.Popen(['nemo', str(dest)])
window = wait(nemo, 'Nemo did not open')
window.unmaximize()
spin(.4)
mask = Wnck.WindowMoveResizeMask
window.set_geometry(Wnck.WindowGravity.STATIC, mask.X | mask.Y | mask.WIDTH | mask.HEIGHT,
                    6, 104, width // 2 - 18, 535)
spin(1.2)
app.window.move(width // 2, 105)
spin(.5)
print('XTest Nemo', tuple(window.get_geometry()), 'Vulporyn', app.window.get_position())
snap()
offers, probes = [], []
view.tree.connect('drag-begin', observe)
drag(1, False, [item.name])
assert not list(dest.iterdir()) and not app.transfers.history
print('PASS cancel: no writes, no queued jobs')


def lock_cycle():
    app.set_locked(app.ws.page, True)
    app.set_locked(app.ws.page, False)


epoch = app.ws.lock_epoch
drag(1, True, [item.name], lock_cycle)
assert app.ws.lock_epoch > epoch and not app.ws.page.locked and not app.transfers.history
print('PASS stale affirmative after lock + unlock: no files, no job')
view.toggle(0)
view.toggle(1)
drag(0, True, [folder.name, item.name])
wait(lambda: not app.jobs, 'download')
assert (dest / item.name).read_bytes() == data and (dest / folder.name / child.name).read_bytes() == nested
assert (dest / folder.name / 'empty').is_dir() and len(list(dest.iterdir())) == 2
assert item.read_bytes() == data and child.read_bytes() == nested
print('PASS EXPORT XTest SFTP → Nemo, multi + tree, byte exact', len(data), len(nested))
view.select_all(clear=True)
app.toggle_compact()
wait(lambda: app.compact and all(side.usable() for side in app.compact.sides), 'two panels')
local, view = app.compact.sides
assert not local.direct_save and view.pane is pane and view.path == str(src)
view.tree.connect('drag-begin', observe)
spin(.4)
existing = dest / item.name
existing.write_bytes(b'local conflict')
drag(1, True, [item.name])
wait(lambda: app.transfers.card, 'conflict')
assert existing.read_bytes() == b'local conflict' and len(app.jobs) == 1
app.transfers.keep.clicked()
wait(lambda: not app.jobs, 'keep both')
copy, = [f for f in dest.iterdir() if f.is_file() and f != existing]
assert copy.read_bytes() == data and item.read_bytes() == data
assert existing.read_bytes() == b'local conflict' and len(app.transfers.history) == 2
print('PASS EXPORT compact conflict: existing untouched, kept both, queue and source intact')
app.toggle_compact()
for i in range(12):
    (src / f'entry-{i:02}').write_bytes(b'test')
pane.files()
view = pane.panel
view.open(str(src))
wait(lambda: view.usable() and len(view.rows) == 14, 'large listing')
view.tree.connect('drag-begin', observe)
view.select_all()
view.cursor(0)
spin(.35)
drag(0, False, [row[0] for row in view.rows])
assert len(app.transfers.history) == 2
print('PASS EXPORT scrollable review, full group declined')
view.select_all(clear=True)
changed = src / 'entry-00'
changed.rename(src / 'old')
changed.mkdir()
drag(1, True, [changed.name], failure=True)
assert app.transfers.history[0][0] == 'Ошибка' and not (dest / changed.name).exists()
assert changed.is_dir() and (src / 'old').read_bytes() == b'test'
print('PASS EXPORT changed source type: queue failed before writing')
window.minimize()
spin(.4)
app.shutdown()
