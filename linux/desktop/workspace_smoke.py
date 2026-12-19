"""Opt-in offline GTK/VTE acceptance in disposable Mint LinuxLab, never the host."""

import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

if not (sys.platform == "linux" and os.getuid() == 1000 and os.uname().nodename == "mint-lab"
        and Path("/etc/mint-lab").read_text().strip() == "MINT_LAB_V1"
        and os.listdir("/sys/class/net") == ["lo"]):
    raise SystemExit("Use a disposable offline LinuxLab snapshot")

root = Path(os.environ.get("WS_SOURCE", Path(__file__).parent))
sys.path.insert(0, str(root))
import vulporyn as vp
from vp_gtk import Gdk, GLib, Gtk
from Xlib import X, XK, display
from Xlib.ext import xtest

assert Path(vp.__file__).parent == root
GLib.set_prgname("vulporyn")
Gdk.set_program_class("Vulporyn")
GLib.set_application_name("Vulporyn")
context = GLib.MainContext.default()
keyboard = display.Display()


def pump(seconds=.15):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not context.iteration(False):
            time.sleep(.005)


def wait(predicate, label):
    end = time.monotonic() + 8
    while not predicate():
        assert time.monotonic() < end, label
        pump(.04)


def click(widget):
    _, x, y = app.window.get_window().get_origin()
    dx, dy = widget.translate_coordinates(
        app.window, widget.get_allocated_width() // 2, widget.get_allocated_height() // 2
    )
    xtest.fake_input(keyboard, X.MotionNotify, x=x + dx, y=y + dy)
    keyboard.sync()
    pump(.06)
    xtest.fake_input(keyboard, X.ButtonPress, 1)
    xtest.fake_input(keyboard, X.ButtonRelease, 1)
    keyboard.sync()
    pump()


def key(name):
    code = keyboard.keysym_to_keycode(XK.string_to_keysym(name))
    xtest.fake_input(keyboard, X.KeyPress, code)
    xtest.fake_input(keyboard, X.KeyRelease, code)
    keyboard.sync()
    pump()


def open_spaces():
    click(app.chevron)
    assert app.popup and app.popup.get_mapped(), "chevron click"
    choices = [item for item in app.popup.get_children() if item.get_label() == "Рабочие пространства…"]
    assert len(choices) == 1, "No workspaces entry in the chevron menu"
    app.popup.select_item(choices[0])
    key("Return")
    pump()
    assert app.spaces, "menu entry"
    return app.spaces


def escape():
    key("Escape")
    assert not app.spaces and app.window.get_focus() == app.ws.focus.term


