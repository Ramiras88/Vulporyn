"""Exercise the Linux application with disposable shells, no SSH config, no network.
Run inside a private X display. Optional argument: screenshot filename under /tmp.
"""

import os
import sys
import tempfile
import time
from pathlib import Path


def run(tmp):
    root = Path(tmp)
    os.environ.update(
        HOME=tmp,
        SHELL="/bin/bash",
        HISTFILE="/dev/null",
        XDG_CONFIG_HOME=tmp + "/config",
        XDG_CACHE_HOME=tmp + "/cache",
        INPUTRC="/dev/null",
        GSETTINGS_BACKEND="memory",
    )
    os.chdir(tmp)
    from vp_gtk import Gdk, GLib, Gtk
    from vulporyn import Desktop

    app = Desktop()
    error = []

    def failure(exc, val, tb):
        import traceback

        traceback.print_exception(exc, val, tb)
        error.append(val)

    sys.excepthook = failure

    def until(check, label, timeout=14):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for i in range(32):
                if not Gtk.events_pending():
                    break
                Gtk.main_iteration_do(False)
            if error:
                raise error.pop()
            if check():
                return
            time.sleep(0.025)
        raise AssertionError("timeout: " + label)

    def pause(seconds=0.25):
        start = time.monotonic()
        until(lambda: time.monotonic() > start + seconds, "render")

    def key(name, mods=0):
        ev = Gdk.Event.new(Gdk.EventType.KEY_PRESS)
        ev.keyval = Gdk.keyval_from_name(name)
        ev.state = mods
        ev.window = app.window.get_window()
        ev.send_event = True
        assert app.window.emit("key-press-event", ev), name
        pause(0.12)

    ctrl = Gdk.ModifierType.CONTROL_MASK
    chord = ctrl | Gdk.ModifierType.SHIFT_MASK
    alt = Gdk.ModifierType.MOD1_MASK

    def ready(p):
        until(lambda: p.pid and p.term.get_column_count() >= 20, "spawn")

    def typed(p, cmd):
        p.term.feed_child((cmd + "\r").encode())

    try:
        a = app.ws.focus
        ready(a)
        pause()
        assert app.bar.get_allocated_height() == 30, app.bar.get_allocated_height()
        assert a.panel is None
        typed(a, "printf 'Живой терминал\\n'; printf left > left.ok")
        until(lambda: (root / "left.ok").exists(), "PTY marker")
        key("T", chord)
        b = app.ws.focus
        ready(b)
        assert b is not a and len(app.ws.pages) == 2
        key("1", alt)
        assert app.ws.focus is a
        key("E", chord)
        c = app.ws.focus
        ready(c)
        pause()
        assert a.term.get_allocated_width() < app.window.get_allocated_width() * 0.75
        key("Left", alt)
        assert app.ws.focus is a
        key("O", chord)
        pause()
        assert a.term.get_allocated_height() < app.window.get_allocated_height() * 0.75
        key("Down", alt)
        assert app.ws.focus is c
        key("E", chord)
        app.window.resize(1030, 660)
        pause()
        assert app.ws.focus is c and len({a.pid, b.pid, c.pid}) == 3
        assert abs(a.term.get_column_count() - c.term.get_column_count()) <= 2
        assert not app.key(app.window, make_key(Gdk, app, "F10"))
        print(
            "PASS desktop: live PTYs, 30px, tabs, Alt, split/reorient/resize without restart",
            flush=True,
        )
        (root / "source/project").mkdir(parents=True)
        (root / "dest").mkdir()
        (root / "source/a.bin").write_bytes(b"\x00\xffA")
        (root / "source/middle").write_text("skip")
        (root / "source/project/данные.txt").write_text("да")
        typed(a, 'cd source; printf "\\033[2J\\033[H"; ls --color=always')
        typed(c, 'cd dest; printf "\\033[2J\\033[H"; pwd')
        until(
            lambda: a.cwd() == str(root / "source") and c.cwd() == str(root / "dest"),
            "isolated cwd",
        )
        key("Left", alt)
        key("F", chord)
        until(lambda: a.panel and len(a.panel.rows) == 3, "listing")
        key("Insert")
        key("Down")
        key("Insert")
        assert sorted(a.panel.chosen()) == ["middle", "project"], a.panel.chosen()
        key("c", ctrl)
        key("Right", alt)
        key("F", chord)
        until(lambda: c.panel and c.panel.path == str(root / "dest"), "destination")
        pause(0.6)
        if len(sys.argv) > 1:
            window = app.window.get_window()
            image = Gdk.pixbuf_get_from_window(
                window, 0, 0, window.get_width(), window.get_height()
            )
            image.savev(sys.argv[1], "png", [], [])
        seen = []

        def answer(yes):
            def respond():
                for w in Gtk.Window.list_toplevels():
                    if isinstance(w, Gtk.MessageDialog) and w.get_visible():
                        seen.append(yes)
                        w.response(Gtk.ResponseType.YES if yes else Gtk.ResponseType.NO)
                        return False
                return True

            GLib.timeout_add(75, respond)

        answer(False)
        key("v", ctrl)
        assert seen == [False] and not list((root / "dest").iterdir())
        answer(True)
        key("v", ctrl)
        until(
            lambda: (
                (root / "dest/middle").is_file() and (root / "dest/project/данные.txt").is_file()
            ),
            "copy",
        )
        assert seen == [False, True] and not (root / "dest/a.bin").exists()
        assert (root / "dest/project/данные.txt").read_text() == "да"
        assert (root / "dest/middle").read_text() == "skip"
        print(
            "PASS GUI: Insert, skipped row, cancel/accept, group contents, no duplicate prompt",
            flush=True,
        )
        until(lambda: not app.jobs, "idle")
        key("F", chord)
        typed(c, "exit")
        until(lambda: not app.ws.owner(c), "exit half")
        assert app.ws.focus is a
        key("2", alt)
        assert app.ws.focus is b
        typed(b, "exit")
        until(lambda: not app.ws.owner(b), "exit tab")
        typed(a, "exit")
        until(lambda: not app.ws.pages, "exit last")
        print("PASS exit: pane, tab, final shutdown", flush=True)
    finally:
        if app.ws.pages:
            app.shutdown()


def make_key(Gdk, app, name):
    ev = Gdk.Event.new(Gdk.EventType.KEY_PRESS)
    ev.keyval = Gdk.keyval_from_name(name)
    ev.window = app.window.get_window()
    ev.send_event = True
    return ev


if __name__ == "__main__":
    before = os.getcwd()
    with tempfile.TemporaryDirectory(prefix="vp-ui-") as tmp:
        try:
            run(tmp)
        finally:
            os.chdir(before)
