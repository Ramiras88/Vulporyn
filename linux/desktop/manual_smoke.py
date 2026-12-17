"""Disposable vm fixture only: never use the workstation SSH directory."""

import os
import socket
import time
from pathlib import Path

if (
    socket.gethostname() != "vp-gtk"
    or not Path("/supervise.py").exists()
    or set(os.listdir("/sys/class/net")) != {"lo"}
    or os.getuid() != 1000
):
    raise SystemExit("Requires the isolated Vulporyn RAM fixture")
from vp_files import location, send_paths
from vulporyn import Desktop, GLib, Gtk

home = Path.home()
config = home / ".ssh/config"
with config.open("x") as out:
    out.write(
        "Host rff\n HostName 127.0.0.1\n User test\n Port 22101\n StrictHostKeyChecking yes\n"
    )
app = Desktop()


def wait(check, label):
    until = time.monotonic() + 10
    while time.monotonic() < until:
        for _ in range(32):
            if not Gtk.events_pending():
                break
            Gtk.main_iteration_do(False)
        if check():
            return
        time.sleep(0.025)
    raise AssertionError(label)


def typed(p, cmd):
    p.term.feed_child((cmd + "\r").encode())


try:
    left = app.ws.focus
    wait(left.ready, "local shell")
    typed(left, "ssh rff")
    wait(lambda: os.tcgetpgrp(left.term.get_pty().get_fd()) != left.pid, "ssh started")
    wait(lambda: any(p.is_socket() for p in left.control_dir.iterdir()), "login")
    if not left.sync_files():
        fg = os.tcgetpgrp(left.term.get_pty().get_fd())
        proc = Path("/proc") / str(fg)
        print(
            "pid fg",
            left.pid,
            fg,
            (proc / "stat").read_text().split()[:8],
            "socket count",
            sum(p.is_socket() for p in left.control_dir.iterdir()),
        )
        print(
            "exe",
            (proc / "exe").samefile("/usr/bin/ssh"),
            "argv count",
            len((proc / "cmdline").read_bytes().split(b"\0")),
        )
        raise AssertionError("foreground not recognized")
    left.files()
    wait(lambda: left.panel and left.panel.path, "ls")
    assert left.remote and location(left) == "rff" and left.panel.path == str(home), (
        "not SSH",
        location(left),
        left.panel.path,
    )
    print("PASS typed ssh rff, live SFTP HOME")
    left.panel.close()
    src = home / "from"
    src.mkdir()
    dest = home / "to"
    dest.mkdir()
    data = os.urandom(65539)
    item = src / "Тест.bin"
    item.write_bytes(data)
    seen = []

    def respond():
        for dlg in Gtk.Window.list_toplevels():
            if isinstance(dlg, Gtk.MessageDialog) and dlg.get_visible():
                seen.append(dlg.get_property("text"))
                fields = [
                    v for v in dlg.get_message_area().get_children() if isinstance(v, Gtk.Entry)
                ]
                if fields:
                    fields[0].set_text(str(dest))
                dlg.response(Gtk.ResponseType.YES)
                return False
        return True

    GLib.timeout_add(100, respond)
    send_paths(left, [str(item)])
    wait(lambda: len(seen) > 0 and not app.jobs, "one gesture")
    assert len(seen) == 1 and (dest / item.name).read_bytes() == data, seen
    print("PASS direct upload without panel, one approval, edited target + exact bytes")
    left.files()
    wait(lambda: left.panel and left.panel.path, "reopen")
    left.panel.open(str(dest))
    wait(lambda: left.panel.path == str(dest), "folder")
    left.panel.copy()
    assert app.clip
    typed(left, "exit")
    wait(lambda: not left.panel and not app.clip and left.live and left.ready(), "stale cleanup")
    left.files()
    wait(lambda: left.panel and left.panel.path, "local")
    assert left.panel.path == left.cwd() and not left.remote
    print("PASS shell restored; old clipboard + folder discarded")
    left.panel.close()
    typed(left, "ssh -p 22102 test@127.0.0.1")
    wait(lambda: any(p.is_socket() for p in left.control_dir.iterdir()), "login 2")
    assert left.sync_files() and location(left) == "test@127.0.0.1:22102"
    from vp_gtk import Gdk

    folder = src / "проект"
    folder.mkdir()
    (folder / ".bytes").write_bytes(data)
    owner = Gtk.Invisible()
    owner.show()
    clip = Gdk.SELECTION_CLIPBOARD
    Gtk.selection_add_target(owner, clip, Gdk.Atom.intern("text/uri-list", False), 1)
    owner.connect("selection-get", lambda w, d, i, t: d.set_uris([folder.as_uri()]))
    assert Gtk.selection_owner_set(owner, clip, Gdk.CURRENT_TIME)
    ev = Gdk.Event.new(Gdk.EventType.KEY_PRESS)
    ev.keyval = Gdk.KEY_v
    ev.state = Gdk.ModifierType.MOD1_MASK
    seen.clear()
    GLib.timeout_add(100, respond)
    assert app.key(app.window, ev), "Alt+V not handled"
    wait(lambda: len(seen) > 0 and not app.jobs, "clipboard group")
    assert len(seen) == 1 and (dest / "проект/.bytes").read_bytes() == data
    print("PASS explicit host:port, X11 URI clipboard Alt+V directory with hidden binary")
    owner.destroy()
    owner = Gtk.Invisible()
    owner.show()
    native = Gdk.Atom.intern("x-special/gnome-copied-files", False)
    Gtk.selection_add_target(owner, clip, native, 2)
    extra = src / "name with spaces"
    extra.write_bytes(data)
    owner.connect(
        "selection-get", lambda w, d, i, t: d.set(native, 8, ("copy\n" + extra.as_uri()).encode())
    )
    assert Gtk.selection_owner_set(owner, clip, Gdk.CURRENT_TIME)
    seen.clear()
    GLib.timeout_add(100, respond)
    assert app.key(app.window, ev)
    wait(lambda: len(seen) > 0 and not app.jobs, "GNOME clipboard")
    assert len(seen) == 1 and (dest / extra.name).read_bytes() == data
    owner.destroy()
    print("PASS GNOME clipboard, file with spaces")
    old = left.socket
    stale = src / "stale"
    stale.touch()
    aborted = []

    def disconnect():
        for dlg in Gtk.Window.list_toplevels():
            if isinstance(dlg, Gtk.MessageDialog) and dlg.get_visible():
                field = next(
                    v for v in dlg.get_message_area().get_children() if isinstance(v, Gtk.Entry)
                )
                field.set_text(str(dest))
                typed(left, "exit")

                def finish(dlg=dlg):
                    if Path(old).is_socket():
                        return True
                    dlg.response(Gtk.ResponseType.YES)
                    aborted.append(True)
                    return False

                GLib.timeout_add(70, finish)
                return False
        return True

    GLib.timeout_add(100, disconnect)
    send_paths(left, [str(stale)])
    wait(lambda: aborted and left.sync_files() and not left.remote, "exit during confirmation")
    assert not app.jobs and not (dest / "stale").exists() and not (home / "stale").exists()
    print("PASS exit during confirmation: no stale upload or fallback to local")
finally:
    app.shutdown()