def exercise(home):
    wait(lambda: app.ws.focus.pid, "local shell")
    assert len(app.ws.pages) == 1 and app.bar.get_allocated_height() == 30
    assert not vp.profile_file().with_name("workspaces.v1").exists()
    app.ws.page.title = "Разработка"
    app.split("vertical")
    wait(lambda: app.ws.focus.pid, "split")
    pair = app.boxes[app.ws.page]
    wait(lambda: pair.pending_ratio is None, "initial split allocation")
    pair.set_position(round(pair.get_allocated_height() * .37))
    pump()
    assert abs(pair.get_position() / pair.get_allocated_height() - .37) < .02
    app.new(start=str(home), program="/bin/sh")
    wait(lambda: app.ws.focus.pid, "sh tab")
    app.pick_tab(app.ws.pages[0])
    pump()
    original = list(app.ws.pages)
    pids = [p.pid for page in original for p in page.panes]
    start = app.ws.focus
    assert start is original[0].panes[1]
    panel = open_spaces()
    assert panel.store.view == "list" and panel.panel.get_allocated_width() <= 320
    click(panel.save_button)
    panel.entry.set_text("Сборка")
    key("Return")
    pump()
    assert len(panel.store.items) == 1
    assert panel.store.items[0]["tabs"][0]["focus"] == 1 and panel.store.items[0]["active"] == 0
    stored = panel.store.items[0]["tabs"][0]["ratio"]
    assert abs(stored - 370) <= 3, stored
    print("VP_LIST", flush=True)
    pump(.8)
    click(panel.rows[0])
    assert panel.add_button.get_mapped()
    click(panel.switch_button)
    xtest.fake_input(keyboard, X.MotionNotify, x=40, y=40)
    keyboard.sync()
    pump(.3)
    assert panel.store.view == "layout" and panel.panel.get_allocated_height() == app.overlay.get_allocated_height()
    print("VP_PREVIEW", flush=True)
    pump(1.0)
    escape()
    assert app.ws.focus is start
    panel = open_spaces()
    assert panel.store.view == "layout"
    click(panel.add_button)
    pump()
    assert app.ws.pages[:2] == original and len(app.ws.pages) == 4
    assert [p.pid for page in original for p in page.panes] == pids
    first, second = app.ws.pages[2:]
    wait(lambda: all(p.pid for page in (first, second) for p in page.panes), "restored PTYs")
    assert app.ws.page is first and app.ws.focus is first.panes[1], (app.ws.pages.index(app.ws.page), first.panes.index(first.current))
    assert app.window.get_focus() == app.ws.focus.term
    assert first.title == "Разработка" and second.current.program == "/bin/sh"
    assert second.current.cwd() == str(home)
    pair = app.boxes[first]
    wait(lambda: pair.pending_ratio is None, "restore split allocation")
    assert pair.get_orientation() == Gtk.Orientation.VERTICAL
    ratio = pair.get_position() / pair.get_allocated_height()
    assert abs(ratio - .37) < .02, (ratio, pair.pending_ratio, stored, pair.get_allocated_height())
    assert len({p.pid for page in app.ws.pages for p in page.panes}) == 6
    assert app.bar.get_allocated_height() == 30
    print("WS_GTK_OK", root, "tabs=2+2 PTYs=6 height=30 ratio=", ratio, flush=True)
    panel = open_spaces()
    with patch("vp_spaces_ui.alert", return_value=False):
        panel.delete_button.clicked()
    assert len(panel.store.items) == 1
    with patch("vp_spaces_ui.alert", return_value=True):
        panel.delete_button.clicked()
    panel.switch_button.clicked()
    pump()
    escape()
    panel = open_spaces()
    assert not panel.store.items and panel.store.view == "list"
    escape()
    print("WS_DELETE_CANCEL_OK", flush=True)
    app.run("files")
    wait(lambda: start is not app.ws.focus and app.ws.focus.panel and app.ws.focus.panel.path, "local files")
    app.ws.focus.panel.open("/tmp")
    wait(lambda: app.ws.focus.panel.path == "/tmp", "different folder from shell")
    panel = open_spaces()
    panel.save_button.clicked()
    panel.entry.set_text("Файлы")
    panel.entry.emit("activate")
    panel.rows[0].clicked()
    panel.add_button.clicked()
    wait(lambda: app.ws.focus.pid, "local files restore")
    assert app.ws.focus.panel is None and app.ws.focus.pending_files == "/tmp"
    app.run("files")
    wait(lambda: app.ws.focus.panel and app.ws.focus.panel.path == "/tmp", "deferred files")
    app.ws.focus.panel.open(str(home))
    wait(lambda: app.ws.focus.panel.path == str(home), "select second folder")
    app.run("compact")
    wait(lambda: app.compact and all(side.path for side in app.compact.sides), "two panels")
    app.compact.sides[0].open("/tmp")
    wait(lambda: app.compact.sides[0].path == "/tmp", "first folder")
    panel = open_spaces()
    panel.save_button.clicked()
    panel.entry.set_text("Пара")
    panel.entry.emit("activate")
    escape_to_compact = app.compact
    panel.close()
    escape_to_compact.close()
    panel = open_spaces()
    panel.rows[1].clicked()
    panel.add_button.clicked()
    wait(lambda: app.ws.focus.pid, "two panel restore")
    assert not app.compact and app.ws.focus.pending_pair
    app.run("compact")
    wait(lambda: app.compact and [s.path for s in app.compact.sides] == ["/tmp", str(home)], "deferred pair")
    app.compact.close()
    print("WS_DEFERRED_FILES_OK", flush=True)


