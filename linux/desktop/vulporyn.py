#!/usr/bin/env python3
"""Vulporyn Desktop for Linux. Local shell first; no connections at startup."""

import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from vp_core import (  # noqa: E402
    EDITOR_LAYOUTS,
    LOG_MODES,
    PROFILE_COLORS,
    VERSION,
    ReconnectPolicy,
    Shortcuts,
    SSHBook,
    Workspace,
    action,
    editor_layout,
    log_mode,
    set_log_mode,
    profile_file,
    set_editor_layout,
    ssh_details,
    ssh_interrupted,
)

if __name__ == "__main__":
    if sys.argv[1:] == ["--version"]:
        print("Vulporyn Desktop", VERSION)
        sys.exit(0)
    if sys.argv[1:] not in ([], ["--check"]):
        sys.exit("Usage: vulporyn [--version | --check]")
    sys.argv[0] = "vulporyn"

try:
    from vp_gtk import (
        ALT,
        CTRL,
        SHIFT,
        Gdk,
        GdkPixbuf,
        GLib,
        Gtk,
        Vte,
        alert,
        button,
        init_style,
        label,
        pack,
        shortcut_key,
        style,
        terminal,
    )
except (ImportError, ValueError) as err:
    if __name__ != "__main__":
        raise
    sys.exit(
        "Vulporyn: не загружены GTK 3 и VTE 2.91: "
        + str(err)
        + "\nВ Mint/Debian нужны python3-gi, gir1.2-gtk-3.0 и gir1.2-vte-2.91. Ничего не установлено."
    )
from vp_files import (  # noqa: E402
    CompactFiles,
    FilePanel,
    Transfers,
    attach_drop,
    attach_tab_hover,
    blocked,
    choose_upload,
    notice,
    paste_files,
    quick_files,
)


def shell():
    preferred = os.environ.get("SHELL", "")
    for path in (preferred, "/bin/bash", "/bin/sh"):
        if os.path.isabs(path) and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    raise RuntimeError("Не найдена локальная оболочка")


def menu_for(items, anchor=None, event=None):
    menu = Gtk.Menu()
    for name, run in items:
        if isinstance(name, Gtk.MenuItem):
            item = name
        elif not name:
            item = Gtk.SeparatorMenuItem()
        else:
            item = Gtk.MenuItem.new_with_label(name)
            item.connect("activate", lambda _, f=run: f())
        menu.append(item)
    menu.show_all()
    if anchor:
        menu.popup_at_widget(anchor, Gdk.Gravity.SOUTH_WEST, Gdk.Gravity.NORTH_WEST, event)
    else:
        menu.popup_at_pointer(event)
    return menu


from vp_manual import CommandEvents, ManualTarget, inspect_foreground, shell_args  # noqa: E402


