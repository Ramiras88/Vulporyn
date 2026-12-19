"""Disposable LinuxLab: real GTK and SFTP, fixture bytes only."""

import os
import socket
import tempfile
import time
from codecs import BOM_UTF8
from pathlib import Path
from unittest.mock import patch


def main():
    if (socket.gethostname() != 'mint-lab' or getattr(os, 'getuid', lambda: -1)() != 1000
            or set(os.listdir('/sys/class/net')) != {'lo'}
            or Path('/etc/mint-lab').read_text().strip() != 'MINT_LAB_V1'):
        raise SystemExit('Offline LinuxLab only')
    root = Path(tempfile.mkdtemp(dir='/home/lab'))
    os.environ['XDG_CONFIG_HOME'] = str(root)
    from vulporyn import Desktop, Gtk
    from vp_core import Endpoint
    from vp_files import _binding
    import vp_edit as edit
    import vp_sftp as s

    def spin(duration=.08):
        deadline = time.monotonic() + duration
        while time.monotonic() < deadline:
            for _ in range(25):
                if not Gtk.events_pending():
                    break
                Gtk.main_iteration_do(False)
            time.sleep(.007)

    def wait(fn, why):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            spin(.04)
            if fn():
                return
        raise AssertionError(why)

    app = Desktop()
    endpoint = Endpoint.parse('lab@127.0.0.1:22101')
    app.new(endpoint)
    pane = app.ws.focus
    wait(pane.ready, 'master')
    folder = root / 'app'
    folder.mkdir()
    path = folder / 'конфиг.ini'
    base = BOM_UTF8 + b'[app]\r\nthreads = 2\r\ntimeout = 10\r\n'
    path.write_bytes(base)
    path.chmod(0o750)
    pin = _binding(pane)[1]
    assert hasattr(edit, 'File'), 'no guarded SFTP editor transport'
    file = edit.File(pane.remote, pin, str(path))
    doc = file.load()
    assert doc.raw == base
    mine = doc.text.replace('2', '4')
    doc = file.save(doc, mine)
    assert path.read_bytes() == doc.raw == base.replace(b'2', b'4')
    assert path.stat().st_mode & 0o7777 == 0o750
    assert list(folder.iterdir()) == [path]
    print('PASS EDIT BYTES BOM CRLF mode 0750')
    def refused(fn, expected=(ValueError, OSError)):
        try:
            fn()
        except expected as error:
            return error
        raise AssertionError('unsafe operation accepted')

    stamp = path.stat().st_mtime_ns
    theirs = doc.raw.replace(b'4', b'8')

    def change(data=theirs):
        path.write_bytes(data)
        os.utime(path, ns=(stamp, stamp))

    change()
    conflict = refused(lambda: file.save(doc, 'new'), edit.Changed)
    assert conflict.current.raw == theirs and path.read_bytes() == theirs
    assert list(folder.iterdir()) == [path]
    change(doc.raw)
    path.chmod(0o700)
    refused(lambda: file.save(doc, 'new'), edit.Changed)
    path.chmod(0o4750)
    refused(file.load)
    path.chmod(0o400)
    refused(lambda: file.save(file.load(), 'new'), PermissionError)
    path.chmod(0o750)
    link = folder / 'link'
    link.symlink_to(path)
    refused(edit.File(pane.remote, pin, str(link)).load)
    link.unlink()
    for invalid in [b'x' * (2**20 + 1), b'a\0', b'\xff', b'x\r\ny\n']:
        change(invalid)
        refused(file.load)
    change(doc.raw)
    print('PASS EDIT GUARDS same size+mtime, mode, special bits, symlink, NUL, size, UTF8, mixed')

    write, publish = s._Remote.write, s._Remote.publish

    def late(side, handle, offset, part):
        write(side, handle, offset, part)
        stage, = folder.glob('.vp-edit-*/new')
        assert stage.stat().st_mode & 0o777 == 0o600
        assert stage.parent.stat().st_mode & 0o777 == 0o700
        change()

    with patch.object(s._Remote, 'write', late), patch.object(s._Remote, 'publish', side_effect=AssertionError):
        refused(lambda: file.save(doc, 'new'), edit.Changed)
    assert path.read_bytes() == theirs and list(folder.iterdir()) == [path]
    change(doc.raw)

    def at_rename(side, source, target):
        if source == str(path):
            change()
        publish(side, source, target)

    with patch.object(s._Remote, 'publish', at_rename):
        refused(lambda: file.save(doc, 'new'), edit.Changed)
    assert path.read_bytes() == theirs and list(folder.iterdir()) == [path]
    change(doc.raw)

    def new_arrival(side, source, target):
        if source.endswith('/new'):
            Path(target).write_bytes(b'arrival')
        publish(side, source, target)

    with patch.object(s._Remote, 'publish', new_arrival):
        refused(lambda: file.save(doc, 'new'))
    backup, = folder.glob('.vp-edit-*/old')
    assert path.read_bytes() == b'arrival' and backup.read_bytes() == doc.raw
    backup.unlink()
    backup.parent.rmdir()
    change(theirs)
    print('PASS EDIT RACE post-stage, moved bytes, no-clobber rollback, retained backup')
    sibling = Path(str(path) + '.mine')
    assert hasattr(file, 'copy'), 'explicit private copy missing'
    with patch.object(s._Remote, 'publish', new_arrival):
        refused(lambda: file.copy(doc, 'new'))
    assert sibling.read_bytes() == b'arrival' and path.read_bytes() == theirs
    refused(lambda: file.copy(doc, 'new'))
    sibling.unlink()
    file.copy(doc, 'test\n')
    assert sibling.read_bytes() == BOM_UTF8 + b'test\r\n' and sibling.stat().st_mode & 0o777 == 0o600
    sibling.unlink()
    assert list(folder.iterdir()) == [path]
    print('PASS EDIT COPY private, no overwrite even at rename')
    latest = file.load()

    def late_writer(side, source, target):
        publish(side, source, target)
        if source.endswith('/new'):
            Path(source).with_name('old').write_bytes(b'late change')

    with patch.object(s._Remote, 'publish', late_writer):
        problem = refused(lambda: file.save(latest, 'post publish'), (edit.Changed, OSError))
    backup, = folder.glob('.vp-edit-*/old')
    assert backup.read_bytes() == b'late change' and path.read_bytes() == BOM_UTF8 + b'post publish'
    assert not isinstance(problem, edit.Changed), 'false unchanged notification after publish'
    assert problem.backup == str(backup)
    backup.unlink()
    backup.parent.rmdir()
    print('PASS EDIT RECOVERY late writer backup retained; ambiguous publish distinguished')

    from vp_gtk import Gdk, GdkPixbuf, GLib
    from Xlib import X, XK, display
    from Xlib.ext import xtest

    keyboard = display.Display()

    def chord(*keys):
        codes = [keyboard.keysym_to_keycode(XK.string_to_keysym(k)) for k in keys]
        assert all(codes)
        for code in codes:
            xtest.fake_input(keyboard, X.KeyPress, code)
        for code in reversed(codes):
            xtest.fake_input(keyboard, X.KeyRelease, code)
        keyboard.sync()
        spin(.16)

    def click_at(x, y, button=1):
        xtest.fake_input(keyboard, X.MotionNotify, x=x, y=y)
        keyboard.sync()
        spin()
        for event in (X.ButtonPress, X.ButtonRelease):
            xtest.fake_input(keyboard, event, button)
            keyboard.sync()
            spin()

    def open_list():
        app.window.present()
        wait(lambda: app.window.is_active(), 'main focus')
        pane.files()
        panel = pane.panel
        panel.open(str(folder))
        wait(lambda: panel.usable() and panel.tree.has_focus(), 'list focus')
        panel.cursor(next(i for i, row in enumerate(panel.rows) if row[0] == path.name))
        spin(.2)
        return panel

    def editor():
        wait(lambda: getattr(app, 'file_editor', None) and app.file_editor.doc
             and not app.file_editor.busy and app.file_editor.view.has_focus(), 'F4 editor')
        return app.file_editor

    def answer(response):
        for window in Gtk.Window.list_toplevels():
            if isinstance(window, Gtk.MessageDialog) and window.get_mapped():
                answers.append(response)
                window.response(response)
                return False
        return True

    answers = []
    change(base)
    panel = open_list()
    chord('F4')
    ui = editor()
    assert ui.doc.raw == base and str(path) in ui.caption.get_text()
    assert endpoint.label in ui.caption.get_text()
    clip = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    primary = Gtk.Clipboard.get(Gdk.SELECTION_PRIMARY)
    for selection in (clip, primary):
        selection.set_text('fixture', -1)
    chord('Control_L', 'a')
    assert ui.buffer.get_has_selection()
    chord('Control_L', 'c')
    chord('Control_L', 'x')
    assert ui.text() == doc.text.replace('4', '2')
    chord('x')
    assert ui.text() == 'x' and ui.buffer.get_modified()
    ui.buffer.insert_at_cursor('x' * 2**20)
    assert ui.text() == 'x'

    assert primary.wait_for_text() == clip.wait_for_text() == 'fixture'
    ui.buffer.set_text(mine)
    chord('Control_L', 's')
    wait(lambda: not ui.busy and ui.doc.raw == doc.raw, 'save by keyboard')
    assert path.read_bytes() == doc.raw
    ui.buffer.set_text(mine.replace('10', '60'))
    spin(.25)
    w = ui.window.get_window()
    width, height = w.get_width(), w.get_height()
    proof = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, width * 2, height)
    Gdk.pixbuf_get_from_window(w, 0, 0, width, height).copy_area(0, 0, width, height, proof, 0, 0)
    change(theirs.replace(b'10', b'30'))
    ui.save_button.clicked()
    wait(lambda: ui.conflict and not ui.busy, 'conflict')
    assert ui.copy_button.get_label() == 'Сохранить копию'
    assert ui.back.get_label() == 'К правкам'
    spin(.4)
    assert width == w.get_width() and height == w.get_height()
    assert len(ui.lines.get_children()) == 4
    Gdk.pixbuf_get_from_window(w, 0, 0, width, height).copy_area(0, 0, width, height, proof, width, 0)
    proof.savev('/tmp/desktop.png', 'png', [], [])
    ui.back.clicked()
    assert ui.text() == mine.replace('10', '60')
    GLib.timeout_add(70, answer, Gtk.ResponseType.NO)
    ui.window.close()
    wait(lambda: answers, 'cancel discard')
    assert app.file_editor is ui
    wait(ui.view.has_focus, 'editor refocused after modal')
    chord('Control_L', 's')
    wait(lambda: ui.conflict and not ui.busy, 'retry conflict')
    sibling.write_bytes(b'protected')
    ui.copy_button.clicked()
    wait(lambda: not ui.busy, 'copy collision')
    assert app.file_editor is ui and sibling.read_bytes() == b'protected'
    sibling.unlink()
    ui.copy_button.clicked()
    wait(lambda: not app.file_editor, 'copy completion')
    assert sibling.read_bytes() == doc.raw.replace(b'10', b'60')
    assert path.read_bytes() == theirs.replace(b'10', b'30')
    assert primary.wait_for_text() == clip.wait_for_text() == 'fixture'
    print('PASS EDIT GTK F4 Ctrl+S conflict back discard cancel copy clipboard', width, height)

    wait(panel.usable, 'panel after copy')
    idx = next(i for i, row in enumerate(panel.rows) if row[0] == path.name)
    _, x, y = panel.tree.get_bin_window().get_origin()
    row = panel.tree.get_background_area(Gtk.TreePath.new_from_indices([idx]), None)
    click_at(x + 95, y + row.y + row.height // 2, 3)
    wait(lambda: panel.edit_menu and panel.edit_menu.get_mapped(), 'popup')
    menu = panel.edit_menu
    item, = [item for item in menu.get_children() if item.get_label() == 'Редактировать']
    _, x, y = menu.get_window().get_origin()
    rect = item.get_allocation()
    click_at(x + rect.x + rect.width // 2, y + rect.y + rect.height // 2)
    ui = editor()
    ui.buffer.set_text('not published')
    before = path.read_bytes()
    pane.term.feed_child(b'exit\r')
    wait(lambda: not pane.pid, 'SSH ended')
    app.new(endpoint)
    wait(app.ws.focus.ready, 'replacement master')
    with patch.object(s, '_side', side_effect=AssertionError) as attempt:
        ui.save_button.clicked()
        spin(.3)
        assert not attempt.called and path.read_bytes() == before and ui.text() == 'not published'
    GLib.timeout_add(70, answer, Gtk.ResponseType.YES)
    ui.window.close()
    wait(lambda: not app.file_editor, 'discard')
    assert answers == [Gtk.ResponseType.NO, Gtk.ResponseType.YES]
    print('PASS EDIT MENU XTEST right-click, stale master blocked, explicit discard')
    app.new()
    manual = app.ws.focus
    wait(manual.ready, 'manual shell')
    manual.term.feed_child(b'ssh lab-one\r')
    wait(lambda: manual.foreground()[0], 'manual SSH')
    app.window.present()
    wait(lambda: manual.term.has_focus(), 'manual SSH focus')
    chord('Control_L', 'Shift_L', 'g')
    wait(lambda: app.compact and all(side.usable() for side in app.compact.sides), 'two panels')
    assert app.compact
    local, remote = app.compact.sides
    assert not local.edit_target(0) and not local.key('F4', False, False, False)
    assert remote.pane is manual
    remote.open(str(folder))
    wait(remote.usable, 'manual list')
    remote.tree.grab_focus()
    remote.cursor(next(i for i, row in enumerate(remote.rows) if row[0] == path.name))
    wait(remote.tree.has_focus, 'manual tree')
    chord('F4')
    ui = editor()
    assert ui.pane is manual and ui.doc.raw == path.read_bytes()
    chord('Escape')
    wait(lambda: not app.file_editor, 'clean escape')
    print('PASS EDIT COMPACT manual SSH F4 remote only, Esc')
    file = edit.File(manual.remote, _binding(manual)[1], str(path))
    latest = file.load()
    sibling.unlink()
    absent = s._absent

    def swapped(side, paths):
        absent(side, paths)
        for stage in folder.glob('.vp-edit-*/new'):
            stage.unlink()
            stage.symlink_to(path)

    with patch.object(s, '_absent', swapped):
        refused(lambda: file.copy(latest, 'new'))
    assert not sibling.is_symlink() and not sibling.exists(), 'published substituted copy stage'
    stage, = folder.glob('.vp-edit-*/new')
    assert stage.is_symlink() and path.read_bytes() == latest.raw
    stage.unlink()
    stage.parent.rmdir()
    print('PASS EDIT STAGE substituted copy symlink neither published nor removed')
    app.shutdown()


if __name__ == '__main__':
    main()
