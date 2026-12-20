"""Disposable LinuxLab only: XTest → GTK → loopback SFTP. No user files."""
import os
import socket
import tempfile
import time
from pathlib import Path


def main():
    if (socket.gethostname() != 'mint-lab' or getattr(os, 'getuid', lambda: -1)() != 1000
            or set(os.listdir('/sys/class/net')) != {'lo'}
            or Path('/etc/mint-lab').read_text().strip() != 'MINT_LAB_V1'):
        raise SystemExit('Offline LinuxLab only')
    root = Path(tempfile.mkdtemp(dir='/home/lab'))
    os.environ['XDG_CONFIG_HOME'] = str(root)
    from Xlib import X, XK, display
    from Xlib.ext import xtest
    from vulporyn import Desktop
    from vp_core import Endpoint
    from vp_gtk import Gdk, GLib, Gtk

    def spin(duration=.08):
        deadline = time.monotonic() + duration
        while time.monotonic() < deadline:
            for _ in range(25):
                if not Gtk.events_pending():
                    break
                Gtk.main_iteration_do(False)
            time.sleep(.007)

    def wait(fn, why):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            spin(.04)
            if fn():
                return
        raise AssertionError(why)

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

    def click(x, y, button=1):
        xtest.fake_input(keyboard, X.MotionNotify, x=x, y=y)
        keyboard.sync()
        spin()
        for event in (X.ButtonPress, X.ButtonRelease):
            xtest.fake_input(keyboard, event, button)
            keyboard.sync()
            spin()

    def descendants(widget):
        yield widget
        if isinstance(widget, Gtk.Container):
            for child in widget.get_children():
                yield from descendants(child)

    def select(index, path, deadline):
        for dialog in Gtk.Window.list_toplevels():
            if not (isinstance(dialog, Gtk.Dialog) and dialog.get_mapped() and dialog.get_title() == 'Сравнить с…'):
                continue
            try:
                combo, = [w for w in descendants(dialog) if isinstance(w, Gtk.ComboBoxText)]
                entry, = [w for w in descendants(dialog) if isinstance(w, Gtk.Entry)]
                combo.set_active(index)
                assert combo.get_active() == index
                entry.set_text(str(path))
                dialog.response(Gtk.ResponseType.OK)
            except Exception:
                dialog.response(Gtk.ResponseType.CANCEL)
                raise
            return False
        return time.monotonic() < deadline

    folder = root / 'app'
    folder.mkdir()
    src, dst = folder / 'app.toml', folder / 'другой.toml'
    context = b'port = 8080\n' * 40
    old = b'[http]\ntimeout = 15\n' + context + b'[db]\nsize = 10\n'
    new = old.replace(b'15', b'30').replace(b'10', b'25') + b'enabled = true\n'
    src.write_bytes(old)
    dst.write_bytes(new)
    link, fifo = folder / 'link', folder / 'pipe'
    link.symlink_to(dst)
    os.mkfifo(fifo)
    app = Desktop()
    app.new(Endpoint.parse('lab@127.0.0.1:22102'))
    other = app.ws.focus
    wait(other.ready, 'second master')
    app.new(Endpoint.parse('lab@127.0.0.1:22101'))
    pane = app.ws.focus
    wait(pane.ready, 'first master')
    app.window.present()
    wait(app.window.is_active, 'window focus')

    def start(index, path, compact=False):
        if compact:
            chord('Control_L', 'Shift_L', 'g')
            wait(lambda: app.compact and all(s.usable() for s in app.compact.sides), 'two panels')
            panel = app.compact.sides[1]
        else:
            pane.files()
            panel = pane.panel
        panel.open(str(folder))
        wait(lambda: panel.usable() and panel.path == str(folder), 'source listing')
        idx = next(i for i, row in enumerate(panel.rows) if row[0] == src.name)
        panel.cursor(idx)
        wait(lambda: panel.tree.get_mapped() and (compact or panel.tree.has_focus()), 'file list focus')
        assert panel.edit_target(idx), 'stale source before click'
        pointer = Gdk.Display.get_default().get_default_seat().get_pointer()

        def over_row():
            win = panel.tree.get_bin_window()
            _, x, y = win.get_origin()
            row = panel.tree.get_background_area(Gtk.TreePath.new_from_indices([idx]), None)
            if row.height < 2:
                return False
            xtest.fake_input(keyboard, X.MotionNotify, x=x + 95, y=y + row.y + row.height // 2)
            keyboard.sync()
            window, u, v = pointer.get_window_at_position()
            hit = panel.tree.get_path_at_pos(u, v) if window == win else None
            return hit and hit[0].get_indices()[0] == idx

        wait(over_row, 'Cinnamon pointer over selected file')
        for event in (X.ButtonPress, X.ButtonRelease):
            xtest.fake_input(keyboard, event, 3)
            keyboard.sync()
            spin()
        wait(lambda: panel.edit_menu and panel.edit_menu.get_mapped(), 'menu')
        menu = panel.edit_menu
        item, = [w for w in menu.get_children() if w.get_label() == 'Сравнить с…']
        _, x, y = menu.get_window().get_origin()
        rect = item.get_allocation()
        GLib.timeout_add(60, select, index, path, time.monotonic() + 5)
        click(x + rect.x + rect.width // 2, y + rect.y + rect.height // 2)
        wait(lambda: app.diff and not app.diff.busy and app.window.is_active(), 'read result')
        spin(.2)
        assert app.bar.get_allocated_height() == 30 and pane.term.get_allocated_height() > 40
        return app.diff

    def escape():
        chord('Escape')
        wait(lambda: app.diff is None and pane.term.has_focus(), 'Esc and terminal focus')

    def proof(name):
        w = app.window.get_window()
        image = Gdk.pixbuf_get_from_window(w, 0, 0, w.get_width(), w.get_height())
        image.savev('/tmp/' + name + '.png', 'png', [], [])

    try:
        ui = start(0, dst)
        assert ui.view.result.counts == (2, 0, 1) and not ui.view.split
        assert ui.view.current == 0 and ui.view.lines[0].count == 1
        proof('diff-a')
        _, x, y = ui.area.get_window().get_origin()
        click(x + 24, y + 10)
        assert ui.view.expanded
        chord('F7')
        assert ui.view.current == 1
        ui.b.clicked()
        spin(.25)
        assert ui.view.split and ui.view.current == 1 and ui.v.get_value() > 0
        assert ui.view.lines[-1].left is None
        proof('desktop')
        ui.a.clicked()
        assert not ui.view.split and ui.view.current == 1
        chord('Shift_L', 'F7')
        assert ui.view.current == 0
        escape()
        print('PASS DIFF LOCAL XTEST MENU A B FOLD ALIGN F7 SHIFT ESC')
        ui = start(1, src)
        assert ui.status == 'equal'
        escape()
        ui = start(2, dst, True)
        assert ui.uses(other) and ui.view.result.counts == (2, 0, 1)
        app.set_locked(app.ws.owner(other), True)
        assert app.diff is None and ui.cancel.is_set()
        app.set_locked(app.ws.owner(other), False)
        pane.term.grab_focus()
        print('PASS DIFF SAME EQUAL COMPACT SECOND MASTER LOCK')
        binary = folder / 'raw'
        binary.write_bytes(b'\x00\xff')
        for index, path, status in [(1, binary, 'binary'), (0, link, 'error'), (1, link, 'error'),
                                    (0, fifo, 'error'), (1, fifo, 'error')]:
            assert start(index, path).status == status
            escape()
        assert src.read_bytes() == old and dst.read_bytes() == new
        assert set(folder.iterdir()) == {src, dst, binary, link, fifo}
        assert link.is_symlink() and fifo.is_fifo() and pane.ready() and other.ready()
        print('PASS DIFF BINARY SYMLINK FIFO READ ONLY')
    finally:
        app.shutdown()
        keyboard.close()


if __name__ == '__main__':
    main()