class Pane:
    event_fd = event_watch = ssh_check = None
    suggest = None
    retry_card = retry_source = master_watch = None
    automatic = established = False
    retry_epoch = None
    loss_watch = None

    def __init__(self, app, endpoint=None, start=None, program=None):
        self.app, self.endpoint = app, endpoint
        self.program = program or shell()
        self.start = start or os.getcwd()
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.edge = pack(self.box, style(Gtk.Box(), "edge"))
        self.edge.set_no_show_all(True)
        from vp_logs import draw_logs

        self.term = terminal()
        if getattr(endpoint, "retry", None):
            self.retry_layer = pack(self.box, Gtk.Overlay(), True)
            self.retry_layer.add(self.term)
        else:
            pack(self.box, self.term, True)
        self.term.connect_after("draw", draw_logs, app)
        self.term.connect("selection-changed", lambda term: term.queue_draw())
        self.pid = None
        self.manual = None
        self.monitor = self.candidate = None
        self.lost_bar = self.lost_button = self.lost_label = self.lost_target = None
        self.guard = None
        self.control_dir = None
        self.live = True
        self.ended = False
        self.retry_bar = self.retry_button = None
        self.panel = self.socket = self.remote = None
        self.mux = self.join = None
        self.tmux = False
        self.pending_files = self.pending_pair = None
        self.title = (
            (getattr(endpoint, "name", "") or endpoint.label)
            if endpoint
            else Path(self.program).name
        )
        self.cancellable = None
        self.term.connect("child-exited", self.exited)
        self.term.connect("focus-in-event", self.focused)
        self.term.connect("key-press-event", self.terminal_key)
        self.term.connect("scroll-event", self.scroll)
        self.term.connect("button-press-event", self.clicked)
        self.term.connect("button-release-event", self.pointer_navigation)
        attach_drop(self.term, self)

    def spawn(self):
        if not self.live or self.ended:
            return False
        from vp_gtk import Gio

        if self.mux:
            from vp_sessions import channel, identity

            self.socket, expected = self.mux
            item, self.join = self.join, None
            try:
                if self.app.ws.focus is not self or identity(self.socket) != expected or (self.tmux and not item):
                    raise ValueError
                args = channel(self.socket, "attach" if item else "plain", item)
                self.remote = self.endpoint.commands(self.socket)[1]
            except (OSError, ValueError):
                alert(self.app.window, "Исходный SSH недоступен. Обновите список сессий.")
                return self.app.drop(self)
        elif self.endpoint:
            self.socket = os.path.join(self.app.runtime(), os.urandom(8).hex())
            if self.automatic:
                self.term.set_input_enabled(False)
                args, self.remote = self.endpoint.commands(self.socket, batch=True)
            else:
                args, self.remote = self.endpoint.commands(self.socket)
                if not self.tmux and getattr(self.endpoint, 'retry', None):
                    from vp_retry import LossWatch, allowed

                    if self.app.reconnect_policy.enabled() and allowed(self.endpoint, profile_file()):
                        try:
                            self.loss_watch = LossWatch(self.socket, self.term, GLib)
                            args[1:1] = self.loss_watch.options()
                        except (OSError, GLib.Error):
                            pass  # Keep manual SSH working without automatic retry.
        else:
            self.control_dir = Path(self.app.runtime()) / os.urandom(5).hex()
            self.control_dir.mkdir(mode=0o700)
            if Path(self.program).name == "bash":
                self.start_events()
                if self.event_fd is not None:
                    from vp_fix import prepare

                    from vp_suggest import Suggestions

                    prepare(self.term)
                    try:
                        self.suggest = Suggestions(self)
                    except OSError:
                        pass  # The independent Readline fix must remain available.
            args = shell_args(self.program, self.control_dir, events=self.event_fd is not None)
            if len(args) > 1:
                try:
                    folder = Gio.File.new_for_path(str(self.control_dir))
                    self.monitor = folder.monitor_directory(Gio.FileMonitorFlags.NONE, None)
                    self.monitor.connect("changed", self.master_event)
                except GLib.Error:
                    pass  # The local shell and normal SFTP must still work.
        self.cancellable = Gio.Cancellable()
        settings = [
            "TERM=xterm-256color",
            "COLORTERM=truecolor",
            "TERM_PROGRAM=Vulporyn",
            "TERM_PROGRAM_VERSION=" + VERSION,
            "PWD=" + self.start,
        ]
        if self.automatic:
            settings += ["SSH_ASKPASS_REQUIRE=never", "SSH_ASKPASS=", "SSH_AUTH_SOCK="]
        # The GI annotations for GSpawnChildSetupFunc differ between releases.
        prefix = (Vte.PtyFlags.DEFAULT, self.start, args, settings, GLib.SpawnFlags.DEFAULT, None)
        suffix = (-1, self.cancellable, self.started, None)
        try:
            try:
                self.term.spawn_async(*prefix, None, *suffix)
            except TypeError:
                self.term.spawn_async(*prefix, *suffix)
        except (GLib.Error, TypeError, OSError) as exc:
            self.started(self.term, -1, exc)
        return False

    def started(self, term, pid, error, *args):
        self.cancellable = None
        if not self.live or self.ended:
            return
        if error or pid <= 0:
            if self.automatic:
                self.exited(term, 255 << 8)
                return
            alert(self.app.window, "Не удалось открыть сеанс", str(error))
            self.app.drop(self)
            return
        self.pid = pid
        if not (self.mux or self.tmux) and getattr(self.endpoint, "retry", None):
            from vp_retry import allowed

            if self.automatic or allowed(self.endpoint, profile_file()):
                self.master_watch = GLib.timeout_add(125, self.observe_master)

    def observe_master(self):
        # A PID, PTY output and elapsed time are not proof of authentication.
        # Only OpenSSH creates this random private per-pane socket after login.
        if self.live and self.pid and not self.ended and not self.app.closed:
            if not self.ready():
                return True
            self.established = True
            page = self.app.ws.owner(self)
            if self.automatic and page and not page.locked:
                self.term.set_input_enabled(True)
        self.master_watch = None
        return False

    def start_events(self):
        path = self.control_dir / "events"
        try:
            os.mkfifo(path, 0o600)
            self.event_fd = os.open(path, os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW)
            self.events = CommandEvents()
            self.event_watch = GLib.io_add_watch(
                self.event_fd, GLib.PRIORITY_DEFAULT, GLib.IO_IN | GLib.IO_ERR | GLib.IO_HUP,
                self.read_events,
            )
        except (OSError, GLib.Error):
            self.stop_events()  # Optional: never prevent a normal shell from opening.

    def read_events(self, fd, condition):
        if not self.live or self.ended or self.app.closed or self.event_fd != fd:
            return False
        try:
            data = os.read(fd, 4096)
        except BlockingIOError:
            return True
        except OSError:
            data = b""
        if not data:
            self.event_watch = None
            self.stop_events()
            return False
        start = self.events.started
        now = GLib.get_monotonic_time()
        for finished, status in self.events.feed(data):
            # Bash supplies the exact threshold. Veto a clock jump, or a full
            # cycle queued while the UI could not observe foreground SSH.
            if start is not None and abs((finished - start) - (now - self.event_clock)) <= 250_000:
                self.app.command_done(self, finished, status)
            start = None
        if self.suggest:
            self.suggest.reset(bool(self.events.prompt))
        if self.events.started is not None and self.events.started != start:
            self.event_clock = now
        if self.events.started is None:
            if self.ssh_check:
                GLib.source_remove(self.ssh_check)
                self.ssh_check = None
        elif not self.ssh_check:
            self.ssh_check = GLib.timeout_add(500, self.exclude_ssh)
        return True

    def exclude_ssh(self):
        # Also exclude `command ssh` and absolute paths bypassing the wrapper.
        # Only a veto: never infer a command start or result from a PTY/process.
        try:
            pty = self.term.get_pty()
            fg = os.tcgetpgrp(pty.get_fd()) if pty else 0
            if fg == self.pid or (fg > 0 and Path(os.readlink(f"/proc/{fg}/exe")).name != "ssh"):
                return True
        except OSError:
            pass
        self.events.started = self.ssh_check = None
        return False

    def stop_events(self):
        if self.suggest:
            self.suggest.close()
            self.suggest = None
        for source in (self.event_watch, self.ssh_check):
            if source:
                GLib.source_remove(source)
        self.event_watch = self.ssh_check = None
        if self.event_fd is not None:
            os.close(self.event_fd)
            self.event_fd = None
            try:
                os.unlink(self.control_dir / "events")
            except OSError:
                pass

    def cwd(self):
        if self.pid and self.live and not self.endpoint:
            try:
                path = os.readlink(f"/proc/{self.pid}/cwd")
                if os.path.isabs(path) and os.path.isdir(path):
                    return path
            except OSError:
                pass
        return self.start

    def foreground(self):
        if not self.live or not self.pid:
            return False, None
        if self.endpoint:
            return self.socket, self.endpoint
        pty = self.term.get_pty()
        if not pty:
            return False, None
        return inspect_foreground(self.pid, pty.get_fd(), self.control_dir)

    def master_event(self, monitor, item, other, event):
        # Observe only the private per-pane socket directory. Never parse prompts,
        # commands, history or ~/.ssh/config to identify a reconnect destination.
        if not self.live or self.app.closed or not self.pid or self.ended:
            return
        name = item.get_basename()
        if name.startswith("lost-"):
            status = self.control_dir / name
            if not status.exists():
                return
            try:
                status.unlink()
            except OSError:
                return
            if self.candidate and self.candidate[0] == name[5:]:
                token, target = self.candidate
                self.candidate = None
                if self.app.reconnect_policy.enabled() and self.foreground()[0] is None:
                    self.sync_files()
                    self.offer_retry(target)
            return
        if len(name) != 24:
            return
        if not (self.control_dir / name).is_socket():
            if self.candidate and self.candidate[0] == name:
                GLib.timeout_add(1800, self.forget_master, name)
            return
        self.dismiss_retry()
        pty = self.term.get_pty()
        if not pty or not self.app.reconnect_policy.enabled():
            return
        key, target = inspect_foreground(self.pid, pty.get_fd(), self.control_dir, retry=True)
        if target and key == item.get_path():
            self.candidate = (name, target)

    def forget_master(self, name):
        if self.candidate and self.candidate[0] == name:
            self.candidate = None
        return False

    def dismiss_retry(self):
        self.lost_target = None
        if self.lost_bar:
            self.lost_bar.destroy()
            self.lost_bar = self.lost_label = self.lost_button = None

    def offer_retry(self, target):
        self.dismiss_retry()
        self.lost_target = target
        bar = self.lost_bar = pack(self.box, style(Gtk.Box(spacing=4), "files"))
        self.lost_label = pack(bar, label("SSH прерван · " + target.label), True)
        self.lost_label.set_tooltip_text(target.label)
        self.lost_button = pack(
            bar,
            style(
                button(
                    "Переподключить…", lambda: self.rejoin(target), "Новый вход в отдельной вкладке"
                ),
                "primary",
            ),
        )
        pack(bar, button("×", self.dismiss_retry, "Скрыть", 22))
        bar.show_all()

    def rejoin(self, target):
        epoch = self.app.ws.lock_epoch
        if blocked(self.app, self):
            return

        def permitted():
            return (
                self.live
                and self.pid
                and self.lost_target is target
                and not self.app.closed
                and not self.app.manager
                and not self.app.editor
                and self.app.ws.owner(self)
                and self.app.reconnect_policy.enabled()
                and self.foreground()[0] is None
            )

        if not permitted():
            self.dismiss_retry()
            return
        self.app.select(self)
        if not alert(
            self.app.window,
            "Подключиться в новой вкладке?",
            target.label + "\nOpenSSH · без повторения команд и передач.",
            True,
        ):
            return
        valid = permitted() and self.app.ws.focus is self and not blocked(self.app, self, epoch=epoch)
        self.dismiss_retry()
        if valid:
            self.app.new(target, self.cwd(), self.program)

    def sync_files(self):
        key, endpoint = self.foreground()
        if self.endpoint:
            return self.ready()
        if key != self.socket:
            if self.app.compact and self.app.compact.uses(self):
                self.app.compact.close()
            if self.app.quick and self.app.quick.pane is self:
                self.app.quick.close()
            if self.panel:
                self.panel.close()
            if self.app.clip and self.app.clip[0] is self:
                self.app.clip = None
            if getattr(self.app, "drag", None) and self.app.drag[0] is self:
                self.app.drag = None
            self.app.transfers.stop_for(self)
            self.socket = key
            self.manual = endpoint
            self.remote = endpoint.commands(key)[1] if endpoint else None
            self.app.restyle()
        if key is False:
            return False
        if not self.guard:
            self.guard = GLib.timeout_add(350, self.watch_files)
        return self.ready()

    def watch_files(self):
        if self.live and (
            self.panel
            or (self.app.quick and self.app.quick.pane is self)
            or self.manual
            or (self.app.clip and self.app.clip[0] is self)
            or any(self in (j.source, j.target) for j in self.app.jobs)
        ):
            self.sync_files()
            return True
        self.guard = None
        return False

    def ready(self):
        return (
            self.live
            and bool(self.pid)
            and self.socket is not False
            and self.foreground()[0] == self.socket
            and (not self.socket or Path(self.socket).is_socket())
        )

    def focused(self, *_):
        if self.app.quick and self.app.quick.tree is not None:
            self.app.quick.close(False)
        self.app.select(self)
        return False

    def terminal_key(self, term, event):
        # Window shortcuts (including selection copy and search) ran first.
        if self.ended:
            return False
        if not term.get_input_enabled():
            if not event.is_modifier:
                notice(self.app, "Только просмотр")
            return True
        if self.event_fd is not None and self.events.editing:
            # Revoke before VTE queues accept-line, not just at Bash's PS0.
            key = Gdk.keyval_name(event.keyval)
            if key in ("Return", "KP_Enter", "ISO_Enter") or (
                event.state & CTRL and key in ("j", "m", "J", "M", "Cyrillic_o", "Cyrillic_softsign")
            ):
                self.events.editing = False
        if self.suggest:
            return self.suggest.key(event)
        return False

    def scroll(self, term, event):
        delta = event.delta_y if event.direction == Gdk.ScrollDirection.SMOOTH else (
            -1 if event.direction == Gdk.ScrollDirection.UP else 1
        )
        if term.get_input_enabled():
            if self.suggest:
                if self.suggest.hit(event) is not None:
                    if delta:
                        self.suggest.move(-1 if delta < 0 else 1)
                    return True
                self.suggest.dismiss()
            return False
        # Scroll locally even when the foreground program requests mouse reports.
        adj = term.get_vadjustment()
        adj.set_value(adj.get_value() + delta * 3)
        return True

    def pointer_navigation(self, term, event):
        if self.panel and event.button == 1 and not term.get_has_selection():
            self.panel.navigation()
        return False

    def clicked(self, term, event):
        if self.suggest:
            index = self.suggest.hit(event)
            if (index is not None and event.button == 1 and event.type == Gdk.EventType.BUTTON_PRESS
                    and not event.state & (CTRL | ALT | SHIFT)):
                self.suggest.index = index
                self.suggest.accept()
                return True
            if event.button == 2:
                self.suggest.reset()
            else:
                self.suggest.dismiss()
        self.app.select(self)
        if event.button == 1 and not term.get_input_enabled():
            # VTE otherwise suppresses local selection in mouse-tracking mode.
            event.state |= SHIFT
        if event.button == 2 and not term.get_input_enabled():
            notice(self.app, "Только просмотр")
            return True
        if event.button != 3 or event.state & (CTRL | ALT):
            return False
        if event.type != Gdk.EventType.BUTTON_PRESS or self.app.ws.focus is not self:
            return True
        term.grab_focus()
        if term.get_has_selection() and not event.state & SHIFT:
            self.copy()
            term.unselect_all()
            return True
        # Never paste on a bare mouse event. Bind actions to this exact session.
        target = self.socket
        recipient = self.paste_target()

        def invoke(callback):
            if self.live and self.app.ws.focus is self and self.socket == target:
                callback()

        self.app.popup = menu_for(
            [
                ("Копировать", lambda: invoke(self.copy)),
                ("Вставить", lambda: recipient and self.paste(recipient)),
                ("Файлы…", lambda: invoke(self.files)),
            ],
            event=event,
        )
        copy, paste, files = self.app.popup.get_children()
        copy.set_sensitive(term.get_has_selection())
        paste.set_sensitive(recipient is not None)
        files.set_sensitive(not self.ended)
        return True

    def copy(self):
        if self.live and self.term.get_has_selection():
            self.term.copy_clipboard_format(Vte.Format.TEXT)

    def paste_target(self):
        if not self.live or self.ended or not self.pid or self.app.closed:
            return None
        if self.app.ws.focus is not self:
            return None
        if not self.term.get_input_enabled():
            return None
        get_group = getattr(os, "tcgetpgrp", None)
        pty = self.term.get_pty()
        if not pty or not get_group:
            return None
        # The SFTP cache can stay empty across an entire manual SSH session.
        # A local editor (or ssh before login) also has no file identity, but
        # its foreground process group still identifies the receiving job.
        try:
            fd = pty.get_fd()
            group = get_group(fd)
            key, endpoint = self.foreground()
            if group > 0 and get_group(fd) == group:
                return (self.pid, fd, group, key, self.app.ws.lock_epoch), endpoint
        except (OSError, ValueError):
            pass
        return None

    def command_target(self):
        """Pin a known local shell or SSH master, not merely a tab or hostname."""
        from vp_sessions import identity

        page = self.app.ws.page
        if not page or page.locked or self not in page.panes or not self.term.get_mapped():
            return None
        target = self.paste_target()
        if target is None:
            return None
        (_, _, group, key, _), _ = target
        if key is None and not self.endpoint and group == self.pid:
            return page, self.term, target, None
        if key:
            # A locked tab can own this master even before SFTP has been opened.
            if any(p.foreground()[0] == key for other in self.app.ws.pages if other.locked
                   for p in other.panes):
                return None
            try:
                master = key, identity(key)
            except (OSError, ValueError):
                return None
            if not self.mux or master == self.mux:
                return page, self.term, target, master
        return None

    def paste(self, expected=None):
        if self.suggest:
            self.suggest.reset()
        if not self.term.get_input_enabled():
            notice(self.app, "Только просмотр")
            return
        target = self.paste_target()
        if target is None or (expected is not None and target != expected):
            return
        data = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).wait_for_text()
        if not data or self.paste_target() != target:
            return
        _, endpoint = target
        needs_confirmation = any(
            ord(c) < 32 or 127 <= ord(c) <= 159 or c in "\u2028\u2029" for c in data
        )
        if needs_confirmation and not alert(
            self.app.window,
            "Вставить текст с переносами или управляющими символами?",
            "Вставка может запустить команды. Получатель: "
            + (endpoint.label if endpoint else self.title),
            True,
        ):
            return
        send = getattr(self.term, "paste_text", None)
        if send is None and needs_confirmation:
            if self.paste_target() == target:
                alert(
                    self.app.window,
                    "Вставьте по одной строке",
                    "В этой версии VTE отключена вставка управляющих символов.",
                )
            return
        if send is None:
            send, data = self.term.feed_child, data.encode("utf-8")
        if self.paste_target() == target:
            send(data)

    def terminal_directory(self):
        if not self.remote:
            return self.cwd()
        from vp_paths import visible_hint

        return visible_hint(self.term)

    def files(self):
        if self.app.compact:
            self.app.compact.close()
            return
        if not self.sync_files():
            alert(
                self.app.window,
                "Нет доступного сеанса файлов",
                "Дождитесь входа по SSH или откройте сервер через меню SSH.",
            )
            return
        if self.panel:
            self.panel.close()
            return
        if not self.ready():
            alert(
                self.app.window,
                "Дождитесь открытия сеанса",
                "Для SFTP сначала войдите по SSH через меню SSH.",
            )
            return
        # A manual SSH started later must never receive a saved local path.
        saved = self.pending_files if not self.manual else None
        if saved:
            self.pending_files = None
        hint = saved or self.terminal_directory()
        self.panel = FilePanel(self)
        self.box.pack_start(self.panel.box, False, True, 0)
        self.box.reorder_child(self.panel.box, 0)
        self.panel.box.show_all()
        self.panel.open(hint or ".", hint=hint)

    def exited(self, term, status):
        if self.live and not self.ended:
            self.ended = True
            watch, self.loss_watch = self.loss_watch, None
            lost = watch is not None and watch.finish(self.pid)
            self.pid = None
            self.stop_master_watch()
            self.retry_epoch = None
            if lost and status == (255 << 8) and self.retry_safe():
                self.retry_epoch = self.app.ws.lock_epoch
            self.stop_events()
            GLib.idle_add(self.finish_exit, status)

    def stop_master_watch(self):
        if self.master_watch:
            GLib.source_remove(self.master_watch)
            self.master_watch = None

    def retry_safe(self):
        if not self.established or self.automatic or not self.live or not self.ended:
            return False
        app = self.app
        page = app.ws.owner(self)
        return (not (self.pid or self.cancellable or self.mux or self.tmux or self.manual)
                and not app.closed and page and page is app.ws.page and not page.locked
                and self.term.get_mapped() and app.window.is_active()
                and not (app.jobs or app.transfers.paused or app.file_editor or app.editor
                         or app.manager or app.sessions or app.session_workers or app.search
                         or app.commands or app.spaces or app.compact or app.quick or app.drag)
                and not Gtk.grab_get_current() and app.reconnect_policy.enabled())

    def retry_valid(self):
        from vp_retry import allowed

        return (self.retry_epoch == self.app.ws.lock_epoch and self.retry_safe()
                and allowed(self.endpoint, profile_file()) and os.access("/usr/bin/ssh", os.X_OK)
                and os.path.isdir(self.start) and os.access(self.start, os.X_OK))

    def countdown(self):
        width = min(283, self.term.get_allocated_width() - 20)
        if not self.endpoint or not self.retry_bar or width < 222 or self.term.get_allocated_height() < 110:
            return
        card = self.retry_card = style(style(Gtk.EventBox(), "conflict"), "retry-card")
        card.set_halign(Gtk.Align.END)
        card.set_valign(Gtk.Align.END)
        card.set_margin_bottom(10)
        card.set_margin_end(10)
        card.set_size_request(width, -1)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add(body)
        heading = pack(body, Gtk.Box(spacing=4, margin_top=10, margin_start=10, margin_end=10))
        pack(heading, style(Gtk.Label(label="Связь потеряна"), "heading"))
        pack(heading, style(label("· " + self.endpoint.label), "muted"), True).set_tooltip_text(self.endpoint.label)
        row = pack(body, Gtk.Box(spacing=6, margin_start=10, margin_end=10))
        self.retry_tick = pack(row, label("Вход через 10 с"), True)
        self.retry_cancel = pack(row, button("Отменить", self.cancel_countdown))
        self.retry_progress = pack(body, Gtk.ProgressBar(fraction=1))
        self.retry_layer.add_overlay(card)
        self.retry_bar.hide()
        self.retry_bar.set_no_show_all(True)
        card.show_all()
        self.retry_until = GLib.get_monotonic_time() + 10_000_000
        self.retry_source = GLib.timeout_add(150, self.tick_retry)

    def tick_retry(self):
        left = self.retry_until - GLib.get_monotonic_time()
        if (self.retry_bar and self.retry_card and self.retry_card.get_mapped() and self.retry_safe()
                and self.retry_epoch == self.app.ws.lock_epoch):
            if left > 0 and self.retry_tick and self.retry_progress:
                self.retry_tick.set_text(f"Вход через {(left + 999_999) // 1_000_000} с")
                self.retry_progress.set_fraction(left / 10_000_000)
                return True
            if -1_000_000 <= left <= 0 and self.retry_valid():
                self.retry_source = None
                self.cancel_countdown()
                self.app.replace_ssh(self, automatic=True)
                return False
        self.retry_source = None
        self.cancel_countdown()
        return False

    def cancel_countdown(self):
        self.retry_epoch = None
        if self.retry_source:
            GLib.source_remove(self.retry_source)
            self.retry_source = None
        if self.retry_card:
            self.retry_card.destroy()
            self.retry_card = self.retry_cancel = self.retry_tick = self.retry_progress = None
            if self.live and self.retry_bar:
                self.retry_bar.set_no_show_all(False)
                self.retry_bar.show_all()

    def finish_exit(self, status):
        if not self.live or self.app.closed or not self.app.ws.owner(self):
            return False
        if self.mux and status and not ssh_interrupted(status):
            alert(self.app.window, "Канал SSH закрыт. Проверьте сессию в списке.")
        if not (self.endpoint and (ssh_interrupted(status) or (self.automatic and not self.established))):
            return self.app.drop(self)
        retry = self.app.reconnect_policy.enabled()
        if not retry and not self.app.ws.owner(self).locked:
            return self.app.drop(self)
        self.app.detach_files(self)
        self.release_transport()
        self.term.set_input_enabled(False)
        if not retry:
            return False
        bar = self.retry_bar = pack(self.box, style(Gtk.Box(spacing=4), "files"))
        message = pack(bar, label("SSH завершён · " + self.endpoint.label), True)
        message.set_tooltip_text(self.endpoint.label)
        self.retry_button = pack(
            bar,
            style(
                button(
                    "Переподключить…", lambda: self.app.retry_ssh(self), "Открыть новый SSH-сеанс"
                ),
                "primary",
            ),
        )
        pack(bar, button("×", lambda: self.app.close_panes([self]), "Закрыть завершённый сеанс", 22))
        bar.show_all()
        if self.retry_epoch is not None and self.retry_valid():
            self.countdown()
        self.app.restyle()
        return False

    def release_transport(self):
        if self.panel:
            self.panel.close()
        if self.socket and not self.mux:
            try:
                os.unlink(self.socket)
            except OSError:
                pass
        self.socket = self.remote = None

    def dispose(self):
        self.live = False
        if self.loss_watch is not None:
            self.loss_watch.close()
            self.loss_watch = None
        self.stop_master_watch()
        self.cancel_countdown()
        self.stop_events()
        self.candidate = None
        self.dismiss_retry()
        if self.monitor:
            self.monitor.cancel()
            self.monitor = None
        if self.guard:
            GLib.source_remove(self.guard)
            self.guard = None
        if self.cancellable:
            self.cancellable.cancel()
        self.release_transport()
        # Destroying this VTE closes its own PTY, never signal an unrelated PID.
        self.box.destroy()


