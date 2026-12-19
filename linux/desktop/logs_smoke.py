"""Run only in a disposable GTK session. No shell, SSH or clipboard needed."""

import os
import tempfile
from unittest.mock import patch

import cairo
from vp_gtk import Gdk, GLib, Gtk, Vte
from vp_core import log_mode, profile_file
from vulporyn import Desktop, Pane


def settle():
    loop = GLib.MainLoop()
    GLib.timeout_add(200, loop.quit)
    loop.run()


def snapshot(term):
    settle()
    image = cairo.ImageSurface(cairo.FORMAT_ARGB32, term.get_allocated_width(), term.get_allocated_height())
    term.draw(cairo.Context(image))
    return image


def pixels(image, y, height):
    stride = image.get_stride()
    return bytes(image.get_data()[y * stride:(y + height) * stride])


def check():
    with patch.object(Pane, 'spawn', return_value=False):
        app = Desktop()
    term = app.ws.focus.term
    for _ in range(10):
        settle()
        if term.get_mapped() and app.window.is_active():
            break
    term.set_cursor_blink_mode(Vte.CursorBlinkMode.OFF)
    term.feed(b'DEBUG details\r\n12:01:02 INFO ready\r\n[WARN] retry\r\nERROR failure\r\n'
              b'FATAL stop\r\n\x1b[31mERROR ansi\x1b[0m\r\n$ echo INFO\r\nERROR cursor')
    first = snapshot(term)
    assert app.bar.get_allocated_height() == 30
    root = app.themes_menu()
    menu = root.get_submenu()
    sub = {i.get_label(): i.get_submenu() for i in menu.get_children()}
    assert 'Подсветка логов' in sub, list(sub)
    text, accent, off = sub['Подсветка логов'].get_children()
    assert [i.get_label() for i in (text, accent, off)] == ['А · Цвет текста', 'Б · Акцент на сбоях', 'Выключено']
    assert text.get_active() and not profile_file().with_name('log-mode').exists()
    settle()
    x, y = term.translate_coordinates(app.window, 0, 0)
    screen = Gdk.pixbuf_get_from_window(app.window.get_window(), x, y, 400, 160)
    if os.getenv('VP_LOG_PROOF'):
        screen.savev(os.environ['VP_LOG_PROOF'], 'png', [], [])
    assert bytes.fromhex('ff8487') in screen.get_pixels(), 'on-screen ERROR missing'
    original = term.get_text_format(Vte.Format.TEXT)
    accent.activate()
    second = snapshot(term)
    assert log_mode(profile_file()) == 'accent'
    off.activate()
    plain = snapshot(term)
    assert log_mode(profile_file()) == 'off'
    h = term.get_char_height()
    pad = term.get_style_context().get_padding(term.get_state_flags())
    for i, color in enumerate(('9caac0', '80caff', 'ffcb72', 'ff8487', 'e0a1ff', '', '', '')):
        a, b, raw = [pixels(im, pad.top + i * h, h) for im in (first, second, plain)]
        n = a.count(bytes.fromhex(color)[::-1] + b'\xff') if color else 0
        print('row', i, color, 'solid pixels', n, 'accent diff', a != b, 'native', a == raw)
        assert (n > 0 and a != raw) if color else (a == raw)
        assert (a != b) == (i in (3, 4))
    term.select_all()
    selected = snapshot(term)
    accent.activate()
    assert bytes(selected.get_data()) == bytes(snapshot(term).get_data())
    assert term.get_text_format(Vte.Format.TEXT) == original
    term.unselect_all()
    term.feed(b'\x1b[?1049h\x1b[HERROR alternate\r\n')
    alternate = snapshot(term)
    off.activate()
    assert bytes(alternate.get_data()) == bytes(snapshot(term).get_data())
    term.feed(b'\x1b[?1049l' + b'\r\nline' * 40 + b'\r\n' + b'x' * (2 * term.get_column_count())
              + b'ERROR wrapped\r\nINFO visible\r\n')
    native = snapshot(term)
    text.activate()
    scrolled = snapshot(term)
    assert term.get_vadjustment().get_value() > 0
    assert bytes.fromhex('ffca80ff') in bytes(scrolled.get_data()), 'lost INFO after wrap'
    assert bytes.fromhex('8784ffff') not in bytes(scrolled.get_data()), 'colored continuation'
    assert bytes(native.get_data()) != bytes(scrolled.get_data())
    if os.getenv('VP_LOG_PROOF'):
        second.write_to_png(os.environ['VP_LOG_PROOF'])
    print('VP44_LOGS_OK')


with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, XDG_CONFIG_HOME=home):
    check()
