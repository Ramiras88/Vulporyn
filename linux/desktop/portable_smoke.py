"""Mint LinuxLab ONLY. Synthetic portable copies, real GTK/VTE, no SSH or network."""

import base64
import fcntl
import os
import signal
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path

if not (sys.platform == 'linux' and os.getuid() == 1000 and os.uname().nodename == 'mint-lab'
        and Path('/etc/mint-lab').read_text().strip() == 'MINT_LAB_V1'
        and os.listdir('/sys/class/net') == ['lo'] and Path.cwd() == Path('/app')):
    raise SystemExit('Use only a disposable offline Mint LinuxLab test snapshot as lab in /app')

from Xlib import X, XK, display
from Xlib.ext import xtest
from test_portable_crypto import DATA, PASS
from vp_core import SSHBook, Shortcuts, profile_file, set_editor_layout, set_filter_layout, set_log_mode
from vp_gtk import Gdk, GdkPixbuf, GLib, Gtk
from vp_portable import FILENAME, attach, create, decode, encode
from vp_portable_crypto import seal, unseal
from vp_portable_ui import open_folder
from vulporyn import Desktop

signal.alarm(120)
keyboard = display.Display()
context = GLib.MainContext.default()


def interop():
    for name, password in (('win-plain.vp1', None), ('win-sealed.vp1', PASS)):
        raw = unseal((Path('/app') / name).read_bytes(), password)
        state = decode(raw)
        assert raw == encode(state) == DATA
        host, = state.items
        assert (host.name, host.label, host.group, host.tags, host.color, host.favorite, host.environment) == (
            'Тест', 'ops@example.invalid', 'QA', ('api',), 'iris', True, 'test')
        assert (host.auth, host.key, host.retry) == ('auto', '', '')
        assert (state.editor, state.filters, state.log, state.view) == ('wide', 'left', 'accent', 'palette')
        assert state.overrides == (('ssh', 'F9'),)
    print('VP_INTEROP=' + base64.b64encode(seal(DATA, PASS)).decode('ascii'), flush=True)
    print('PASS PORTABLE Windows plain + sealed → VPD1 profile, appearance, keys')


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


def key(name):
    code = keyboard.keysym_to_keycode(XK.string_to_keysym(name))
    assert code
    shift = keyboard.keysym_to_keycode(XK.string_to_keysym('Shift_L'))
    if name == 'underscore':
        xtest.fake_input(keyboard, X.KeyPress, shift)
    xtest.fake_input(keyboard, X.KeyPress, code)
    xtest.fake_input(keyboard, X.KeyRelease, code)
    if name == 'underscore':
        xtest.fake_input(keyboard, X.KeyRelease, shift)
    keyboard.sync()
    pump(.08)


def snapshot(folder):
    return {f.name: f.read_bytes() for f in folder.iterdir()}


def disk_checks(root):
    folder = root / 'concurrency'
    path = folder / FILENAME
    create(folder, decode(DATA), None)
    assert path.stat().st_mode & 0o777 == 0o600
    first, other = attach(folder, None), attach(folder, None)

    def refused(op):
        try:
            op()
        except (ValueError, OSError):
            return
        raise AssertionError('unsafe portable write/read accepted')

    lock = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        refused(lambda: first.change(view='drawer'))
    finally:
        os.close(lock)
    first.change(view='catalog')
    before = path.read_bytes()
    refused(lambda: other.change(view='palette'))
    assert path.read_bytes() == before
    original = root / 'original'
    path.rename(original)
    for make in (lambda: os.mkfifo(path), lambda: path.symlink_to(original), lambda: os.link(original, path)):
        make()
        refused(lambda: attach(folder, None))
        refused(lambda: first.change(view='palette'))
        path.unlink()
    assert original.read_bytes() == before
    print('PASS PORTABLE directory lock, stale writer, FIFO, symlink, hard link')


def picture(panel):
    pump(.25)
    w = panel.panel
    x, y = w.translate_coordinates(panel.app.window, 0, 0)
    width, height = w.get_allocated_width(), w.get_allocated_height()
    assert width >= 360 and height >= 200
    assert panel.app.bar.get_allocated_height() == 30
    return Gdk.pixbuf_get_from_window(panel.app.window.get_window(), x, y, width, height)


def proof(quick, detail):
    out = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8,
                               quick.get_width() + detail.get_width() + 18,
                               max(quick.get_height(), detail.get_height()))
    out.fill(0x101421ff)
    for pic, x in ((quick, 0), (detail, quick.get_width() + 18)):
        pic.copy_area(0, 0, pic.get_width(), pic.get_height(), out, x, 0)
    out.savev('/tmp/desktop.png', 'png', [], [])