def load_icon():
    # Explicit format also works in a minimal session without the shared MIME database.
    data = (HERE / "jade.png").read_bytes()
    loader = GdkPixbuf.PixbufLoader.new_with_type("png")
    loader.write(data)
    loader.close()
    icon = loader.get_pixbuf()
    if icon is None:
        raise ValueError("Не удалось декодировать jade.png")
    return icon


class Desktop:
    suggestions = False
    session_workers = 0
    commands = None
    toast = visible_page = None

    def __init__(self):
        init_style()
        from vp_suggest import enabled

        self.suggest_path = profile_file().with_name("suggestions")
        self.suggestions = enabled(self.suggest_path)
        self.log_mode = log_mode(profile_file())
        self.ws = Workspace()
        self.spaces = self.sessions = self.search = None
        self.file_editor = None
        self.editor = None
        self.key_path = profile_file().with_name("shortcuts.v1")
        try:
            self.keys = Shortcuts(self.key_path)
        except (ValueError, OSError):
            self.keys = Shortcuts(None)
        self.reconnect_policy = ReconnectPolicy(profile_file())
        self.window = style(Gtk.Window(title="Vulporyn"), "vulp")
        self.window.set_default_size(1024, 620)
        self.window.set_size_request(480, 300)
        icon = load_icon()
        self.window.set_icon(icon)
        self.logo = icon.scale_simple(26, 26, GdkPixbuf.InterpType.HYPER)
        self.quick = self.note = None
        self.tmp = self.popup = self.clip = self.manager = None
        self.drag = None
        self.closed = False
        self.capacity = 5
        self.first_tab = 0
        self.tab_gesture = None
        self.boxes, self.buttons = {}, {}
        self.bar = Gtk.Box(spacing=0)
        self.bar.set_name("tabbar")
        self.bar.set_size_request(-1, 30)
        self.window.set_titlebar(self.bar)
        icon = Gtk.Image.new_from_pixbuf(self.logo)
        icon.set_size_request(54, 30)
        pack(self.bar, icon)
        self.tabs = pack(self.bar, Gtk.Box(spacing=4))
        self.plus = pack(self.bar, button("+", lambda: self.new(), width=30))
        self.update_hints()
        self.chevron = pack(self.bar, button("⌄", self.menu, "Сеансы и файлы", 26))
        grip = pack(self.bar, Gtk.EventBox(), True)
        grip.set_visible_window(False)
        grip.connect("button-press-event", self.drag_window)
        pack(self.bar, button("−", self.window.iconify, "Свернуть", 44))
        pack(self.bar, button("□", self.zoom, "Развернуть или восстановить", 44))
        pack(self.bar, style(button("×", self.window.close, "Закрыть", 44), "close"))
        self.bar.connect("size-allocate", self.resized)
        self.overlay = Gtk.Overlay()
        self.window.add(self.overlay)
        self.stack = Gtk.Stack()
        self.stack.set_homogeneous(False)
        self.compact = None
        self.workspace = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL)
        self.workspace.pack2(self.stack, True, True)
        self.overlay.add(self.workspace)
        self.transfers = Transfers(self)
        self.window.connect("key-press-event", self.key)
        self.window.connect("delete-event", self.close_window)
        self.window.connect("destroy", self.destroyed)
        self.new()
        self.window.show_all()
        self.activate()

    @property
    def jobs(self):
        return self.transfers.pending

    def runtime(self):
        if self.tmp is None:
            # A private, short, literal pathname: ssh expands % sequences in ControlPath.
            self.tmp = tempfile.TemporaryDirectory(prefix="vulp-", dir="/tmp")
        return self.tmp.name

    def drag_window(self, widget, event):
        if event.button != 1:
            return False
        if event.type == Gdk.EventType.DOUBLE_BUTTON_PRESS:
            self.zoom()
        else:
            self.window.begin_move_drag(1, int(event.x_root), int(event.y_root), event.time)
        return True

    def zoom(self):
        if self.window.is_maximized():
            self.window.unmaximize()
        else:
            self.window.maximize()

    def command_done(self, pane, finished, status):
        page = self.ws.owner(pane)
        if (self.closed or not page or page is self.ws.page or finished < page.inactive_since
                or not pane.live or pane.ended or not pane.pid or pane.endpoint or pane.manual
                or not 0 <= status < 255):
            return
        page.result = (pane, status)
        self.restyle()
        self.hide_command(self.toast)
        toast = self.toast = Gtk.Box(spacing=4)
        toast.pane = pane
        style(toast, "command-toast")
        style(toast, "failed", bool(status))
        toast.set_halign(Gtk.Align.END)
        toast.set_valign(Gtk.Align.START)
        toast.set_margin_top(10)
        toast.set_margin_end(10)
        toast.set_size_request(255, 38)
        go = pack(toast, Gtk.Button(), True)
        go.set_can_focus(False)
        go.connect("clicked", lambda _: self.visit_command(toast))
        row = Gtk.Box(spacing=6)
        go.add(row)
        pack(row, style(Gtk.Label(label="!" if status else "✓"), "signal"))
        pack(row, Gtk.Label(label="Ошибка команды" if status else "Команда завершена"), True)
        pack(row, style(Gtk.Label(label="Перейти"), "signal"))
        pack(toast, button("×", lambda: self.hide_command(toast), "Скрыть подсказку", 24))
        self.overlay.add_overlay(toast)
        toast.show_all()
        toast.timer = GLib.timeout_add(5000, self.hide_command, toast, True)

    def hide_command(self, toast, expired=False):
        if toast and toast is self.toast:
            self.toast = None
            if not expired:
                GLib.source_remove(toast.timer)
            toast.destroy()
        return False

    def visit_command(self, toast):
        if self.closed or toast is not self.toast:
            return
        pane = toast.pane
        self.hide_command(toast)
        page = self.ws.owner(pane)
        if page and pane.live and not pane.ended and page.result and page.result[0] is pane:
            page.current = pane
            self.pick_tab(page)

    def resized(self, bar, allocation):
        capacity = max(1, (allocation.width - 256) // 153)
        if self.capacity != capacity and not self.closed:
            self.capacity = capacity
            GLib.idle_add(self.draw_tabs)

    def set_locked(self, page, locked):
        if self.closed or page not in self.ws.pages or page.locked == locked:
            return
        # A local job may have no pane; never arm the lock while a worker
        # can still write. Pending includes queued and cancelling transfers.
        if locked and (self.jobs or self.file_editor):
            notice(self, "Дождитесь передач и закройте редактор SFTP")
            return
        if locked and (self.sessions or self.session_workers):
            notice(self, "Дождитесь ответа и закройте список сессий")
            return
        if locked and any(not p.pid and not p.ended for p in page.panes):
            notice(self, "Дождитесь открытия сеанса")
            return
        page.locked = locked
        self.ws.lock_epoch += 1
        for pane in page.panes:
            pane.cancel_countdown()
            pane.term.set_input_enabled(not locked and not pane.ended
                                        and (not pane.automatic or pane.established))
        if self.note:
            self.note.destroy()
            self.note = None
        self.restyle()

    @staticmethod
    def draw_lock(symbol, cr, page):
        if not page.locked:
            return False
        cr.translate((symbol.get_allocated_width() - 18) / 2,
                     (symbol.get_allocated_height() - 18) / 2)
        cr.set_source_rgb(245 / 255, 199 / 255, 126 / 255)
        cr.set_line_width(1.6)
        cr.move_to(5.5, 7.5)
        cr.line_to(5.5, 5)
        cr.curve_to(5.5, .4, 12.5, .4, 12.5, 5)
        cr.line_to(12.5, 7.5)
        cr.rectangle(3.5, 7.5, 11, 8)
        cr.move_to(9, 10.5)
        cr.line_to(9, 12.5)
        cr.stroke()
        return True

    def draw_tabs(self):
        if self.closed or not self.ws.pages:
            return False
        self.tab_gesture = None
        for w in self.tabs.get_children():
            w.destroy()
        self.buttons.clear()
        pages = self.ws.pages
        active = pages.index(self.ws.page)
        first = max(0, min(self.first_tab, active, len(pages) - self.capacity))
        first = self.first_tab = max(first, active - self.capacity + 1)
        for page in pages[first : first + self.capacity]:
            tab = pack(self.tabs, style(Gtk.EventBox(), "tab"))
            tab.set_size_request(149, 30)
            # A GtkWindow otherwise claims titlebar motion as a window drag.
            tab.drag_claim = Gtk.GestureDrag.new(tab)
            tab.drag_claim.set_button(1)
            tab.drag_claim.set_propagation_phase(Gtk.PropagationPhase.TARGET)
            tab.add_events(Gdk.EventMask.BUTTON1_MOTION_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK)
            tab.connect("button-press-event", self.tab_press, page)
            tab.connect("motion-notify-event", self.tab_motion, page)
            tab.connect("button-release-event", self.tab_release, page)
            tab.connect("grab-broken-event", self.cancel_tab_drag)
            attach_tab_hover(tab, self, page)
            line = Gtk.Box()
            tab.add(line)
            symbol = pack(line, style(label(""), "symbol"), False, 6)
            symbol.set_size_request(19, -1)
            symbol.connect("draw", self.draw_lock, page)
            title = pack(line, label(""), True)
            tab.mark = pack(line, style(Gtk.Label(), "command-mark"))
            tab.mark.set_valign(Gtk.Align.CENTER)
            tab.mark.set_no_show_all(True)
            pack(line, button("×", lambda p=page: self.close_page(p), "Закрыть вкладку", 24))
            self.buttons[page] = (tab, symbol, title)
        self.tabs.show_all()
        self.restyle()
        return False

    def restyle(self):
        if self.quick and self.quick.pane is not self.ws.focus:
            self.quick.close(False)
        for page, (tab, symbol, title) in self.buttons.items():
            p = page.current
            style(tab, "current", self.ws.page is page)
            style(tab, "remote", bool(p.endpoint or p.manual))
            color = getattr(p.endpoint, "color", "")
            for token in PROFILE_COLORS:
                style(tab, "profile-" + token, token == color)
            symbol.set_text("×" if p.retry_bar else "▣" if p.endpoint or p.manual else ">_")
            display = p.manual.label if p.manual else p.title
            title.set_text(self.tab_title(page))
            symbol.queue_draw()
            tip = p.endpoint.label if p.endpoint else display
            tip += " · Только просмотр" if page.locked else ""
            tab.mark.set_visible(bool(page.result))
            if page.result:
                failed = bool(page.result[1])
                style(tab.mark, "failed", failed)
                tab.mark.set_text("!" if failed else "✓")
                tip += " · Ошибка команды" if failed else " · Команда завершена"
            tab.set_tooltip_text(tip)
        if self.ws.page:
            page = self.ws.page
            for pane in page.panes:
                style(pane.edge, "on", pane is page.current)
                pane.edge.set_visible(len(page.panes) > 1)

    @staticmethod
    def tab_title(page):
        p = page.current
        return page.title or (p.manual.label if p.manual else p.title)

    def tab_menu(self):
        root = Gtk.MenuItem.new_with_label("Все вкладки")
        listing = Gtk.Menu()
        for i, page in enumerate(self.ws.pages, 1):
            name = self.tab_title(page)
            caption = f"{i}   {name if len(name) <= 42 else name[:39] + '…'}"
            if i <= 9:
                caption = self.keys.hint(caption, f"tab{i}")
            item = Gtk.CheckMenuItem.new_with_label(caption)
            item.set_active(page is self.ws.page)
            node = page.current.endpoint or page.current.manual
            item.set_tooltip_text(name + (" · " + node.label if node else ""))
            item.connect("activate", lambda _, target=page: self.pick_tab(target))
            listing.append(item)
        listing.show_all()
        root.set_submenu(listing)
        return root

    def pick_tab(self, page):
        if not self.closed and page in self.ws.pages:
            self.ws.page = page
            self.activate()

    def cancel_tab_drag(self, *_):
        if self.tab_gesture:
            self.tab_gesture = None
            for widget, _, _ in self.buttons.values():
                style(widget, "tabtarget", False)
        return False

    def tab_destination(self, tab, event, page):
        if not self.tab_gesture or self.ws.page is not page or self.drag:
            return None
        source, x, y = self.tab_gesture
        if source is not tab or not tab.drag_check_threshold(x, y, int(event.x), int(event.y)):
            return None
        for other, (widget, _, _) in self.buttons.items():
            if other is page or not widget.get_mapped():
                continue
            point = tab.translate_coordinates(widget, int(event.x), int(event.y))
            if (
                point
                and 0 <= point[0] < widget.get_allocated_width()
                and 0 <= point[1] < widget.get_allocated_height()
            ):
                return other
        return None

    def tab_motion(self, tab, event, page):
        if not self.tab_gesture or not event.state & Gdk.ModifierType.BUTTON1_MASK:
            return False
        target = self.tab_destination(tab, event, page)
        for other, (widget, _, _) in self.buttons.items():
            style(widget, "tabtarget", other is target)
        return True

    def tab_release(self, tab, event, page):
        if event.button != 1 or not self.tab_gesture:
            return False
        target = self.tab_destination(tab, event, page)
        self.cancel_tab_drag()
        if target and self.ws.reorder(page, target):
            self.draw_tabs()
        return True

    def tab_press(self, tab, event, page):
        self.cancel_tab_drag()
        if event.button == 2:
            self.close_page(page)
        else:
            self.ws.page = page
            self.activate()
            if event.button == 3:
                self.menu(event)
            elif event.type == Gdk.EventType.DOUBLE_BUTTON_PRESS:
                self.rename()
            elif event.button == 1 and event.type == Gdk.EventType.BUTTON_PRESS:
                self.tab_gesture = (tab, int(event.x), int(event.y))
        return True

    def select(self, pane):
        if not self.closed and self.ws.page and pane in self.ws.page.panes:
            self.ws.page.current = pane
            self.restyle()

    def activate(self):
        page = self.ws.page
        if page is None or self.closed:
            return
        if self.visible_page is not page:
            # A queued completion that predates leaving the tab was already seen.
            if self.visible_page:
                self.visible_page.inactive_since = GLib.get_real_time()
            self.visible_page = page
        page.result = None
        if self.toast and self.toast.pane in page.panes:
            self.hide_command(self.toast)
        # GtkStack focuses the first child synchronously when showing a new
        # split, before we get to grab the pane selected by the workspace.
        pane = page.current
        self.stack.set_visible_child(self.boxes[page])
        page.current = pane
        if page not in self.buttons:
            self.draw_tabs()
        self.restyle()
        target = pane.panel.tree if pane.panel else pane.term
        if self.commands and self.commands.origin is not pane:
            self.commands.close()
        if not (self.manager or self.editor or self.spaces or self.sessions or self.search or self.commands):
            target.grab_focus()

    def new(self, endpoint=None, start=None, program=None, *, adjacent=False, mux=None, join=None):
        if (mux and not endpoint) or (join and not mux):
            raise ValueError("Нужен открытый SSH-сеанс.")
        pane = Pane(self, endpoint, start, program)
        pane.mux, pane.join = mux, join
        if join and endpoint:
            pane.tmux = True
            pane.title = join.name + " · " + endpoint.label
        self.attach_page(pane, adjacent)
        self.draw_tabs()
        self.activate()

    def attach_page(self, pane, adjacent=False):
        page = self.ws.add(pane, adjacent=adjacent)
        pair = Gtk.Paned.new(Gtk.Orientation.HORIZONTAL)
        pair.pack1(pane.box, True, True)
        self.boxes[page] = pair
        self.stack.add_named(pair, os.urandom(8).hex())
        pair.show_all()
        GLib.idle_add(pane.spawn)
        return page

    def append_layout(self, plan):
        """Called only after validating the plan and confirming its exact SSH targets."""
        import weakref

        added, sessions = [], {}
        for tab in plan.tabs:
            panes = []
            for spec in tab.panes:
                pane = Pane(self, spec.endpoint, spec.start, spec.program)
                pane.pending_files = spec.files
                sessions[spec.index] = pane
                panes.append(pane)
            page = self.attach_page(panes[0])
            added.append(page)
            page.title = tab.title
            if len(panes) == 2:
                pair = self.boxes[page]
                pair.pack2(panes[1].box, True, True)
                panes[1].box.show_all()
                GLib.idle_add(panes[1].spawn)
                self.ws.split(tab.axis, lambda: panes[1])
                page.current = panes[tab.focus]
                self.layout_split(page, tab.ratio)
        self.ws.page = added[plan.active]
        if plan.compact:
            self.ws.focus.pending_pair = [
                (weakref.ref(sessions[idx]) if idx is not None else None, path)
                for idx, path in plan.compact
            ]
        self.draw_tabs()
        self.activate()

    def split(self, axis, other=None):
        p = self.ws.focus
        if not p or not self.ws.page or blocked(self, p):
            return
        page = self.ws.page
        if p.ended and not other and len(page.panes) == 1:
            return
        pair = self.boxes[page]
        if other and len(page.panes) > 1:
            alert(
                self.window,
                "Уже открыты две области",
                "Сначала закройте одну из них через меню вкладки.",
            )
            return

        def create():
            pane = Pane(self, other or p.endpoint, p.cwd(), p.program)
            pair.pack2(pane.box, True, True)
            pane.box.show_all()
            GLib.idle_add(pane.spawn)
            return pane

        self.ws.split(axis, create)
        self.layout_split(page, 500)
        self.activate()

    def layout_split(self, page, ratio):
        pair = self.boxes[page]
        p = page.panes[0]
        pair.pending_ratio = ratio
        style(pair, "split")
        across = page.axis == "horizontal"
        pair.set_orientation(Gtk.Orientation.HORIZONTAL if across else Gtk.Orientation.VERTICAL)
        for pane in page.panes:
            if pane.panel:
                pane.panel.resize()

        # GtkPaned rescales the position from the previous axis during allocation.
        # Set the fraction once (possibly much later for hidden tabs).
        def place(widget, allocation):
            widget.disconnect(handler)
            widget.pending_ratio = None
            if self.ws.owner(p) is page and len(page.panes) == 2:
                span = allocation.width if across else allocation.height
                widget.set_position(span * ratio // 1000)

        handler = pair.connect_after("size-allocate", place)
        pair.queue_resize()

    def close_page(self, page):
        if page in self.ws.pages:
            self.close_panes(list(page.panes))

    def close_one(self, pane):
        page = self.ws.owner(pane)
        if page and len(page.panes) > 1 and self.ws.focus is pane:
            self.close_panes([pane])

    def close_blocked(self, panes):
        if self.file_editor and self.file_editor.pane in panes:
            self.file_editor.window.present()
            return True
        # A local-only job may have neither endpoint attached to a pane.
        if self.jobs and (
            any(self.transferring(p) for p in panes)
            or all(p in panes for page in self.ws.pages for p in page.panes)
        ):
            self.transfers.show()
            return True
        return False

    def close_panes(self, panes):
        if self.closed or not panes or self.close_blocked(panes):
            return
        if blocked(self, *panes, active=False):
            return
        epoch = self.ws.lock_epoch
        page = self.ws.owner(panes[0])
        if not page:
            return
        original = tuple(page.panes)
        detach = all(getattr(p, "tmux", False) for p in panes)
        if any(p.pid for p in panes) and not alert(
            self.window,
            "Отсоединиться?" if detach else "Закрыть сеанс?",
            ("Закроется только клиент tmux.\n" if detach else "Запущенные процессы могут завершиться.\n")
            + ", ".join(p.title for p in panes),
            True,
        ):
            return
        # A confirmation runs a nested main loop: the split or queue may have changed.
        if (self.closed or tuple(page.panes) != original or self.close_blocked(panes)
                or blocked(self, *panes, epoch=epoch, active=False)):
            return
        for p in panes:
            self.drop(p)

    def toggle_compact(self):
        if self.compact:
            self.compact.close()
            return
        p = self.ws.focus
        if not p or not p.sync_files():
            alert(self.window, "Дождитесь открытия сеанса")
            return
        folder = p.panel.path if p.panel and not p.panel.loading else None
        restored = []
        if p.pending_pair and not p.manual:
            for ref, path in p.pending_pair:
                node = ref() if ref else None
                if ref and not (node and self.ws.owner(node) and node.endpoint and node.ready()):
                    if not node or node.ended or not self.ws.owner(node):
                        p.pending_pair = None
                    alert(self.window, "Сеанс сохранённой панели недоступен. Проверьте вход по SSH.")
                    return
                restored.append((node, path))
            p.pending_pair = None
        for page in self.ws.pages:
            for other in page.panes:
                if other.panel:
                    other.panel.close()
        CompactFiles(self, p, folder, restored)

    def detach_files(self, pane):
        if self.compact and self.compact.uses(pane):
            self.compact.close()
        if self.quick and self.quick.pane is pane:
            self.quick.close(False)
        if self.clip and self.clip[0] is pane:
            self.clip = None
        if self.drag and self.drag[0] is pane:
            self.drag = None
        self.transfers.stop_for(pane)

    def drop(self, pane):
        page = self.ws.owner(pane)
        if self.closed or not page:
            return False
        if self.commands and self.commands.origin is pane:
            self.commands.close()
        if self.editor and self.editor.origin is pane:
            self.editor.close()
        if self.manager and self.manager.origin is pane:
            self.manager.close()
        if self.spaces and self.spaces.origin is pane:
            self.spaces.close()
        if self.sessions and self.sessions.origin is pane:
            self.sessions.close()
        self.detach_files(pane)
        pair = self.boxes[page]
        if self.toast and self.toast.pane is pane:
            self.hide_command(self.toast)
        if page.result and page.result[0] is pane:
            page.result = None
        self.ws.remove(pane)
        if self.search:
            self.search.forget(pane)
        pane.dispose()
        if not page.panes:
            self.boxes.pop(page).destroy()
        else:
            style(pair, "split", False)
            if not pair.get_child1():
                survivor = page.current.box
                pair.remove(survivor)
                pair.pack1(survivor, True, True)
                survivor.show_all()
            pair.set_position(-1)
            if page.current.panel:
                page.current.panel.resize()
        if not self.ws.pages:
            self.shutdown()
        else:
            self.draw_tabs()
            self.activate()
        return False

    def close_window(self, *args):
        if self.file_editor:
            self.file_editor.window.close()
        elif self.jobs:
            self.transfers.show()
        elif alert(self.window, "Закрыть Vulporyn?", "Открытые сеансы будут завершены.", True):
            if self.jobs:
                self.transfers.show()
            else:
                self.shutdown()
        return True

    def shutdown(self):
        if self.file_editor:
            # Last PTY exited. Keep the draft and its close guard alive.
            self.file_editor.window.present()
            return
        if self.closed:
            return
        self.closed = True
        self.hide_command(self.toast)
        if self.commands:
            self.commands.close()
        if self.search:
            self.search.close()
        if self.sessions:
            self.sessions.close()
        if self.spaces:
            self.spaces.close()
        if self.compact:
            self.compact.close()
        if self.quick:
            self.quick.close(False)
        if self.editor:
            self.editor.close()
        if self.manager:
            self.manager.close()
        self.transfers.cancel_all()
        for page in self.ws.pages:
            for p in page.panes:
                p.dispose()
        self.ws.pages.clear()
        self.ws.page = None
        self.window.destroy()

    def destroyed(self, *args):
        if self.tmp:
            self.tmp.cleanup()
        if Gtk.main_level():
            Gtk.main_quit()

    def toggle_reconnect(self, item):
        value = item.get_active()
        try:
            self.reconnect_policy.set_enabled(value)
        except (OSError, ValueError):
            alert(
                self.window,
                "Не удалось сохранить настройку",
                "Проверьте доступ к каталогу настроек. "
                + ("Режим не включён." if value else "Режим отключён только в этом окне."),
            )
        if not self.reconnect_policy.enabled():
            for page in self.ws.pages:
                for pane in page.panes:
                    pane.candidate = None
                    pane.dismiss_retry()
                    pane.cancel_countdown()
            offline = [p for page in self.ws.pages for p in page.panes if p.retry_bar]
            for p in offline:
                self.close_panes([p])
                if p.live:  # Keep protected scrollback, not a stale reconnect action.
                    p.retry_bar.destroy()
                    p.retry_bar = p.retry_button = None
                    self.restyle()

    def show_ssh_details(self, pane):
        if (
            self.closed
            or self.manager
            or not pane.live
            or not pane.endpoint
            or self.ws.focus is not pane
        ):
            return
        if isinstance(pane.endpoint, ManualTarget):
            state = "Сеанс завершён" if pane.ended else "Сеанс открыт" if pane.ready() else "Вход…"
            text = f"Адрес или псевдоним: {pane.endpoint.label}\nКлиент: OpenSSH (настройки пользователя)\n{state}"
        else:
            text = ssh_details(pane.endpoint, ready=pane.ready(), ended=pane.ended)
        alert(self.window, "SSH · Сведения о соединении", text)

    def transferring(self, pane):
        return any(pane in (job.source, job.target) for job in self.jobs)

    def can_retry(self, old, active):
        if (
            self.closed
            or self.manager
            or not old.live
            or not old.endpoint
            or not self.ws.owner(old)
            or blocked(self, old)
        ):
            return False
        if active:
            # Never turn a live restart into a retry of an interrupted session or vice versa.
            if self.ws.focus is not old or old.ended or not old.ready() or self.transferring(old):
                return False
        elif not old.retry_bar:
            return False
        if not self.reconnect_policy.enabled():
            if not active:
                self.drop(old)
            return False
        return True

    def retry_ssh(self, old, *, active=False):
        if not self.can_retry(old, active):
            return
        old.cancel_countdown()
        page = self.ws.owner(old)
        epoch = self.ws.lock_epoch
        self.ws.page, page.current = page, old
        self.activate()
        title = (
            "Завершить текущий SSH-сеанс и войти заново?" if active else "Открыть новый SSH-сеанс?"
        )
        warning = "Несохранённая работа может быть потеряна.\n" if active else ""
        if not alert(
            self.window,
            title,
            old.endpoint.label + "\n" + warning + "Команды и передачи не будут повторены.",
            True,
        ):
            return
        # A modal dialog runs a nested GTK loop. Recheck both the owner and the policy.
        if self.ws.lock_epoch != epoch or not self.can_retry(old, active) or self.ws.focus is not old:
            return
        if not os.access("/usr/bin/ssh", os.X_OK) or not os.access(old.start, os.X_OK):
            alert(self.window, "Проверьте доступ к OpenSSH и локальной рабочей папке.")
            return
        if getattr(old.endpoint, "auth", None) == "key" and not (
            os.path.isfile(old.endpoint.key) and os.access(old.endpoint.key, os.R_OK)
        ):
            alert(self.window, "Ключ недоступен. Проверьте путь и права в профиле.")
            return
        self.replace_ssh(old, automatic=False)

    def replace_ssh(self, old, *, automatic):
        page = self.ws.owner(old)
        focused = self.window.get_focus() is old.term
        pair = self.boxes[page]
        index = page.panes.index(old)
        pos = pair.get_position()
        fresh = Pane(self, old.endpoint, old.start, old.program)
        fresh.automatic = automatic
        self.detach_files(old)
        page.panes[index] = fresh
        if page.current is old:
            page.current = fresh
        old.dispose()
        (pair.pack1 if index == 0 else pair.pack2)(fresh.box, True, True)
        if len(page.panes) == 2:
            pair.set_position(pos)
        fresh.box.show_all()
        if automatic:
            self.restyle()
            if focused:
                fresh.term.grab_focus()
        else:
            self.activate()
        fresh.spawn()

    def update_hints(self):
        self.plus.set_tooltip_text(self.keys.hint("Новая вкладка", "new"))

    def edit_keys(self):
        if self.manager or self.editor or self.closed:
            return
        from vp_shortcuts import KeyEditor

        try:
            self.keys = Shortcuts(self.key_path)
        except (ValueError, OSError):
            alert(self.window, "Не удалось прочитать shortcuts.v1", "Файл настроек не изменён.")
            return
        self.update_hints()
        self.editor = KeyEditor(self)

    def themes_menu(self):
        root = Gtk.MenuItem.new_with_label("Темы")
        themes = Gtk.Menu()
        root.set_submenu(themes)
        for name, options, current, choose in (
            ("Форма SSH", EDITOR_LAYOUTS, editor_layout(profile_file()), self.choose_editor_layout),
            ("Подсветка логов", LOG_MODES, self.log_mode, self.choose_log_mode),
        ):
            section = Gtk.MenuItem.new_with_label(name)
            themes.append(section)
            choices = Gtk.Menu()
            section.set_submenu(choices)
            group = None
            for key, title in options.items():
                item = Gtk.RadioMenuItem.new_with_label_from_widget(group, title)
                choices.append(item)
                group = item
                if key == current:
                    item.set_active(True)
            # Opening the menu must never write.
            for item, key in zip(choices.get_children(), options):
                item.connect("toggled", choose, key)
            choices.show_all()
        themes.show_all()
        return root

    def choose_log_mode(self, item, key):
        if self.closed or not item.get_active() or self.log_mode == key:
            return
        try:
            set_log_mode(profile_file(), key)
        except (OSError, ValueError):
            alert(self.window, "Не удалось сохранить подсветку логов", "Проверьте доступ к настройкам.")
            return
        self.log_mode = key
        for page in self.ws.pages:
            for pane in page.panes:
                pane.term.queue_draw()

    def choose_editor_layout(self, item, key):
        if self.closed or not item.get_active():
            return
        try:
            set_editor_layout(profile_file(), key)
        except (OSError, ValueError):
            alert(
                self.window, "Не удалось сохранить вид формы SSH", "Проверьте доступ к настройкам."
            )

    def toggle_suggestions(self, item):
        from vp_suggest import set_enabled

        self.suggestions = False
        for page in self.ws.pages:
            for pane in page.panes:
                if pane.suggest:
                    pane.suggest.dismiss()
        try:
            set_enabled(self.suggest_path, item.get_active())
            self.suggestions = item.get_active()
        except (OSError, ValueError):
            alert(self.window, "Не удалось сохранить настройку. Подсказки отключены в этом окне.")

    def menu(self, event=None):
        pane = self.ws.focus
        page = self.ws.page
        epoch = self.ws.lock_epoch

        def guarded(action):
            def invoke(*_):
                if (not self.closed and epoch == self.ws.lock_epoch and self.ws.page is page
                        and self.ws.focus is pane):
                    action()
            return invoke

        hint = self.keys.hint
        allowed = self.reconnect_policy.enabled()
        switch = Gtk.CheckMenuItem.new_with_label("Ручное переподключение SSH")
        switch.set_active(allowed)
        switch.set_tooltip_text(
            "Разрешить повторный вход вручную во время сеанса и после обрыва.\n"
            "Один автоповтор после обрыва возможен, только если он включён в профиле с SSH-ключом.\n"
            "Если снять эту галочку, автоповтор тоже отключится."
        )
        switch.connect("toggled", self.toggle_reconnect)
        suggestions = Gtk.CheckMenuItem.new_with_label("Подсказки команд")
        suggestions.set_active(self.suggestions)
        suggestions.set_tooltip_text(hint("Только локальный Bash. → принять, список:", "suggest"))
        suggestions.connect("toggled", self.toggle_suggestions)
        items = [
            (hint("Новая вкладка", "new"), self.new),
            (self.tab_menu(), None),
            ("Рабочие пространства…", self.open_spaces),
            ("SSH-подключение…", self.ssh),
            (hint("Палитра SSH", "ssh"), lambda: self.ssh(view="palette")),
            ("Боковая панель SSH", lambda: self.ssh(view="drawer")),
            (hint("Каталог SSH", "ssh_catalog"), lambda: self.ssh(view="catalog")),
            ("Открыть SSH рядом…", lambda: self.ssh(True)),
            (switch, None),
            (hint("Файлы", "files"), lambda: self.run("files")),
            (
                hint("Скрыть панели" if self.compact else "Две панели", "compact"),
                lambda: self.run("compact"),
            ),
            (hint("Загрузить файлы…", "upload"), lambda: choose_upload(pane)),
            ("Загрузить папки…", lambda: choose_upload(pane, folder=True)),
            ("Передачи…", self.transfers.show),
            (hint("Команды…", "commands"), lambda: self.run("commands")),
            (suggestions, None),
            (hint("Поиск по выводу", "search"), lambda: self.run("search")),
            (self.themes_menu(), None),
            (hint("Горячие клавиши…", "keys"), self.edit_keys),
            ("", None),
            (hint("Разделить рядом", "horizontal"), lambda: self.split("horizontal")),
            (hint("Одна над другой", "vertical"), lambda: self.split("vertical")),
            (hint("Дублировать", "clone"), lambda: self.run("clone")),
            (hint("Переименовать…", "rename"), self.rename),
            ("", None),
            (hint("Закрыть вкладку", "close_tab"), lambda: self.close_page(page)),
        ]
        if self.suggestions and pane and pane.suggest:
            mute = Gtk.CheckMenuItem.new_with_label("Без подсказок в этой области")
            mute.set_active(pane.suggest.muted)

            def change_mute():
                if pane.suggest:
                    pane.suggest.muted = mute.get_active()
                    pane.suggest.dismiss()

            mute.connect("toggled", guarded(change_mute))
            items.insert(items.index((suggestions, None)) + 1, (mute, None))
        if page and len(page.panes) > 1:
            items.insert(-1, (hint("Закрыть область", "close_one"), lambda: self.close_one(pane)))
        if pane and pane.endpoint:
            session = [("Сведения о соединении", lambda: self.show_ssh_details(pane))]
            active = not pane.ended
            if allowed and (pane.retry_bar or (active and pane.ready())):
                retry = Gtk.MenuItem.new_with_label("Переподключить SSH…")
                retry.connect("activate", guarded(lambda: self.retry_ssh(pane, active=active)))
                if active and self.transferring(pane):
                    retry.set_sensitive(False)
                    retry.set_tooltip_text("Дождитесь завершения передач этого сеанса.")
                session.append((retry, None))
            items[:0] = [*session, ("", None)]
        if pane and pane.live and pane.pid and not pane.ended:
            key, target = pane.foreground()
            if key and target and Path(key).is_socket():
                items[:0] = [("Сессии…", lambda: self.open_sessions(pane, key)),
                             ("Фоновая сессия…", lambda: self.open_sessions(pane, key, True)), ("", None)]
                if pane.tmux:
                    items.insert(2, ("Отсоединиться…", lambda: self.close_panes([pane])))
        if page:
            lock = not page.locked
            items.insert(0, ("Только просмотр" if lock else "Снять блокировку",
                             lambda: self.set_locked(page, lock)))
        items = [(title, guarded(fn) if fn else None) for title, fn in items]
        self.popup = menu_for(items, None if event else self.chevron, event)

    def open_sessions(self, pane, key, create=False):
        if blocked(self, pane):
            return
        if (self.closed or self.manager or self.editor or self.spaces or self.sessions
                or self.ws.focus is not pane or not pane.live or not pane.pid or pane.ended):
            return
        from vp_sessions import identity
        from vp_sessions_ui import SessionPanel

        current, target = pane.foreground()
        if not pane.endpoint and pane.term.get_pty():
            current, target = inspect_foreground(pane.pid, pane.term.get_pty().get_fd(),
                                                 pane.control_dir, retry=True)
        try:
            if not key or key != current or not target:
                raise ValueError
            mux = key, identity(key)
            if pane.mux and pane.mux != mux:
                raise ValueError
        except (ValueError, OSError):
            alert(self.window, "Нужен активный SSH. Откройте сервер через меню SSH-подключений.")
            return
        if self.quick:
            self.quick.close()
        self.sessions = SessionPanel(self, pane, target, mux)
        self.sessions.refresh(create)

    def open_spaces(self):
        if self.closed or self.manager or self.editor or self.spaces or not self.ws.focus:
            return
        if self.quick:
            self.quick.close()
        from vp_spaces_ui import SpacePanel
        from vp_workspaces import Spaces

        try:
            store = Spaces(profile_file())
        except (ValueError, OSError):
            alert(self.window, "Не удалось прочитать workspaces.v1. Файл не изменён.")
            return
        self.spaces = SpacePanel(self, store)

    def rename(self):
        page = self.ws.page
        if not page:
            return
        dlg = Gtk.Dialog(
            title="Имя вкладки", transient_for=self.window, modal=True, destroy_with_parent=True
        )
        dlg.add_buttons("Отмена", Gtk.ResponseType.CANCEL, "Сохранить", Gtk.ResponseType.OK)
        dlg.set_default_response(Gtk.ResponseType.OK)
        text = Gtk.Entry(
            text=page.title or page.current.title, max_length=64, activates_default=True, margin=12
        )
        dlg.get_content_area().add(text)
        dlg.show_all()
        if dlg.run() == Gtk.ResponseType.OK and page in self.ws.pages:
            page.title = text.get_text().strip()
            self.restyle()
        dlg.destroy()

    def ssh(self, beside=False, view=None):
        if beside and blocked(self, self.ws.focus):
            return
        if self.manager:
            if view:
                self.manager.switch(view)
            return
        if not os.access("/usr/bin/ssh", os.X_OK):
            alert(self.window, "Не найден /usr/bin/ssh", "Нужен системный клиент OpenSSH.")
            return
        from vp_manager import Manager

        try:
            book = SSHBook(profile_file())
        except (ValueError, OSError):
            alert(
                self.window,
                "Не удалось прочитать профили SSH",
                "Проверьте файлы hosts и ssh-profiles.v1 в каталоге настроек Vulporyn. Файлы не изменены.",
            )
            return
        self.manager = Manager(self, book, beside, view or book.view)

    def key(self, window, event):
        p = self.ws.focus
        if not p or self.closed:
            return False
        state = event.state
        key = shortcut_key(window, event)
        if self.commands:
            return self.commands.keyboard(window.get_focus(), event, key)
        if key is None:
            return bool(self.editor and self.editor.recording)
        ctrl, shift, alt = bool(state & CTRL), bool(state & SHIFT), bool(state & ALT)
        focus = window.get_focus()
        if self.search:
            return self.search.keyboard(focus, key, ctrl, shift, alt)
        if self.sessions:
            return self.sessions.keyboard(focus, key, ctrl, shift, alt)
        if self.spaces:
            return self.spaces.keyboard(focus, key, ctrl, shift, alt)
        if self.tab_gesture and key == "Escape":
            self.cancel_tab_drag()
            return True
        if self.editor:
            return self.editor.keyboard(focus, key, ctrl, shift, alt)
        if self.manager:
            return self.manager.keyboard(focus, key, ctrl, shift, alt)
        if self.compact and not self.quick and self.compact.keyboard(focus, key, ctrl, shift, alt):
            return True
        if ctrl and not alt and key.lower() == "a":
            for view in (self.quick, p.panel):
                if view and view.tree is not None and focus == view.tree:
                    view.select_all(clear=shift)
                    return True
        if self.quick:
            if self.quick.tree is not None and focus != self.quick.tree:
                self.quick.close(False)
            elif not (ctrl or alt or shift) and self.quick.key(key):
                return True
        if isinstance(focus, Gtk.Entry):
            if key == "Escape":
                self.activate()
                return True
            return False
        if p.panel and focus == p.panel.tree and p.panel.key(key, ctrl, shift, alt):
            return True
        command = action(
            key,
            ctrl,
            shift,
            alt,
            bindings=self.keys,
            selected=focus == p.term and p.term.get_has_selection(),
        )
        if command in ("quick_copy", "quick_paste") and focus != p.term:
            return False
        if command in ("copy", "paste", "history_up", "history_down") and focus != p.term:
            return False
        if not command:
            # Without a Latin group VTE otherwise types Cyrillic for Ctrl+C,
            # Ctrl+X, etc. Leave the event to VTE (including its input lock).
            if (focus == p.term and ctrl and not (alt or shift) and len(key) == 1
                    and "a" <= key <= "z" and event.keyval != ord(key)):
                keymap = Gdk.Keymap.get_for_display(window.get_display())
                if not keymap.get_entries_for_keyval(ord(key))[0]:
                    event.keyval = ord(key)
            if p.panel and focus == p.term and key in ("Return", "KP_Enter", "Tab", "ISO_Left_Tab"):
                p.panel.navigation()
            return False
        self.run(command)
        return True

    def run(self, cmd):
        p = self.ws.focus
        if not p or not self.ws.page or self.closed or self.commands:
            return
        if cmd == "suggest":
            if p.suggest:
                p.suggest.expand()
            return
        if p.suggest:
            p.suggest.dismiss()
        if cmd == "fix":
            from vp_fix import request

            request(p)
            return
        if self.quick:
            self.quick.close()
        if cmd == "commands":
            if self.search or self.manager or self.editor or self.sessions or self.spaces or self.file_editor:
                return
            target = p.command_target()
            if not target:
                notice(self, "Только просмотр" if self.ws.page.locked else "Нужна активная оболочка или SSH")
                return
            from vp_commands import Library
            from vp_commands_ui import CommandPalette

            try:
                library = Library(profile_file().with_name("commands.v1"))
            except (OSError, ValueError):
                alert(self.window, "Не удалось прочитать commands.v1. Файл не изменён.")
                return
            self.commands = CommandPalette(self, library, target)
            return
        if cmd == "search":
            from vp_search_ui import OutputSearch

            if not (self.search or self.manager or self.editor or self.sessions or self.spaces):
                self.search = OutputSearch(self)
            return
        if cmd in ("quick_copy", "quick_paste"):
            if not p.ended:
                quick_files(p, cmd == "quick_copy")
            return
        if p.ended and cmd in ("clone", "paste", "paste_files", "upload", "files"):
            return
        if cmd in ("Left", "Right", "Up", "Down"):
            self.ws.move(cmd)
        elif cmd.startswith("tab"):
            self.ws.go(int(cmd[3:]) - 1)
        elif cmd in ("next", "prev"):
            self.ws.cycle(1 if cmd == "next" else -1)
        elif cmd == "toggle":
            panes = self.ws.page.panes
            self.ws.page.current = panes[-1] if p is panes[0] else panes[0]
        elif cmd == "new":
            return self.new(start=p.cwd())
        elif cmd == "sh":
            return self.new(start=p.cwd(), program="/bin/sh")
        elif cmd == "clone":
            if self.ws.page.locked:
                return notice(self, "Только просмотр")
            return self.new(p.endpoint, p.cwd(), p.program, adjacent=True)
        elif cmd in ("vertical", "horizontal"):
            return self.split(cmd)
        elif cmd == "close_tab":
            return self.close_page(self.ws.page)
        elif cmd == "close_one":
            return self.close_one(p)
        elif cmd == "rename":
            return self.rename()
        elif cmd in ("ssh", "ssh_catalog"):
            return self.ssh(view="palette" if cmd == "ssh" else "catalog")
        elif cmd == "keys":
            return self.edit_keys()
        elif cmd in ("history_up", "history_down"):
            adj = p.term.get_vadjustment()
            step = max(1, adj.get_page_size() - 1)
            adj.set_value(adj.get_value() + (step if cmd == "history_down" else -step))
            return
        elif cmd == "compact":
            return self.toggle_compact()
        elif cmd == "files":
            return p.files()
        elif cmd == "copy":
            return p.copy()
        elif cmd == "paste":
            return p.paste()
        elif cmd == "upload":
            return choose_upload(p)
        elif cmd == "paste_files":
            return paste_files(p)
        self.activate()


def check_installation():
    # Import the actual deferred entry points, without constructing a window,
    # reading profiles, spawning a shell or connecting to a server.
    try:
        from urllib.parse import unquote, urlsplit  # noqa: F401

        from vp_gtk import Gio  # noqa: F401
        from vp_commands import Library  # noqa: F401
        from vp_commands_ui import CommandPalette  # noqa: F401
        from vp_edit_ui import Editor  # noqa: F401
        from vp_fix import binding, prepare  # noqa: F401
        from vp_suggest import Suggestions, parse  # noqa: F401
        from vp_import import Preview  # noqa: F401
        from vp_import_ui import ImportPage  # noqa: F401
        from vp_manager import Manager  # noqa: F401
        from vp_retry import allowed, consent  # noqa: F401
        from vp_logs import draw_logs  # noqa: F401
        from vp_search_ui import OutputSearch  # noqa: F401
        from vp_paths import visible_hint  # noqa: F401
        from vp_sftp import copy_files, entries, remote_home, selected_entry  # noqa: F401
        from vp_shortcuts import KeyEditor  # noqa: F401
        from vp_workspaces import Spaces  # noqa: F401
        from vp_spaces_ui import SpacePanel  # noqa: F401
        from vp_sessions import request  # noqa: F401
        from vp_sessions_ui import SessionPanel  # noqa: F401

        if os.name == "posix":
            from termios import tcgetattr  # noqa: F401
            from fcntl import flock  # noqa: F401
    except (ImportError, OSError, SyntaxError, ValueError) as exc:
        sys.exit(f"Vulporyn: не удалось загрузить модуль: {exc}")

    for name in ("jade.css", "jade.png", "suggestions.tsv"):
        path = HERE / name
        try:
            if not path.is_file() or not path.stat().st_size:
                raise ValueError("файл отсутствует или пуст")
            if name == "jade.css":
                if Gtk.CssProvider().load_from_path(str(path)) is False:
                    raise ValueError("не удалось загрузить тему")
            elif name == "suggestions.tsv":
                parse(path.read_text("utf-8"))
            else:
                load_icon()
        except (OSError, ValueError, GLib.Error) as exc:
            sys.exit(f"Vulporyn: {name}: {exc}")


def main():
    if not sys.platform.startswith("linux"):
        sys.exit("Linux Desktop: запустите в графическом сеансе Linux.")
    if not Gdk.Screen.get_default():
        sys.exit("Графический сеанс не найден. Для консоли используйте отдельную версию TUI.")
    if sys.argv[1:] == ["--check"]:
        check_installation()
        print(
            "Vulporyn Desktop",
            VERSION,
            "GTK",
            Gtk.get_major_version(),
            Gtk.get_minor_version(),
            "VTE",
            Vte.get_major_version(),
            Vte.get_minor_version(),
            "SSH",
            os.access("/usr/bin/ssh", os.X_OK),
        )
        return
    GLib.set_prgname("vulporyn")
    Gdk.set_program_class("Vulporyn")
    GLib.set_application_name("Vulporyn")
    app = Desktop()
    try:
        Gtk.main()
    finally:
        app.shutdown()


if __name__ == "__main__":
    main()