def offline_refusal(home):
    from vp_core import Endpoint, SSHBook, SSHProfile, Workspace
    from vp_files import Job
    from vp_workspaces import Spaces, capture
    from types import SimpleNamespace

    target = SSHProfile(Endpoint.parse("alice@test.invalid:2202"), "Прод", color="iris")
    book = SSHBook(vp.profile_file())
    book.save(target)
    sample = Workspace()
    sample.add(SimpleNamespace(endpoint=target, manual=None, panel=None))
    store = Spaces(vp.profile_file())
    store.save(capture("Только SSH", sample, lambda page: 500, book.items))
    src, dst = home / "src", home / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "x").write_bytes(b"new")
    (dst / "x").write_bytes(b"old")
    original = list(app.ws.pages)
    job = Job(app.ws.focus, str(src), ("x",), None, str(dst))
    app.jobs.append(job)
    app.transfers.dispatch()
    wait(lambda: app.transfers.card, "real local transfer held at conflict")
    answers = []

    def respond(answer):
        def act():
            dialogs = [d for d in Gtk.Window.list_toplevels() if isinstance(d, Gtk.Dialog) and d.get_visible()]
            if not dialogs:
                return True
            dialog = dialogs[0]
            answers.append(dialog.get_title())
            dialog.response(answer)
            return False
        GLib.timeout_add(60, act)

    with patch.object(SSHProfile, "commands", return_value=([sys.executable, "-ISB", "-c", "raise SystemExit(255)"], ["/bin/false"])) as commands:
        panel = open_spaces()
        panel.rows[-1].clicked()
        respond(Gtk.ResponseType.CANCEL)
        panel.add_button.clicked()
        pump()
        assert answers and not commands.called and app.ws.pages == original and app.jobs == [job]
        respond(Gtk.ResponseType.YES)
        panel.add_button.clicked()
        wait(lambda: app.ws.focus.retry_bar, "simulated OpenSSH 255")
        pump(.4)
        assert commands.call_count == 1 and app.ws.focus.endpoint == target
        assert not app.ws.focus.panel and not app.compact and app.ws.pages[:-1] == original
        assert app.jobs == [job] and not job.cancel.is_set()
    app.transfers.special.clicked()
    app.transfers.special.clicked()
    wait(lambda: not app.jobs, "finish original transfer")
    assert (dst / "x").read_bytes() == b"new"
    print("WS_SSH_DIALOG_CANCEL_SIMULATED_255_TRANSFER_OK", flush=True)


def overflow():
    from vp_workspaces import Spaces

    store = Spaces(vp.profile_file())
    while len(store.items) < 32:
        store.save(dict(store.items[0], name=str(len(store.items)).rjust(64, "Я")))
    store.switch("layout")
    app.window.resize(520, 360)
    pump(.3)
    panel = open_spaces()
    assert len(panel.rows) == 32
    wait(lambda: panel.add_button.get_mapped(), "add at narrow width")
    assert panel.add_button.translate_coordinates(panel.panel, 0, 0)[1] < panel.panel.get_allocated_height()
    # The selected layout must remain visible even when the list is full.
    assert len([c for c in panel.panel.get_children() if isinstance(c, Gtk.ScrolledWindow)]) == 2
    key("Up")
    assert app.window.get_focus() == panel.rows[-1]
    key("Return")
    pump(.3)
    assert panel.index == 31 and panel.scroller.get_vadjustment().get_value() > 0
    escape()
    print("WS_OVERFLOW_OK", flush=True)


with tempfile.TemporaryDirectory() as tmp:
    os.environ.update(HOME=tmp, XDG_CONFIG_HOME=tmp, SHELL="/bin/bash")
    os.chdir(tmp)
    app = vp.Desktop()
    try:
        exercise(Path(tmp))
        offline_refusal(Path(tmp))
        overflow()
    finally:
        app.shutdown()
        pump()
