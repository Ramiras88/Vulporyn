"""Opt-in disposable LinuxLab only: real GTK/VTE, pinned local OpenSSH and tmux."""

import os
import subprocess as sp
import sys
import time
from pathlib import Path
from threading import Event
from unittest.mock import patch

if not (sys.platform == 'linux' and os.getuid() == 1000 and os.uname().nodename == 'mint-lab'
        and Path('/etc/mint-lab').read_text().strip() == 'MINT_LAB_V1'
        and os.listdir('/sys/class/net') == ['lo'] and Path('/app/case').is_file()):
    raise SystemExit('Use only a disposable offline Mint LinuxLab test snapshot')

import vulporyn as vp
import vp_sessions as s
from vp_core import Endpoint, SSHProfile
from vp_gtk import Gdk, GLib
from Xlib import X, XK, display
from Xlib.ext import xtest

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


def key(name):
    code = keyboard.keysym_to_keycode(XK.string_to_keysym(name))
    for event in X.KeyPress, X.KeyRelease:
        xtest.fake_input(keyboard, event, code)
    keyboard.sync()
    pump()


def open_menu():
    button = app.chevron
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
    assert app.popup and app.popup.get_mapped()


def menu(create=False):
    open_menu()
    name = 'Фоновая сессия…' if create else 'Сессии…'
    choices = [item for item in app.popup.get_children() if item.get_label() == name]
    assert len(choices) == 1, 'No SSH session entry'
    app.popup.select_item(choices[0])
    key('Return')
    wait(lambda: app.sessions and not app.sessions.busy, 'session query')
    pump()
    return app.sessions


def tmux(*args):
    return sp.check_output(['tmux', *args], text=True, timeout=4).strip()


def clients():
    return int(tmux('display-message', '-p', '-t', 'manual', '#{session_attached}'))


