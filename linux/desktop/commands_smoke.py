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
from vp_commands import Library
from vp_gtk import Gdk, GdkPixbuf, GLib, Gtk
from vulporyn import Desktop

root = Path(tempfile.mkdtemp(dir='/home/lab'))
os.environ['XDG_CONFIG_HOME'] = str(root)
path = root / 'vulporyn/commands.v1'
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


def open_palette():
    key('Control_L', 'Shift_L', 'b')
    assert app.commands and app.commands.query.is_focus()
    return app.commands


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


def visible_controls(v, *controls):
    w, h = v.frame.get_allocated_width(), v.frame.get_allocated_height()
    fx, fy = v.frame.translate_coordinates(app.overlay, 0, 0)
    print('FRAME', w, h, fx, fy, 'overlay', app.overlay.get_allocated_width(), app.overlay.get_allocated_height(), 'preferred',
          tuple(v.panel.get_preferred_height_for_width(w)), 'scroll', v.frame.get_vadjustment().get_value())
    assert 0 <= fx <= app.overlay.get_allocated_width() - w and 0 <= fy <= app.overlay.get_allocated_height() - h
    for widget in controls:
        x, y = widget.translate_coordinates(v.frame, 0, 0)
        ww, hh = widget.get_allocated_width(), widget.get_allocated_height()
        print('CONTROL', widget.get_accessible().get_name(), x, y, ww, hh, widget.get_mapped())
        assert widget.get_mapped() and ww > 10 and hh > 10 and 0 <= x <= w-ww and 0 <= y <= h-hh


def raw(pane, name):
    # Bash itself remains the foreground receiver. Record each byte, including CR.
    dest = root / name
    pane.term.feed_child((f'stty raw -echo; : >{dest}; while IFS= read -r -N1 ch; do '
                          f'printf %s "$ch" >>{dest}; done\r').encode())
    wait(dest.exists, 'raw reader')
    return dest


