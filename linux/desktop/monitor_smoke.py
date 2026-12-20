"""GTK + VTE monitoring acceptance; only in a disposable offline LinuxLab guest."""
import os
import sys
import tempfile
import time
from pathlib import Path

if not (__debug__ and sys.platform == 'linux' and os.getuid() == 1000 and os.uname().nodename == 'mint-lab'
        and Path('/etc/mint-lab').read_text().strip() == 'MINT_LAB_V1'
        and os.listdir('/sys/class/net') == ['lo'] and Path('/app/case').read_text().strip() == 'keys'):
    raise SystemExit('Use only a disposable offline Mint LinuxLab test snapshot')

from Xlib import X, XK, display
from Xlib.ext import xtest
from vp_gtk import Gdk, GdkPixbuf, GLib
from vp_core import Endpoint
from vulporyn import Desktop

root = Path(tempfile.mkdtemp(dir='/home/lab'))
os.environ['XDG_CONFIG_HOME'] = str(root)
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


def move(widget, x=12):
    _, left, top = app.window.get_window().get_origin()
    dx, dy = widget.translate_coordinates(app.window, x, 12)
    xtest.fake_input(keyboard, X.MotionNotify, x=left + dx, y=top + dy)
    keyboard.sync()
    pump(.08)


def click(widget):
    device = Gdk.Display.get_default().get_default_seat().get_pointer()

    def ready():
        move(widget)
        return device.get_window_at_position()[0] == widget.get_event_window()

    wait(ready, 'Cinnamon pointer')
    xtest.fake_input(keyboard, X.ButtonPress, 1)
    xtest.fake_input(keyboard, X.ButtonRelease, 1)
    keyboard.sync()
    pump()


def menu(activate=True):
    click(app.chevron)
    choices = [item for item in app.popup.get_children() if item.get_label() == 'Мониторинг SSH']
    assert len(choices) == 1
    if not activate:
        app.popup.popdown()
        return choices[0]
    app.popup.select_item(choices[0])
    code = keyboard.keysym_to_keycode(XK.string_to_keysym('Return'))
    for event in (X.KeyPress, X.KeyRelease):
        xtest.fake_input(keyboard, event, code)
    keyboard.sync()
    pump()
    return app.ws.focus.metrics


