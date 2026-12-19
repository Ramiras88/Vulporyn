"""Disposable LinuxLab guest only: real Bash/VTE, XTEST and GLib timers."""

import os
import sys
import tempfile
import time
from pathlib import Path

if not (sys.platform == 'linux' and os.getuid() == 1000 and os.uname().nodename == 'mint-lab'
        and Path('/etc/mint-lab').read_text().strip() == 'MINT_LAB_V1'
        and os.listdir('/sys/class/net') == ['lo'] and Path('/app/case').is_file()):
    raise SystemExit('Use only a disposable offline Mint LinuxLab test snapshot')

from Xlib import X, display
from Xlib.ext import xtest
from vp_gtk import Gdk, GLib
from vulporyn import Desktop

os.environ['XDG_CONFIG_HOME'] = tempfile.mkdtemp(dir='/home/lab')
context = GLib.MainContext.default()
mouse = display.Display()
app = Desktop()


def pump(seconds=.15):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if not context.iteration(False):
            time.sleep(.005)


def wait(test, why, timeout=8):
    end = time.monotonic() + timeout
    while not test():
        assert time.monotonic() < end, why
        pump(.04)


def click(widget):
    _, left, top = app.window.get_window().get_origin()
    x, y = widget.translate_coordinates(app.window, widget.get_allocated_width() // 2, 15)
    xtest.fake_input(mouse, X.MotionNotify, x=left + x, y=top + y)
    mouse.sync()
    pump(.08)
    xtest.fake_input(mouse, X.ButtonPress, 1)
    xtest.fake_input(mouse, X.ButtonRelease, 1)
    mouse.sync()
    pump()


def measure(widget):
    return widget.get_allocated_width(), widget.get_allocated_height()


def capture(name):
    window = app.window.get_window()
    pix = Gdk.pixbuf_get_from_window(window, 0, 0, window.get_width(), 170)
    for path in ('/tmp/notify-' + name + '.png', '/tmp/desktop.png'):
        pix.savev(path, 'png', [], [])


def ready():
    pane = app.ws.focus
    wait(lambda: pane.ready() and pane.term.get_mapped() and app.window.is_active(), 'bash')
    pump()
    fifo = pane.control_dir / 'events'
    assert fifo.is_fifo() and fifo.stat().st_mode & 0o777 == 0o600, 'private events FIFO'
    return pane


def run(pane, command):
    pane.term.feed_child((command + '\r').encode())


def check_toast(page, target, failed, name):
    wait(lambda: app.toast and app.toast.get_mapped(), 'toast ' + name, 16)
    shown = time.monotonic()
    pump()
    toast = app.toast
    assert toast.pane is target and page.result[0] is target
    tab = app.buttons[page][0]
    capture(name)
    w, h = measure(toast)
    x, y = toast.translate_coordinates(app.overlay, 0, 0)
    print('PASS NOTIFY geometry', name, (w, h), 'inset', app.overlay.get_allocated_width()-x-w, y,
          'tab', measure(tab), 'mark', measure(tab.mark))
    assert 250 <= w <= 270 and h == 38 and (app.overlay.get_allocated_width()-x-w, y) == (10, 10)
    assert measure(tab) == (149, 30) and tab.mark.get_mapped()
    assert measure(tab.mark) == (14, 14)
    assert tab.mark.get_text() == ('!' if failed else '✓')
    go, hide = toast.get_children()
    assert hide.get_label() == '×' and not hide.get_can_focus() and not go.get_can_focus()
    assert [t.get_text() for t in go.get_child().get_children()] == [
        tab.mark.get_text(), 'Ошибка команды' if failed else 'Команда завершена', 'Перейти']
    return go, hide, shown


def exercise():
    left = ready()
    page = app.ws.page
    app.split('horizontal')
    right = ready()
    assert left is not right
    app.new()
    error, second = ready(), app.ws.page
    app.new()
    dismiss, third = ready(), app.ws.page
    app.new()
    guards = ready()
    app.split('horizontal')
    direct = ready()
    app.new()
    active = ready()
    app.split('horizontal')
    short = ready()
    # Keep one page visible and the first split focused on the *other* pane.
    assert page.current is right and app.ws.focus is short
    assert app.ws.reorder(second, page)
    app.draw_tabs()
    check = Path('/tmp/status49')
    run(short, 'false')
    run(short, 'printf "%s" "$?" >/tmp/status49')
    wait(lambda: check.exists() and check.read_bytes() == b'1', 'Bash status changed')
    print('PASS NOTIFY STATUS false then $? =', check.read_text(), 'in real VTE Bash')
    seen = []
    original = app.command_done

    def record(*args):
        old = app.toast
        original(*args)
        if app.toast is not old:
            seen.append(app.toast.pane)

    app.command_done = record
    run(guards, 'ssh lab-one sleep 10.2; touch /tmp/wrapped-ok')
    run(direct, 'command ssh lab-two sleep 10.3; touch /tmp/direct-ok')
    run(right, 'sleep 10.4; (exit 255)')
    run(error, 'sleep 10.2; while [[ ! -e /tmp/error-go ]]; do sleep .05; done; false')
    run(dismiss, 'sleep 10.2; while [[ ! -e /tmp/hide-go ]]; do sleep .05; done')
    run(active, 'sleep 10.2; echo active')
    run(short, 'sleep .2; echo short')
    run(left, 'sleep .15; echo "S 10.000000"; echo "E 21.000000 0"')
    pump(.8)
    assert not app.toast and not seen and not page.result
    start = time.monotonic()
    run(left, 'sleep 10.6; echo private-sentinel')
    wait(lambda: left.events.started is not None, 'PS0 start')
    app.set_locked(page, True)
    assert page.locked
    pump(9.7)
    assert not seen and not app.toast
    go, _, shown = check_toast(page, left, False, 'ok')
    assert shown-start >= 10 and app.ws.focus is short and short.term.is_focus()
    assert 'Только просмотр' in app.buttons[page][0].get_tooltip_text()
    assert seen == [left]
    click(go)
    assert app.ws.focus is left and left.term.is_focus() and page.locked
    assert not page.result and not app.toast and not app.buttons[page][0].mark.get_visible()
    assert not any(p.term.get_input_enabled() for p in page.panes)
    print('PASS NOTIFY GTK success', round(shown-start, 2), 's; no steal, reordered locked split XTest exact activation')
    Path('/tmp/error-go').touch()
    _, _, shown = check_toast(second, error, True, 'error')
    assert second.result == (error, 1)
    wait(lambda: not app.toast, 'timeout')
    elapsed = time.monotonic() - shown
    assert 4.8 < elapsed < 5.6 and app.buttons[second][0].mark.get_visible()
    print('PASS NOTIFY TIMEOUT failure', round(elapsed, 2), 's; marker retained')
    assert Path('/tmp/direct-ok').exists() and Path('/tmp/wrapped-ok').exists()
    assert guards.ready() and direct.ready() and active.ready() and right.ready()
    assert seen == [left, error] and not page.result
    print('PASS NOTIFY GUARDS short, active, terminal lookalike, 255, wrapped + direct loopback SSH')
    Path('/tmp/hide-go').touch()
    wait(lambda: app.toast and app.toast.pane is dismiss, 'dismiss result')
    pump()
    click(app.toast.get_children()[1])
    assert not app.toast and app.ws.page is page and second.result and third.result
    app.pick_tab(second)
    assert not second.result and third.result
    app.pick_tab(third)
    assert not third.result
    original(error, GLib.get_real_time(), 1)
    stale = app.toast
    fifo = error.control_dir / 'events'
    app.drop(error)
    app.visit_command(stale)
    assert app.ws.page is third and not app.toast and not fifo.exists()
    print('PASS NOTIFY DISMISS XTest, independent marks, visit, stale close, FIFO removed')


try:
    exercise()
finally:
    app.shutdown()
    mouse.close()