def menu(app):
    # Trigger the actual chevron with XTest so GTK has a real popup event.
    button = app.chevron
    pointer = Gdk.Display.get_default().get_default_seat().get_pointer()

    def ready():
        _, x, y = app.window.get_window().get_origin()
        dx, dy = button.translate_coordinates(app.window, 12, 12)
        xtest.fake_input(keyboard, X.MotionNotify, x=x + dx, y=y + dy)
        keyboard.sync()
        pump(.06)
        return pointer.get_window_at_position()[0] == button.get_event_window()

    wait(ready, 'Cinnamon pointer')
    xtest.fake_input(keyboard, X.ButtonPress, 1)
    xtest.fake_input(keyboard, X.ButtonRelease, 1)
    keyboard.sync()
    wait(lambda: app.popup and app.popup.get_mapped(), 'menu')
    item, = [w for w in app.popup.get_children() if w.get_label() == 'Переносная папка']
    app.popup.popdown()
    item.activate()
    wait(lambda: app.portable_panel and app.portable_panel.path.is_focus(), 'copy panel')
    return app.portable_panel


def exercise_copy(app, root):
    pane = app.ws.focus
    app.window.present()
    app.window.resize(900, 650)
    wait(lambda: app.window.is_active() and pane.command_target(), 'local terminal')
    sink = root / 'input'
    pane.term.feed_child((f'stty raw -echo; : >{sink}; while IFS= read -r -N1 ch; do '
                          f'printf %s "$ch" >>{sink}; done\r').encode())
    wait(sink.exists, 'raw reader')
    folder = root / 'disk'
    panel = menu(app)
    panel.path.set_text(str(folder))
    assert panel.mask() == 15 and not panel.listing.get_visible() and panel.warning.get_visible()
    quick = picture(panel)
    panel.inspect.clicked()
    panel.checks[1].set_active(False)
    panel.inspect.clicked()
    assert panel.mask() == 13 and 'метки' not in panel.summary.get_text()
    panel.inspect.clicked()
    assert panel.listing.get_visible() and not panel.checks[1].get_active()
    panel.checks[0].set_active(False)
    assert not panel.checks[1].get_sensitive() and not panel.warning.get_visible()
    for check in panel.checks[2:]:
        check.set_active(False)
    assert not panel.action.get_sensitive()
    for check in panel.checks:
        check.set_active(True)
    panel.encrypt.set_active(True)
    assert not panel.warning.get_visible() and not panel.password.get_visibility()
    assert panel.mask() == 15 and not panel.confirm.get_visibility()
    detail = picture(panel)
    assert detail.get_width() > quick.get_width()
    proof(quick, detail)
    app.window.resize(480, 320)
    wait(lambda: app.overlay.get_allocated_width() <= 490, 'narrow copy')
    pump(.25)
    _, y = panel.action.translate_coordinates(app.overlay, 0, 0)
    assert y + panel.action.get_allocated_height() <= app.overlay.get_allocated_height()
    assert panel.scroll.get_vadjustment().get_upper() > panel.scroll.get_vadjustment().get_page_size()
    app.window.resize(900, 650)
    pump(.25)
    panel.password.set_text(PASS)
    panel.confirm.set_text(PASS.strip())
    panel.action.clicked()
    assert not folder.exists() and 'совпадают' in panel.note.get_text()
    panel.confirm.set_text(PASS)
    panel.action.clicked()
    assert panel.done and not panel.password.get_text() and not panel.confirm.get_text(), panel.note.get_text()
    assert list(folder.iterdir()) == [folder / FILENAME]
    blob = (folder / FILENAME).read_bytes()
    assert b'example.invalid' not in blob and unseal(blob, PASS) == DATA
    panel.action.clicked()
    assert not app.portable_panel
    panel = menu(app)
    panel.path.set_text(str(folder))
    panel.action.clicked()
    assert not panel.done and 'не пуста' in panel.note.get_text()
    assert (folder / FILENAME).read_bytes() == blob
    panel.path.set_text(str(root / 'plain'))
    panel.action.clicked()
    assert panel.done and unseal((root / 'plain' / FILENAME).read_bytes(), None) == DATA
    assert not sink.read_bytes() and len(app.ws.pages) == 1 and not pane.endpoint
    print('PASS PORTABLE real chevron A/B state, narrow scroll, masked fields, exclusive plain/encrypted create')
    return panel