def capture():
    pump(.3)
    assert app.bar.get_allocated_height() == 30
    x, y = app.bar.translate_coordinates(app.window, 0, 0)
    return Gdk.pixbuf_get_from_window(app.window.get_window(), x, y, app.overlay.get_allocated_width(),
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


def raw(p, name):
    dest = root / name
    p.term.feed_child((f'stty raw -echo; clear; printf "lab · {name}\\r\\n"; : >{dest}; '
                       f'while IFS= read -r -N1 ch; do printf %s "$ch" >>{dest}; '
                       'if [[ $ch == Z ]]; then exit; fi; done\r').encode())
    wait(dest.exists, 'raw reader')
    return dest


def stopped(m):
    wait(lambda: not m.worker.is_alive(), 'worker survives')
    assert m.worker.stop.is_set() and m.worker.child.poll() is not None


def exercise():
    a = app.ws.focus
    app.window.present()
    app.window.resize(940, 530)
    wait(lambda: a.command_target() and app.window.is_active(), 'local terminal')
    assert a.monitor_route() is None and not a.metrics
    a.term.feed_child(b'ssh lab-one\r')
    wait(lambda: a.monitor_route(), 'manual route')
    left = raw(a, 'manual')
    assert not a.socket and not a.metrics and 'vp_monitor' not in sys.modules
    stale = menu(False)
    assert not a.metrics and 'vp_monitor_probe' not in sys.modules
    m = menu()
    assert m and not m.details and m.interval == 5
    wait(lambda: len(m.history.points) >= 2, 'two real samples')
    p = m.history.points[-1]
    assert p.cpu is not None and p.memory and p.disk and p.uptime and p.rx is None
    assert 'CPU' in m.summary.get_text() and 'RAM' in m.summary.get_text() and not left.read_bytes()
    pid = m.worker.child.pid
    print('PASS lazy/manual, two samples, strip height', m.panel.get_allocated_height())
    assert m.panel.get_allocated_height() <= 44
    first = capture()
    proof(first)
    click(m.toggle)
    pump(.25)
    assert m.details and m.side and m.panel.get_allocated_width() == 280
    assert a.term.get_allocated_width() + 280 == a.content.get_allocated_width()
    assert m.combo.get_active() == 1 and m.combo.get_mapped() and m.disk.bar.get_mapped()
    second = capture()
    proof(first, second)
    for chart in (m.compute, m.network):
        # The bottom graph can start below the viewport on short displays.
        adj = m.scroll.get_vadjustment()
        _, top = chart.area.translate_coordinates(m.scroll, 0, 0)
        print('chart', 'network' if chart.network else 'cpu', 'y', top,
              'height', chart.area.get_allocated_height(), 'viewport', adj.get_page_size())
        adj.set_value(adj.get_value() + top - adj.get_page_size() / 2)
        pump(.25)
        _, top = chart.area.translate_coordinates(m.scroll, 0, 0)
        assert 0 < top + 12 < adj.get_page_size(), ('graph still clipped', top)
        device = Gdk.Display.get_default().get_default_seat().get_pointer()
        # A single pointer crossing must work even without a second motion.
        for x in (chart.area.get_allocated_width() - 12, 72, chart.area.get_allocated_width() - 6):
            move(chart.area, x)
            wait(lambda: device.get_window_at_position()[0] == chart.area.get_window()
                 and chart.cursor is not None and abs(chart.cursor - x) <= 1
                 and '−' in chart.caption.get_text(), ('graph hover', chart.network, x))
        print('PASS chart enter and motion', chart.network, chart.caption.get_text())
    m.combo.set_active(2)
    assert m.interval == 10
    m.combo.set_active(0)
    assert m.interval == 2
    click(m.hold)
    assert m.paused
    n = len(m.history.points)
    pump(2.4)
    assert len(m.history.points) == n and not m.worker.busy
    click(m.hold)
    wait(lambda: len(m.history.points) > n, 'resume')
    assert m.history.points[n].cpu is None
    app.window.resize(480, 360)
    wait(lambda: not m.side and app.overlay.get_allocated_width() == 480, 'narrow')
    third = capture()
    assert m.panel.get_allocated_width() == a.content.get_allocated_width()
    assert m.combo.get_mapped() and a.term.get_allocated_height() > 90
    proof(first, second, third)
    app.window.resize(940, 530)
    wait(lambda: m.side, 'back to rail')
    pump(.25)
    click(m.toggle)
    assert not m.details and m.worker.child.pid == pid and a.term.is_focus()
    assert a.term.get_allocated_width() == a.content.get_allocated_width()
    click(m.dismiss)
    assert not a.metrics and a.monitor_route() and not left.read_bytes()
    stopped(m)
    print('PASS rail 280, hover, pause, 2/5/10, narrow/wide, same child, close, PTY empty')
    m = menu()
    wait(lambda: m.history.points, 'reopen')
    assert not m.details and m.interval == 5
    app.split('horizontal', Endpoint.parse('lab@127.0.0.1:22102'))
    b = app.ws.focus
    wait(lambda: b is not a and b.monitor_route(), 'managed master')
    right = raw(b, 'managed')
    assert not b.metrics and a.metrics is m
    other = menu()
    wait(lambda: other.history.points, 'managed probe')
    assert other.worker.child.pid != m.worker.child.pid
    assert not left.read_bytes() and not right.read_bytes()
    app.set_locked(app.ws.page, True)
    assert not a.metrics and not b.metrics and not b.monitor_route()
    stopped(other)
    stopped(m)
    app.set_locked(app.ws.page, False)
    assert not a.metrics and not b.metrics
    other = menu()
    wait(lambda: other.history.points, 'managed second probe')
    # Do not close the monitoring channel from the test. The primary shell's
    # exit must retire monitoring even while the mux client holds ssh open.
    b.term.feed_child(b'Z')
    wait(lambda: right.read_bytes() == b'Z', 'managed exit marker')
    wait(lambda: not b.live and not b.metrics, 'managed exit')
    stopped(other)
    assert right.read_bytes() == b'Z'
    wait(lambda: app.ws.focus is a and a.monitor_route(), 'restored manual')
    assert a.metrics is None
    stale.activate()
    assert a.metrics is None
    stale = menu(False)
    m = menu()
    wait(lambda: m.history.points, 'manual disconnect test')
    m.pause()
    a.term.feed_child(b'Z')
    wait(lambda: a.foreground()[0] is None and not a.metrics, 'manual exit')
    stopped(m)
    assert left.read_bytes() == b'Z'
    a.term.feed_child(b'ssh lab-one\r')
    wait(lambda: a.monitor_route(), 'replacement manual')
    stale.activate()
    pump(.4)
    assert not a.metrics and a.monitor_route() != m.route
    print('PASS split independent, lock, managed exit, paused manual exit, replacement rejected, exact PTY bytes')
    last = menu()
    wait(lambda: last.history.points, 'shutdown probe')
    app.shutdown()
    stopped(last)
    print('VP_MONITOR_PASS')


app = Desktop()
try:
    exercise()
finally:
    app.shutdown()