def exercise():
    a = app.ws.focus
    app.window.present()
    app.window.resize(850, 530)
    wait(lambda: a.command_target() and app.window.is_active(), 'local terminal')
    a.term.feed_child(b"clear; printf '%s\\n' {1..50}\r")
    pump(.5)
    clip = [Gtk.Clipboard.get(atom) for atom in (Gdk.SELECTION_PRIMARY, Gdk.SELECTION_CLIPBOARD)]
    changes = []
    for owner in clip:
        owner.connect('owner-change', lambda *_: changes.append(1))
    click(app.chevron)
    choices = [item for item in app.popup.get_children() if (item.get_label() or '').startswith('Команды…')]
    assert len(choices) == 1 and 'Ctrl+Shift+B' in choices[0].get_label()
    app.popup.select_item(choices[0])
    key('Return')
    v = app.commands
    assert v.query.is_focus() and v.preview.get_text() == 'docker logs --tail 50 api'
    assert app.bar.get_allocated_height() == 30
    first = capture()
    proof(first)
    visible_controls(v, v.query, v.fields['container'], v.insert, v.edit)
    for width, height in [(650, 400), (850, 530)]:
        app.window.resize(width, height)
        wait(lambda: app.overlay.get_allocated_width() == width, 'live resize')
        pump(.4)
        visible_controls(v, v.query, v.insert, v.edit)
    assert not path.exists()
    key('Escape')
    assert not app.commands and a.term.is_focus()
    print('PASS MENU + ESC + 30px')
    left = raw(a, 'left')
    v = open_palette()
    key('Down')
    assert v.preview.get_text() == 'systemctl status nginx'
    key('Up')
    v.favorites.clicked()
    assert len(v.rows.get_children()) == 3
    v.folder.set_active(1)
    assert len(v.rows.get_children()) == 1
    v.folder.set_active(0)
    v.all.clicked()
    v.query.set_text('свобОД')
    assert v.preview.get_text() == 'df -h'
    key('Return', hold=1.1)
    assert not left.read_bytes() and app.commands
    v.query.set_text('docker logs')
    assert len(v.rows.get_children()) == 1
    v.query.grab_focus()
    key('Return', hold=1.1)
    assert not left.read_bytes() and v.fields['container'].is_focus()
    v.fields['container'].set_text('worker')
    for text in ['-5', '12\n', '12\u200b', '9'*200]:
        v.fields['lines'].set_text(text)
        assert not v.insert.get_sensitive()
    v.fields['lines'].set_text('8')
    assert v.preview.get_text() == 'docker logs --tail 8 worker'
    key('Control_L', 'a')
    key('Control_L', 'c')
    key('Control_L', 'v')
    assert not changes and v.fields['container'].get_text() == 'worker'
    click(v.insert)
    data = b'docker logs --tail 8 worker'
    assert not app.commands and left.read_bytes() == data and a.term.is_focus()
    print('PASS CLICK exact bytes, query hold, fields, filters, no selections')
    v = open_palette()
    v.query.set_text('df -h')
    v.insert.grab_focus()
    key('Return', hold=1.5)
    data += b'df -h'
    assert not app.commands and left.read_bytes() == data, left.read_bytes()
    print('PASS HELD ENTER exact PTY, no newline')
    # A key held in search must not activate a subsequently focused button,
    # nor send an automatic Return to the PTY if the button is clicked.
    v = open_palette()
    v.query.set_text('df -h')
    code = keyboard.keysym_to_keycode(XK.string_to_keysym('Return'))
    xtest.fake_input(keyboard, X.KeyPress, code)
    keyboard.sync()
    pump()
    click(v.insert)
    pump(1.1)
    xtest.fake_input(keyboard, X.KeyRelease, code)
    keyboard.sync()
    pump()
    assert left.read_bytes() == data and app.commands is v, left.read_bytes()[:64]
    key('Escape')
    print('PASS SEARCH ENTER overlapping click rejected')
    v = open_palette()
    v.fields['container'].set_text('private_token')
    v.rows.get_row_at_index(0).star.clicked()
    assert not Library(path).items[0].favorite and b'private_token' not in path.read_bytes()
    v.add.clicked()
    pump(.4)
    v.title.set_text('Проверка')
    v.group.set_text('Папка')
    v.template.set_text('x'*1025)
    v.save.clicked()
    assert len(Library(path).items) == 7 and v.template.get_text() == 'x'*1025
    v.template.set_text('echo {{ok}} {who}')
    assert '1024' not in v.tip.get_text()
    second = capture()
    proof(first, second)
    visible_controls(v, v.title, v.group, v.template, v.save)
    x, y = v.save.translate_coordinates(app.overlay, 0, 0)
    assert second.new_subpixbuf(x, y + 30, v.save.get_allocated_width(),
                                v.save.get_allocated_height()).get_pixels().count(b'\x5c\xde\xb2') > 80
    click(v.save)
    assert not v.insert.get_sensitive() and v.fields['who'].get_text() == ''
    v.fields['who'].set_text('guest')
    assert v.preview.get_text() == 'echo {ok} guest'
    v.edit.clicked()
    v.title.set_text('Новое имя')
    v.save.clicked()
    assert Library(path).items[0].title == 'Новое имя'
    v.edit.clicked()
    for response, count in [(Gtk.ResponseType.NO, 8), (Gtk.ResponseType.YES, 7)]:
        def answer():
            for dialog in Gtk.Window.list_toplevels():
                if isinstance(dialog, Gtk.MessageDialog) and dialog.get_mapped():
                    dialog.response(response)
                    return False
            return True
        GLib.timeout_add(60, answer)
        v.delete.clicked()
        assert len(Library(path).items) == count
    assert b'guest' not in path.read_bytes() and not changes
    key('Escape')
    print('PASS CREATE EDIT DELETE no/yes, limits, literal braces, no values stored')
    app.split('horizontal')
    b = app.ws.focus
    wait(lambda: b.command_target(), 'split')
    right = raw(b, 'right')
    width = b.term.get_allocated_width()
    v = open_palette()
    third = capture()
    proof(first, second, third)
    visible_controls(v, v.query, v.insert, v.edit)
    assert width == b.term.get_allocated_width()
    app.set_locked(app.ws.page, True)
    app.set_locked(app.ws.page, False)
    v.insert.clicked()
    pump()
    assert not right.read_bytes()
    if app.commands:
        key('Escape')
    app.set_locked(app.ws.page, True)
    key('Control_L', 'Shift_L', 'b')
    assert not app.commands
    app.set_locked(app.ws.page, False)
    v = open_palette()
    app.ws.page.current = a
    app.activate()
    v.insert.clicked()
    pump()
    assert not right.read_bytes() and left.read_bytes() == data
    if app.commands:
        key('Escape')
    app.ws.page.current = b
    app.activate()
    v = open_palette()
    click(v.insert)
    assert right.read_bytes() == b'docker logs --tail 50 api' and left.read_bytes() == data
    print('PASS SPLIT exact receiver, lock cycle, wrong pane rejected')
    app.new()
    c = app.ws.focus
    wait(lambda: c.command_target(), 'new tab')
    app.window.resize(500, 300)
    pump(.4)
    v = open_palette()
    proof(first, second, third, capture())
    visible_controls(v, v.query, v.insert, v.edit)
    assert v.insert.get_mapped() and app.bar.get_allocated_height() == 30
    # Real Bash -> /usr/bin/ssh via inert proxy. Never resolve a host or open a network socket.
    config = root / 'client'
    config.write_text('Host fixture\n HostName 127.0.0.1\n ProxyCommand sleep 4\n')
    c.term.feed_child(f'ssh -F {config} fixture\r'.encode())
    wait(lambda: c.foreground()[0] is False, 'SSH foreground without master')
    assert c.command_target() is None
    v.insert.clicked()
    assert not app.commands
    wait(lambda: c.command_target(), 'back to local')
    assert not changes
    app.keys.assign('commands', 'F9')
    key('F9')
    assert app.commands
    c.term.feed_child(b'exit\r')
    wait(lambda: not c.live and not app.commands, 'origin exited')
    assert left.read_bytes() == data and right.read_bytes() == b'docker logs --tail 50 api'
    print('PASS COMMANDS manual SSH pending rejected, F9, origin exit, no replay')


app = Desktop()
try:
    exercise()
finally:
    app.shutdown()