def active_child():
    def prop(window, key):
        p = window.get_full_property(keyboard.intern_atom(key), X.AnyPropertyType)
        return p.value if p is not None else None

    from Xlib.error import BadWindow
    try:
        active = prop(keyboard.screen().root, '_NET_ACTIVE_WINDOW')
        if active is not None and active[0]:
            win = keyboard.create_resource_object('window', active[0])
            pid = prop(win, '_NET_WM_PID')
            title = prop(win, '_NET_WM_NAME')
            if pid is not None and pid[0] != os.getpid() and title:
                return pid[0], bytes(title).decode('utf-8', 'replace')
    except BadWindow:
        pass
    return None, ''


def child(panel, root):
    panel.open.clicked()
    assert not panel.app.portable_panel
    wait(lambda: active_child()[1] == 'Открыть переносную папку', 'new process chooser')
    pid, _ = active_child()
    proc = Path('/proc') / str(pid)
    argv = (proc / 'cmdline').read_bytes().split(b'\0')
    assert argv[-2] == b'--portable-open' and os.fsencode(root / 'plain') not in argv
    assert PASS.encode() not in (proc / 'environ').read_bytes()
    pump(.25)
    for char in str(root / 'plain'):
        key({'/': 'slash', '_': 'underscore', '-': 'minus'}.get(char, char))
    key('Return')
    wait(lambda: active_child() == (pid, 'Vulporyn · Переносная папка'), 'portable window')
    pump(.7)
    children = set()
    for path in (proc / 'task').glob('*/children'):
        try:
            children.update(path.read_text().split())
        except FileNotFoundError:
            pass
    comm = [(Path('/proc') / p / 'comm').read_text().strip() for p in children if (Path('/proc') / p).exists()]
    assert 'bash' in comm and 'ssh' not in comm, comm
    assert active_child()[0] == pid
    for name in ('e', 'x', 'i', 't', 'Return'):
        key(name)
    wait(lambda: not proc.exists(), 'child exited')
    assert panel.app.ws.focus.pid and not (root / 'input').read_bytes()
    print('PASS PORTABLE separate --portable-open PID, local Bash only, source PTY unchanged')


def unlock(folder):
    # Drive Gtk.Dialog.run() through its own GTK main context; an exception in
    # a GLib callback must fail the test, not leave the nested loop waiting.
    errors = []
    steps = iter(('path', 'bad', 'good'))

    def step():
        dialog = next((w for w in Gtk.Window.list_toplevels() if isinstance(w, Gtk.Dialog)
                       and w.get_title() == 'Открыть переносную папку' and w.get_mapped()), None)
        if not dialog:
            return True
        try:
            field = dialog.get_focus()
            assert isinstance(field, Gtk.Entry)
            action = next(steps)
            assert field.get_visibility() == (action == 'path')
            if action == 'good':
                assert not field.get_text()
            field.set_text({'path': str(folder), 'bad': PASS.strip(), 'good': PASS}[action])
            dialog.response(Gtk.ResponseType.OK)
            return action != 'good'
        except Exception as exc:
            errors.append(exc)
            dialog.response(Gtk.ResponseType.CANCEL)
            return False

    GLib.timeout_add(200, step)
    session = open_folder()
    assert not errors and session and encode(session.state) == DATA, errors
    return session