def exercise():
    wait(lambda: app.ws.focus.pid and app.window.is_active(), 'local shell')
    assert app.bar.get_allocated_height() == 30
    open_menu()
    assert all(item.get_label() != 'Сессии…' for item in app.popup.get_children())
    app.popup.popdown()
    profile = SSHProfile(Endpoint.parse('lab@127.0.0.1:22101'))
    app.new(profile)
    original = app.ws.focus
    wait(original.ready, 'master')
    assert not app.sessions
    panel = menu()
    assert not panel.wide and panel.snap.items == () and not panel.snap.missing
    assert panel.panel.get_allocated_width() <= 360
    key('Escape')
    assert not app.sessions and app.window.get_focus() == original.term
    tmux('new-session', '-d', '-s', 'manual')
    panel = menu()
    assert len(panel.rows) == 1
    panel.switch_button.clicked()
    pump()
    assert panel.wide and panel.panel.get_allocated_height() == app.overlay.get_allocated_height()
    panel.switch_button.clicked()
    pump()
    key('Return')
    wait(lambda: app.ws.focus is not original and clients() == 1, 'quick Enter / attach')
    first = app.ws.focus
    assert first.tmux and first.socket == original.socket
    panel = menu()
    assert panel.snap.items[0].clients == 1
    panel.switch_button.clicked()
    pump()
    window = Gdk.get_default_root_window()
    Gdk.pixbuf_get_from_window(window, 0, 0, window.get_width(), window.get_height()).savev(
        '/tmp/desktop.png', 'png', [], [])
    panel.join_button.clicked()
    wait(lambda: clients() == 2, 'shared clients')
    second = app.ws.focus
    with patch('vulporyn.alert', return_value=True):
        app.run('close_tab')
    wait(lambda: clients() == 1, 'detach 2')
    assert not second.live and first.ready() and original.ready()
    app.drop(first)
    wait(lambda: not clients(), 'detach 1')
    assert original.ready() and app.ws.focus is original
    print('VP43_SHARED_OK A/B height=30, attach 1->2->1->0')
    panel = menu(True)
    assert panel.wide and panel.page == 'edit'
    folder = Path("/tmp/Юникод ' #{} $(touch BAD)")
    folder.mkdir()
    marker = folder / 'once'
    task = '''printf '%s' 'literal $() #{pid} ;' >> once; echo RESULT; exit 17'''
    for entry, value in zip(panel.entries, ('manual', str(folder), task)):
        entry.set_text(value)
    panel.review_button.clicked()
    assert panel.page == 'edit' and not marker.exists() and not clients()
    panel.entries[0].set_text('build')
    panel.review_button.clicked()
    assert panel.page == 'review' and not marker.exists()
    panel.confirm_button.clicked()
    panel.create()  # repeated activation must not send another creation
    wait(lambda: not panel.busy, 'create')
    assert panel.page == 'created' and app.ws.focus is original, panel.page
    wait(lambda: marker.exists(), 'task result')
    assert marker.read_text() == 'literal $() #{pid} ;'
    assert not (Path.home() / 'BAD').exists()
    assert '[exit 17]' in tmux('capture-pane', '-t', 'build', '-p')
    assert 'RESULT' not in tmux('display-message', '-t', 'build', '-p', '#{pane_start_command}')
    assert not list(Path('/tmp').glob('vp-task.*'))
    assert not any(b'RESULT' in p.read_bytes() for p in vp.profile_file().parent.glob('*') if p.is_file())
    # A stale client can lose a race after review. The duplicate request must not execute.
    data = s.creation(panel.snap, 'build', str(folder), 'touch BAD')
    try:
        s.request(original.socket, 'create', Event(), payload=data)
        raise AssertionError('duplicate accepted')
    except ValueError:
        pass
    assert not (folder / 'BAD').exists()
    key('Escape')
    app.new(SSHProfile(Endpoint.parse('lab@127.0.0.1:22102')))
    other = app.ws.focus
    wait(other.ready, 'second master')
    panel = menu()
    i = next(i for i, entry in enumerate(panel.snap.items) if entry.name == 'build')
    panel.choose(i)
    panel.join_button.clicked()
    returned = app.ws.focus
    wait(lambda: returned.ready() and tmux('display-message', '-t', 'build', '-p', '#{session_attached}') == '1', 'second master return')
    assert 'RESULT' in tmux('capture-pane', '-t', 'build', '-p')
    from vp_workspaces import capture, prepare
    profiles = [profile, other.endpoint]
    layout = capture('Test', app.ws, lambda _: 500, profiles)
    assert 'build' not in str(layout) and 'RESULT' not in str(layout)
    assert prepare(layout, profiles).targets[-1] == other.endpoint
    app.run('clone')
    duplicate = app.ws.focus
    wait(duplicate.ready, 'ordinary clone')
    assert not duplicate.mux and not duplicate.tmux and not duplicate.join
    assert tmux('display-message', '-t', 'build', '-p', '#{session_attached}') == '1'
    app.drop(duplicate)
    app.drop(returned)
    assert marker.read_text() == 'literal $() #{pid} ;'
    print('VP43_ONCE_OK quoted path, duplicate blocked, exit 17 retained, independent master, clone/workspace')
    panel = menu(True)
    panel.entries[0].set_text('interactive')
    panel.review_button.clicked()
    assert panel.page == 'review'
    panel.confirm_button.clicked()
    wait(lambda: not app.sessions and app.ws.focus is not other, 'interactive create')
    joined = app.ws.focus
    wait(lambda: joined.ready() and tmux('display-message', '-t', 'interactive', '-p', '#{session_attached}') == '1', 'interactive')
    app.drop(joined)
    panel = menu()
    index = next(i for i, entry in enumerate(panel.snap.items) if entry.name == 'interactive')
    panel.choose(index)
    panel.end_button.clicked()
    assert panel.page == 'end'
    key('Escape')
    tmux('has-session', '-t', 'interactive')
    panel = menu()
    panel.choose(index)
    panel.end_button.clicked()
    tmux('kill-session', '-t', 'interactive')
    tmux('new-session', '-d', '-s', 'interactive')
    panel.confirm_button.clicked()
    wait(lambda: not panel.busy, 'stale kill')
    assert panel.page == 'error'
    tmux('has-session', '-t', 'interactive')
    panel.refresh()
    wait(lambda: not panel.busy, 'refresh')
    panel.choose(next(i for i, entry in enumerate(panel.snap.items) if entry.name == 'interactive'))
    panel.end_button.clicked()
    panel.confirm_button.clicked()
    wait(lambda: not panel.busy, 'kill by id')
    assert panel.page == 'ended' and 'interactive' not in tmux('list-sessions')
    tmux('has-session', '-t', 'build')
    key('Escape')
    print('VP43_EXACT_OK interactive, cancel, stale name replacement refused, confirmed exact kill')
    # Simulate the missing binary on the guest only (no installs or app setting changes).
    wrapper = Path.home() / 'bin/tmux'
    assert wrapper.is_file()
    wrapper.rename(wrapper.with_suffix('.off'))
    panel = menu(True)
    assert panel.snap.missing and not panel.snap.items
    ordinary = [b for b in panel.panel.get_children()[-1].get_children()
                if getattr(b, 'get_label', lambda: '')() == 'Обычный SSH']
    assert len(ordinary) == 1
    ordinary[0].clicked()
    plain = app.ws.focus
    wait(plain.ready, 'plain SSH fallback')
    assert plain is not other and plain.socket == other.socket and not plain.tmux and not plain.join
    assert not wrapper.exists()
    app.drop(plain)
    wrapper.with_suffix('.off').rename(wrapper)
    # Simulate loss *after* sending and *before* receiving the launch acknowledgement.
    source = other.socket
    old = s._CREATE
    with patch.object(s, '_CREATE', old.replace("printf '%s\\n' \"$row\"", "sleep 4; exit 1")):
        panel = menu(True)
        for entry, value in zip(panel.entries, ('lost', str(folder), 'printf z >> count')):
            entry.set_text(value)
        panel.review_button.clicked()
        panel.confirm_button.clicked()
        wait(lambda: (folder / 'count').exists(), 'launch before lost ack')
        assert panel.busy
        key('Escape')
        assert app.sessions is None and app.ws.focus is other
        app.drop(other)
        pump(.4)
    try:
        s.request(source, 'list', Event())
        raise AssertionError('lost mux must not reconnect')
    except ValueError:
        pass
    assert original.ready() and (folder / 'count').read_text() == 'z'
    panel = menu()
    assert sum(entry.name == 'lost' for entry in panel.snap.items) == 1
    key('Escape')
    print('VP43_LOSS_OK no tmux, lost ack, cancelled pending UI, closed master refused, no replay')
    # Old server's $0 must not select a replacement even if name and id match.
    old = next(entry for entry in panel.snap.items if entry.name == 'manual')
    old_server = Path('/proc', old.server)
    assert old_server.is_dir()
    tmux('kill-server')
    wait(lambda: not old_server.exists(), 'old server shutdown')
    tmux('new-session', '-d', '-s', 'manual')
    fresh, = s.request(original.socket, 'list', Event()).items
    assert fresh.sid == old.sid and fresh.server != old.server
    try:
        s.request(original.socket, 'kill', Event(), item=old)
        raise AssertionError('stale server')
    except ValueError:
        pass
    tmux('has-session', '-t', 'manual')
    # Real Bash integration: only this fixture types a public guest alias.
    app.pick_tab(app.ws.pages[0])
    local = app.ws.focus
    local.term.feed_child(b'ssh lab-one\r')
    wait(lambda: local.foreground()[1], 'manual foreground')
    panel = menu()
    assert panel.target.label == 'lab-one' and panel.snap.user == 'lab'
    panel.join_button.clicked()
    wait(lambda: clients() == 1, 'manual attach')
    app.drop(app.ws.focus)
    wait(lambda: not clients(), 'manual detach')
    app.pick_tab(app.ws.owner(local))
    panel = menu(True)
    assert panel.origin is local and panel.target.label == 'lab-one'
    panel.entries[0].set_text('never')
    panel.entries[-1].set_text('touch /tmp/NEVER')
    panel.review_button.clicked()
    assert panel.page == 'review'
    pid = os.tcgetpgrp(local.term.get_pty().get_fd())
    assert pid > 1 and pid != local.pid and Path(f'/proc/{pid}/exe').samefile('/usr/bin/ssh')
    os.kill(pid, 15)
    wait(lambda: local.foreground()[0] is None, 'manual exit')
    assert not panel.valid()
    panel.confirm_button.clicked()
    assert panel.page == 'error' and not Path('/tmp/NEVER').exists()
    assert 'never' not in tmux('list-sessions')
    key('Escape')
    print('VP43_STALE_OK restart $0, manual alias, manual SSH gone before launch')
    app.pick_tab(app.ws.owner(original))
    for i in range(10):
        tmux('new-session', '-d', '-s', 'example-' + str(i))
    app.window.resize(520, 360)
    pump(.4)
    panel = menu()
    assert panel.wide and len(panel.rows) == 11
    key('Up')
    assert panel.index == 10 and app.window.get_focus() == panel.rows[-1]
    y = panel.details.translate_coordinates(panel.panel, 0, 0)[1]
    assert 0 < y < panel.panel.get_allocated_height() - 50, ('details below viewport', y)
    key('Escape')
    print('VP43_NARROW_OK selected details above footer')


app = vp.Desktop()
try:
    exercise()
finally:
    app.shutdown()
    pump()
print('VP43_SESSIONS_OK')