def exercise_settings(root, owner):
    folder = root / 'disk'
    portable = Desktop(unlock(folder))
    try:
        pane = portable.ws.focus
        wait(lambda: pane.pid and pane.term.get_mapped(), 'portable VTE mapped and spawned')
        wait(pane.command_target, 'portable foreground shell')
        # Cinnamon can ignore a time-zero present() after the child exits.
        # Use the guest X server clock, not the timestamp of an earlier click.
        import gi
        gi.require_version('GdkX11', '3.0')
        from gi.repository import GdkX11
        portable.window.present_with_time(GdkX11.x11_get_server_time(portable.window.get_window()))
        wait(portable.window.is_active, 'portable toplevel focus')
        wait(pane.term.is_focus, 'portable terminal focus')
        assert pane.endpoint is None and len(portable.ws.pages) == 1
        env = (Path('/proc') / str(pane.pid) / 'environ').read_bytes().split(b'\0')
        assert b'XDG_CONFIG_HOME=' + os.fsencode(root / 'local') in env
        assert not any(PASS.encode() in pair or b'VULPORYN_OPEN_PORTABLE=' in pair for pair in env)
        assert portable.log_mode == 'accent' and portable.keys.lookup('F9') == 'ssh'
        assert not portable.suggestions and not portable.transfers.compare
        key('F9')
        wait(lambda: portable.manager and portable.manager.query.is_focus(), 'F9 portable manager')
        m = portable.manager
        assert m.wide and m.preference == 'left' and m.current().tags == ('api',)
        m.switch('catalog')
        m.make_default.clicked()
        m.left.set_active(False)
        m.edit.clicked()
        assert m.editing and not m.auth.get_sensitive() and m.auth.get_active_id() == 'auto'
        m.name.set_text('portable-only')
        m.save.clicked()
        assert not m.editing and m.current().name == 'portable-only', m.error.get_text()
        m.close()
        portable.edit_keys()
        editor = portable.editor
        wait(lambda: editor.query.is_focus() and editor.panel.get_mapped(), 'key editor')
        editor.query.set_text('F9')
        assert editor.current() == 'ssh'
        editor.begin(None, editor.rows.get_selected_row())
        key('F8')
        assert portable.keys.lookup('F8') == 'ssh', editor.note.get_text()
        editor.close()
        # The menu item owns the submenu and must outlive the radio actions.
        themes = portable.themes_menu()
        sections = {item.get_label(): item.get_submenu() for item in themes.get_submenu().get_children()}
        sections['Форма SSH'].get_children()[0].activate()
        sections['Подсветка логов'].get_children()[-1].activate()
        themes.destroy()
        assert portable.log_mode == 'off'
        portable.open_spaces()
        assert portable.spaces and not portable.spaces.store.items
        portable.spaces.store.switch('layout')
        portable.spaces.close()
        portable.open_spaces()
        assert portable.spaces.store.view == 'layout'
        portable.spaces.close()
        portable.run('commands')
        assert portable.commands and portable.commands.library.items
        portable.commands.library.save([])
        portable.commands.close()
        portable.run('commands')
        assert portable.commands and not portable.commands.library.items
        portable.commands.close()
        print('PASS PORTABLE commands and workspaces in memory only')
        portable.toggle_suggestions(Gtk.CheckButton(active=True))
        portable.transfers.toggle_compare(Gtk.CheckButton(active=True))
        assert portable.transfers.compare and portable.suggestions
        assert owner.keys.lookup('F9') == 'ssh' and owner.log_mode == 'accent'
        saved = attach(folder, PASS)
        assert (saved.state.view, saved.state.filters, saved.state.editor, saved.state.log) == ('catalog', 'row', 'inline', 'off')
        assert saved.state.items[0].name == 'portable-only' and saved.keys().lookup('F8') == 'ssh'
        assert not any(b'portable-only' in f.read_bytes() for f in Path(portable.runtime()).rglob('*') if f.is_file())
        blob = (folder / FILENAME).read_bytes()
        assert b'portable-only' not in blob and blob.startswith(b'VPE1')
        folder.rename(root / 'gone')
        portable.ssh()
        m = portable.manager
        m.edit.clicked()
        m.name.set_text('should-fail')
        m.save.clicked()
        assert m.editing and m.error.get_visible() and not folder.exists()
        assert (root / 'gone' / FILENAME).read_bytes() == blob
        assert len(portable.ws.pages) == 1 and not pane.endpoint
        print('PASS PORTABLE GTK wrong password, SSH manager, appearance, hotkeys, disconnect refusal')
    finally:
        portable.shutdown()
        pump()


interop()
with tempfile.TemporaryDirectory(prefix='vp', dir='/tmp') as tmp:
    root = Path(tmp)
    disk_checks(root)
    os.environ['XDG_CONFIG_HOME'] = str(root / 'local')  # Disposable test fixture only.
    os.environ['SHELL'] = '/bin/bash'
    path = profile_file()
    book = SSHBook(path)
    book.save(replace(decode(DATA).items[0], auth='key', key=str(root / 'private-key'), retry='a' * 96))
    Shortcuts(path.with_name('shortcuts.v1')).assign('ssh', 'F9')
    set_editor_layout(path, 'wide')
    set_filter_layout(path, 'left')
    set_log_mode(path, 'accent')
    for name, value in (('suggestions', b'on\n'), ('conflict-view', b'compare'),
                        ('commands.v1', b'do not read'), ('workspaces.v1', b'do not read')):
        path.with_name(name).write_bytes(value)
    before = snapshot(path.parent)
    owner = Desktop()
    try:
        assert owner.suggestions and owner.transfers.compare
        child(exercise_copy(owner, root), root)
        exercise_settings(root, owner)
        assert snapshot(path.parent) == before and not (root / 'input').read_bytes()
    finally:
        owner.shutdown()
        pump()
print('VP_PORTABLE_PASS')
