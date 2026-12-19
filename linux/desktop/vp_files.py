"""Per-pane local/SFTP views. Workers never touch GTK or the system clipboard."""

import hashlib
import os
import posixpath
import threading
import time
import unicodedata
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import vp_export
from vp_core import (
    Endpoint,
    MarkSet,
    SSHProfile,
    conflict_compare,
    drop_path_text,
    local_uris,
    profile_file,
    set_conflict_compare,
    transfer_metrics,
)
from vp_gtk import Gdk, GLib, Gtk, Pango, alert, button, label, pack, style


def blocked(app, *panes, epoch=None, active=True):
    """Check both route owners, including tabs borrowing a locked SSH master."""
    ws = app.ws
    if app.closed or (epoch is not None and epoch != ws.lock_epoch):
        return True
    if any(p is not None and not ws.owner(p) for p in panes):
        return True
    locked = [page for page in ws.pages if page.locked]
    if not locked:
        return False
    # A Bash master can lend a channel before SFTP is ever opened. Inspect
    # the current socket on both sides without rebinding a stale file panel.
    sockets = {key for p in panes if p and (key := p.foreground()[0])}
    for page in locked:
        if (active and ws.page is page) or any(
                p in panes or p.foreground()[0] in sockets for p in page.panes):
            notice(app, "Только просмотр")
            return True
    return False


def location(pane):
    endpoint = (pane.endpoint or pane.manual) if pane else None
    return endpoint.label if endpoint else "Этот ПК"


def safe(s):
    return bool(s) and not any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in s)


def format_size(n):
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024:
            return f"{n:.0f} {unit}" if n >= 10 or unit == "Б" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} ТБ"


def worker(fn, finish):
    def run():
        try:
            result = fn()
        except Exception as exc:  # noqa: BLE001 - always release the GUI job slot on worker failure
            GLib.idle_add(finish, None, str(exc) or type(exc).__name__)
        else:
            GLib.idle_add(finish, result, "")

    threading.Thread(target=run, daemon=False).start()


def compare_enabled():
    return conflict_compare(profile_file())


def comparison(pair, kind):
    lines = []
    for title, typ, (_, size, stamp) in zip(("Источник", "На месте"), kind, pair):
        amount = "Папка" if typ == "folder" else format_size(size) if size is not None else "—"
        try:
            date = (
                time.strftime("%d.%m.%y %H:%M", time.localtime(stamp)) if stamp is not None else "—"
            )
        except (OverflowError, OSError, ValueError):
            date = "—"
        lines.append(f"{title}   ·   {amount}   ·   {date}")
    return "\n".join(lines)


class TransferStop(threading.Event):
    # Loss of the pane is not the user's explicit cancellation.
    disconnected = False


def _binding(pane):
    """Return a credential-free resume route and the current live socket pin."""
    if not pane or not pane.remote:
        return None, None
    from vp_manual import ManualTarget, inspect_foreground
    from vp_sessions import identity

    node = pane.endpoint or pane.manual
    if not pane.ready() or not node or node.commands(pane.socket)[1] != pane.remote:
        raise ValueError("Сеанс SSH изменился")
    if pane.manual:
        # In particular don't treat an arbitrary -F configuration as the same host.
        pty = pane.term.get_pty()
        if not pty:
            raise ValueError("Нет терминала")
        sock, node = inspect_foreground(pane.pid, pty.get_fd(), pane.control_dir, retry=True)
        if (not isinstance(node, ManualTarget) or sock != pane.socket
                or node.identity != pane.manual.identity):
            raise ValueError("Нельзя проверить адрес сеанса")
    pin = pane.socket, identity(pane.socket)
    if getattr(pane, "mux", None) and pane.mux != pin:
        raise ValueError("Сеанс SSH изменился")
    if isinstance(node, ManualTarget):
        # An alias may resolve differently even for identical argv. Keep this
        # pin across pauses, including tabs attached to a manual master.
        key = ("manual", node.identity, pin)
    # Only the built-in profile and bare endpoint start masters with -F none.
    elif type(node) is SSHProfile:
        # SSHProfile validates the auth method and absolute identity path. Keep
        # neither the profile nor the path, and never open the private key.
        key_id = hashlib.sha256(os.fsencode(node.key)).digest() if node.key else None
        key = ("profile", node.endpoint.identity, node.auth, key_id)
    elif type(node) is Endpoint:
        key = ("endpoint", node.identity)
    else:
        raise ValueError("Нельзя проверить адрес сеанса")
    return key, pin


@dataclass(eq=False)
class Job:
    source: Any
    start: str
    names: tuple
    target: Any
    dest: str
    cancel: TransferStop = field(default_factory=TransferStop)
    t0: float = 0
    amount: int = 0
    total: Any = None
    started: float = 0
    status: str = "Ожидает"
    skipped: list = field(default_factory=list)
    compare: bool = False
    ask: Any = None
    source_dirs: Any = None
    state: Any = None
    resuming: bool = False
    baseline: int = 0
    local_pin: Any = None

    def resolve(self, name, kind, pair=None):
        done = threading.Event()
        answer = []
        GLib.idle_add(self.ask, self, name, kind, pair, answer, done)
        while not done.wait(0.1):
            if self.cancel.is_set():
                raise InterruptedError("Cancelled")
        if self.cancel.is_set() or not answer:
            raise InterruptedError("Cancelled")
        return answer[0]

    def __post_init__(self):
        self.src_argv = self.source.remote if self.source else None
        self.dst_argv = self.target.remote if self.target else None
        self.caption = self.names[0] + (f"  +{len(self.names) - 1}" if len(self.names) > 1 else "")
        parents = tuple(dict.fromkeys(self.source_dirs or (self.start,)))
        start = ", ".join(parents[:8]) + (f" … ещё {len(parents) - 8}" if len(parents) > 8 else "")
        self.labels = location(self.source), location(self.target)
        self.route = (
            f"{self.labels[0]} · {start}",
            f"{self.labels[1]} · {self.dest}",
        )

        self.keys = self.pins = ()
        if self.src_argv or self.dst_argv:
            try:
                self.keys, self.pins = zip(_binding(self.source), _binding(self.target))
            except (ValueError, OSError):
                pass  # Existing transfer only; no safe way to match a later login.

    def progress(self, amount):
        if self.resuming and self.status == "Проверка…":
            self.baseline = amount
            self.started = time.monotonic()
            self.status = "Копируется"
        self.amount = amount

    def planned(self, size):
        self.started = time.monotonic()
        self.total = size

    def sample(self, now):
        elapsed = max(0, now - self.started)
        if self.resuming:
            # Keep cumulative progress but measure rate only since verification.
            fresh = self.amount - self.baseline
            elapsed = max(0.1, elapsed) * self.amount / fresh if fresh > 0 else 0
        return self.amount, self.total, elapsed

    def detail(self, now):
        if self.status != "Копируется":
            return self.status
        if self.total is None:
            return "Подготовка…"
        if self.amount >= self.total:
            return "Завершение…"
        pct, rate, eta = transfer_metrics([self.sample(now)])
        if not eta:
            return f"{pct}%"
        minutes, seconds = divmod(eta, 60)
        hours, minutes = divmod(minutes, 60)
        duration = (f"{hours}:" if hours else "") + f"{minutes:02}:{seconds:02}"
        return f"{pct}% · {format_size(rate)}/с · осталось ≈ {duration}"

    def run(self):
        import vp_sftp as backend

        if self.resuming or self.local_pin:
            from vp_sessions import identity

            if any(pin and identity(pin[0]) != pin[1] for pin in self.pins):
                raise ConnectionError("Сеанс SSH изменился")
        if self.resuming:
            return backend.resume_files(
                self.state, self.src_argv, self.dst_argv, self.cancel, self.progress
            )
        if self.keys:
            self.state = backend.Resume()
        return backend.copy_files(
            self.src_argv,
            self.start,
            self.names,
            self.dst_argv,
            self.dest,
            self.cancel,
            self.progress,
            resolve=self.resolve if self.ask else None,
            compare=self.compare,
            skipped=self.skipped,
            planned=self.planned,
            **({"resume": self.state} if self.state else {}),
            **({"source_dirs": self.source_dirs} if self.source_dirs else {}),
            **({"local_pin": self.local_pin} if self.local_pin else {}),
        )


class Transfers:
    def __init__(self, app):
        self.app = app
        self.pending = []
        self.paused = []
        self.corner = self.corner_job = None
        self.folded = False
        self.history = deque(maxlen=16)
        self.timer = self.popup = None
        self.compare = compare_enabled()
        self.card = None
        self.questions = deque()
        self.badge = style(Gtk.Button(), "indicator")
        self.badge.set_can_focus(False)
        self.badge.connect("clicked", lambda *_: self.show())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.badge.add(box)
        self.caption = pack(box, Gtk.Label(width_chars=17))
        self.line = pack(box, Gtk.ProgressBar())
        box.show_all()
        self.badge.set_halign(Gtk.Align.END)
        self.badge.set_valign(Gtk.Align.END)
        self.badge.set_margin_end(12)
        self.badge.set_margin_bottom(10)
        self.badge.set_no_show_all(True)
        app.overlay.add_overlay(self.badge)

    def toggle_compare(self, toggle):
        value = toggle.get_active()
        if value == self.compare:
            return
        try:
            set_conflict_compare(profile_file(), value)
        except (OSError, ValueError):
            toggle.set_active(self.compare)
            alert(self.app.window, "Не удалось сохранить вид совпадений")
            return
        self.compare = value

    def ask(self, job, name, kind, pair, answer, done):
        if self.app.closed or job.cancel.is_set() or job not in self.pending:
            job.cancel.set()
            done.set()
            return False
        job.status = "Выбор действия"
        self.questions.append((job, name, kind, pair, answer, done))
        self.prompt()
        return False

    def prompt(self):
        if self.card or not self.questions or self.app.closed:
            return
        job, name, kind, pair, answer, done = self.questions[0]
        card = self.card = style(Gtk.EventBox(), "conflict")
        align = Gtk.Align.CENTER if pair else Gtk.Align.END
        card.set_halign(align)
        card.set_valign(align)
        if not pair:
            card.set_margin_bottom(38)
            card.set_margin_end(10)
        card.set_size_request(272, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, margin=7)
        card.add(box)
        dest = f"{location(job.target)} · {job.dest}"
        heading = pack(box, Gtk.Box(spacing=4))
        pack(heading, style(label(dest), "muted"), True).set_tooltip_text(dest)
        title = pack(box, label(f"{name} уже есть"))
        title.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        parent = job.start
        if job.source_dirs:
            parent = job.source_dirs[job.names.index(name.split("/", 1)[0])]
        title.set_tooltip_text(f"{location(job.source)} · {parent}\n{name}")
        if pair:
            self.details = pack(box, label(comparison(pair, kind)))
        self.apply_all = pack(box, Gtk.CheckButton(label="Для всех таких совпадений"))
        self.apply_all.set_tooltip_text("Только в этой передаче, для той же пары типов")
        row = pack(box, Gtk.Box(spacing=4))

        def choose(action):
            if card is not self.card:
                return
            if action == "replace":
                # Move confirmation away from the first click to avoid double-click replacement.
                if self.special is None:
                    return
                self.special.destroy()
                self.keep.destroy()
                self.special = style(option("Да, заменить", "confirmed"), "replace")
                self.special.show_all()
                self.skip.set_sensitive(False)
                self.apply_all.set_sensitive(False)
                title.set_text(
                    "Заменить все такие файлы?"
                    if self.apply_all.get_active()
                    else f"Заменить {name}?"
                )
                return
            if action == "cancel":
                self.stop(job)
                return
            answer.append(
                ("replace" if action == "confirmed" else action, self.apply_all.get_active())
            )
            self.questions.popleft()
            self.card = None
            card.destroy()
            job.status = "Копируется"
            done.set()
            self.prompt()

        def option(text, action):
            btn = pack(row, button(text, lambda: choose(action)), True)
            btn.set_can_focus(True)
            return btn

        option("Отмена", "cancel")
        self.skip = option("Пропустить", "skip")
        self.keep = style(option("Сохранить оба", "both"), "primary")
        self.special = None
        if kind[0] == kind[1]:
            folder = kind[0] == "folder"
            self.special = pack(
                heading,
                button(
                    "Объединить" if folder else "Заменить",
                    lambda: choose("merge" if folder else "replace"),
                ),
            )
            self.special.set_can_focus(True)
            if not folder:
                style(self.special, "replace")
        self.app.overlay.add_overlay(card)
        card.show_all()

    def dismiss(self, job):
        if self.questions and self.questions[0][0] is job and self.card:
            self.card.destroy()
            self.card = None
        self.questions = deque(q for q in self.questions if q[0] is not job)
        self.prompt()

    def review_group(self, title, detail):
        # All names must fit without pushing the default No button off screen.
        dialog = Gtk.MessageDialog(
            transient_for=self.app.window, modal=True, destroy_with_parent=True,
            message_type=Gtk.MessageType.QUESTION, buttons=Gtk.ButtonsType.YES_NO, text=title,
        )
        dialog.set_default_response(Gtk.ResponseType.NO)
        scroll = Gtk.ScrolledWindow()
        scroll.set_size_request(360, 185)
        review = Gtk.Label(xalign=0, yalign=0)
        review.set_text(detail)
        scroll.add(review)
        dialog.get_message_area().add(scroll)
        scroll.show_all()
        try:
            return dialog.run() == Gtk.ResponseType.YES
        finally:
            dialog.destroy()

    def submit(self, source, start, names, target, dest, edit_path=False, *, source_dirs=None,
               export=None):
        if not names or blocked(self.app, source, target):
            return
        local_pin = None
        if export is not None:
            if target is not None or edit_path or not export(source, start):
                return
            try:
                local_pin = vp_export.directory(dest)
            except (OSError, ValueError):
                notice(self.app, "Выберите доступную локальную папку без ссылок")
                return
        epoch = self.app.ws.lock_epoch
        # Preserve the type snapshot for internal selections, including queued jobs.
        if not isinstance(names, tuple):
            names = tuple(names)
        if (
            not posixpath.isabs(start)
            or (
                source_dirs is not None
                and (
                    source is not None
                    or len(source_dirs) != len(names)
                    or any(not safe(d) or not posixpath.isabs(d) for d in source_dirs)
                )
            )
            or not all(map(safe, (start, *names)))
            or (not (edit_path and dest == "") and not (safe(dest) and posixpath.isabs(dest)))
            or any("/" in x or x in (".", "..") for x in names)
        ):
            alert(self.app.window, "Недопустимый путь или имя")
            return
        for p in (source, target):
            if p is not None and not p.ready():
                alert(self.app.window, "Сеанс не готов. Проверьте подключение.")
                return
        binding = [p.socket if p else None for p in (source, target)]
        heading = f"{location(source)} · {start}"
        preview = names if export is not None else names[:8]
        if source_dirs:
            heading = f"{location(source)} · Папок: {len(set(source_dirs))}"
            preview = [posixpath.join(d, n) for d, n in zip(source_dirs, preview)]
        detail = f"{heading}\n→ {location(target)} · {dest}\n\n" + "\n".join(preview)
        if len(names) > len(preview):
            detail += f"\n… ещё {len(names) - 8}"
        if export is not None and (len(names) > 8 or len(detail) > 600):
            if not self.review_group(f"Копировать: {len(names)}?", detail):
                return
        elif edit_path:
            dialog = Gtk.MessageDialog(
                transient_for=self.app.window,
                modal=True,
                destroy_with_parent=True,
                message_type=Gtk.MessageType.QUESTION,
                buttons=Gtk.ButtonsType.YES_NO,
                text=f"Копировать: {len(names)}?",
            )
            dialog.set_default_response(Gtk.ResponseType.NO)
            dialog.format_secondary_text(
                heading
                + "\n"
                + "\n".join(preview)
                + (f"\n… ещё {len(names) - 8}" if len(names) > 8 else "")
                + f"\n\n→ {location(target)} · Папка SFTP"
            )
            path = Gtk.Entry(text=dest, width_chars=40)
            path.set_placeholder_text("Укажите абсолютный путь на сервере")
            dialog.set_response_sensitive(Gtk.ResponseType.YES, bool(dest))
            path.connect(
                "changed",
                lambda e: dialog.set_response_sensitive(
                    Gtk.ResponseType.YES, e.get_text().startswith("/")
                ),
            )
            dialog.get_message_area().add(path)
            path.show()
            try:
                if dialog.run() != Gtk.ResponseType.YES:
                    return
                dest = path.get_text()
            finally:
                dialog.destroy()
            if (
                not safe(dest)
                or not dest.startswith("/")
                or any(x in (".", "..") for x in dest.split("/"))
            ):
                alert(self.app.window, "Укажите абсолютный путь на сервере без . и ..")
                return
            dest = posixpath.normpath(dest)
        elif not alert(self.app.window, f"Копировать: {len(names)}?", detail, True):
            return
        if blocked(self.app, source, target, epoch=epoch):
            return
        if any(p and not p.ready() for p in (source, target)):
            return
        if binding != [p.socket if p else None for p in (source, target)]:
            return
        if export is not None:
            try:
                if not export(source, start) or vp_export.directory(dest) != local_pin:
                    return
            except (OSError, ValueError):
                return
        job = Job(source, start, names, target, dest, source_dirs=source_dirs, local_pin=local_pin)
        if export is not None and (not job.pins or not export(source, start, job)):
            return
        self.pending.append(job)
        self.dispatch()

    def pause(self, job, reason="Связь прервалась"):
        # Don't hold dead panes, auth profiles or stale channel arguments in the queue.
        job.source = job.target = job.src_argv = job.dst_argv = job.ask = None
        job.pins = ()
        job.t0 = 0
        job.status = reason
        self.paused.insert(0, job)
        self.folded = False

    def resume(self, job):
        if self.app.closed or job not in self.paused:
            return
        live = {}
        for page in self.app.ws.pages:
            for pane in page.panes:
                if not pane.live or pane.ended:
                    continue
                if not pane.endpoint and any(key and key[0] == "manual" for key in job.keys):
                    pane.sync_files()
                try:
                    key, pin = _binding(pane)
                except (ValueError, OSError):
                    continue
                if key and key in job.keys:
                    live.setdefault(key, {})[pin] = pane
        if any(key and len(live.get(key, {})) != 1 for key in job.keys):
            alert(self.app.window, "Проверьте подключения SSH",
                  "Нужен один подходящий сеанс для каждого адреса. Для ручного SSH — "
                  "исходный сеанс.\n" + "\n→ ".join(job.route))
            return
        pins = tuple(next(iter(live[k])) if k else None for k in job.keys)
        sides = tuple(live[k][pin] if k else None for k, pin in zip(job.keys, pins))
        if blocked(self.app, *sides):
            return
        job.pins = pins
        job.source, job.target = sides
        job.src_argv = job.source.remote if job.source else None
        job.dst_argv = job.target.remote if job.target else None
        job.cancel = TransferStop()
        job.resuming = True
        job.status = "Ожидает"
        job.baseline = job.amount
        self.paused.remove(job)
        self.pending.append(job)
        self.dispatch()

    def forget_paused(self, job):
        if job in self.paused and alert(
            self.app.window, "Убрать из очереди?",
            "Продолжить будет нельзя. Временный файл останется на месте.\n" + job.state.partial, True
        ) and job in self.paused:
            self.paused.remove(job)
            self.update()

    def fold(self):
        self.folded = True
        self.update()

    def show_corner(self):
        current = self.paused[0] if self.paused and not (self.folded or self.card) else None
        if self.corner and (not current or self.corner_job != (current, current.status)):
            self.corner.destroy()
            self.corner = self.corner_job = None
        if not current or self.corner:
            return
        job = current
        self.corner_job = (job, job.status)
        card = self.corner = style(style(Gtk.EventBox(), "conflict"), "resume")
        card.set_halign(Gtk.Align.END)
        card.set_valign(Gtk.Align.END)
        card.set_margin_bottom(38)
        card.set_margin_end(12)
        card.set_size_request(350, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=9)
        card.add(box)
        row = pack(box, Gtk.Box(spacing=6))
        route = " → ".join(job.labels)
        pack(row, style(label(route), "route"), True).set_tooltip_text(route)
        pack(row, button("Свернуть", self.fold)).set_can_focus(True)
        line = pack(box, Gtk.Box(spacing=6))
        path = job.state.remaining[0][0]
        name = pack(line, label(posixpath.basename(path)), True)
        name.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        name.set_tooltip_text(path)
        pack(line, style(Gtk.Label(label=job.status), "warning"))
        ratio = min(0.99, job.amount / max(1, job.total))
        pack(box, Gtk.ProgressBar()).set_fraction(ratio)
        info = pack(box, Gtk.Box())
        pack(info, style(label(f"{format_size(job.amount)} из {format_size(job.total)}"), "muted"), True)
        pack(info, Gtk.Label(label=f"{ratio:.0%}"))
        buttons = pack(box, Gtk.Box())
        pack(buttons, button("Подробнее", self.show)).set_can_focus(True)
        pack(buttons, label(), True)
        action = pack(buttons, style(button("Продолжить", lambda: self.resume(job)), "primary"))
        action.set_can_focus(True)
        self.app.overlay.add_overlay(card)
        card.show_all()

    def paused_row(self, job):
        col = pack(self.listbox, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3))
        row = pack(col, Gtk.Box(spacing=6))
        path, target, _ = job.state.remaining[0]
        pack(row, label(posixpath.basename(path)), True).set_tooltip_text(job.caption)
        pack(row, button("Продолжить", lambda: self.resume(job))).set_can_focus(True)
        pack(row, button("×", lambda: self.forget_paused(job), "Убрать из очереди"))
        pack(col, label(f"{job.status} · {format_size(job.amount)} из {format_size(job.total)}"))
        for prefix, endpoint, value in zip(("Из", "В"), job.labels, (path, target)):
            text = f"{prefix}: {endpoint} · {value}"
            item = pack(col, style(label(text), "muted"))
            item.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            item.set_tooltip_text(text)

    def dispatch(self):
        active = sum(bool(j.t0) for j in self.pending)
        for job in list(self.pending):
            if job.t0 or active >= 2:
                continue
            if job.cancel.is_set():
                self.pending.remove(job)
                continue
            sides = (job.source, job.target)
            stale = any(p and (p.remote is not argv or not p.ready())
                        for p, argv in zip(sides, (job.src_argv, job.dst_argv)))
            if job.resuming or job.local_pin:
                try:
                    stale |= tuple(map(_binding, sides)) != tuple(zip(job.keys, job.pins))
                except (ValueError, OSError):
                    stale = True
            if stale or blocked(self.app, *sides, active=False):
                if job.resuming:
                    self.pending.remove(job)
                    self.pause(job)
                else:
                    self.stop(job)
                continue
            active += 1
            job.t0 = time.monotonic()
            job.ask = self.ask
            job.compare = self.compare
            job.status = "Проверка…" if job.resuming else "Копируется"
            worker(job.run, lambda count, error, j=job: self.finished(j, count, error))
        if self.pending and not self.timer:
            self.timer = GLib.timeout_add(350, self.tick)
        self.update()

    def finished(self, job, count, error):
        if self.app.closed or job not in self.pending:
            return False
        self.pending.remove(job)
        self.dismiss(job)
        failed = bool(error) and not job.cancel.is_set()
        if failed and job.state and job.state.partial:
            blocked = job.resuming and not job.cancel.disconnected
            self.pause(job, "Не продолжено" if blocked else "Связь прервалась")
            self.dispatch()
            if blocked:
                alert(self.app.window, "Не удалось продолжить передачу", error[:420])
            return False
        job.status = "Ошибка" if failed else "Отменено" if error else "Готово"
        if not error and job.skipped:
            job.status += f": {count} · пропусков: {len(job.skipped)}"
        self.history.appendleft((job.status, job.caption, format_size(job.amount), job.route))
        if job.target and job.target.live and job.target.panel:
            view = job.target.panel
            if view.path == job.dest and not view.loading:
                view.open(job.dest)
        if self.app.compact:
            self.app.compact.refresh(job)
        self.dispatch()
        if failed:
            alert(self.app.window, "Копирование остановлено", error[:420])
        return False

    def stop(self, job):
        job.cancel.set()
        self.dismiss(job)
        job.status = "Отмена…"
        if not job.t0 and job in self.pending:
            self.pending.remove(job)
            self.history.appendleft(("Отменено", job.caption, "—", job.route))
        self.update()

    def stop_for(self, pane):
        for job in list(self.pending):
            if job.source is pane or job.target is pane:
                if job.t0 and job.state and job.total is not None:
                    job.cancel.disconnected = True
                elif job.resuming:
                    self.pending.remove(job)
                    self.pause(job)
                    self.update()
                else:
                    self.stop(job)

    def cancel_all(self):
        self.paused.clear()
        self.questions.clear()
        if self.card:
            self.card.destroy()
            self.card = None
        for job in self.pending:
            job.cancel.set()
        if self.timer:
            GLib.source_remove(self.timer)
        self.timer = None
        if self.popup:
            self.popup.destroy()

    def tick(self):
        if not self.pending or self.app.closed:
            self.timer = None
            return False
        self.update()
        return True

    def update(self):
        if self.app.closed:
            return
        now = time.monotonic()
        active = [j for j in self.pending if j.t0]
        pct, rate, _ = transfer_metrics(j.sample(now) for j in active)
        speed = format_size(rate) + "/с" if rate else ""
        header = f"Активно: {len(active)} · В очереди: {len(self.pending) - len(active)}"
        if speed:
            header += " · " + speed
        self.show_corner()
        if self.paused:
            header += f" · Прервано: {len(self.paused)}"
        if self.pending:
            value = "…" if pct is None else f"{pct}%"
            self.caption.set_text(f"↓  {value}   {speed}".rstrip())
            self.line.set_fraction((pct or 0) / 100)
            self.badge.set_tooltip_text(header)
            self.badge.show()
        elif self.paused and self.folded:
            self.caption.set_text(f"Прервано: {len(self.paused)}")
            self.line.set_fraction(0)
            self.badge.set_tooltip_text("Показать передачи")
            self.badge.show()
        else:
            self.badge.hide()
        if not self.popup or self.listbox is None:
            return
        self.summary.set_text(header)
        layout = (tuple(self.pending), tuple(self.paused), tuple(map(id, self.history)))
        if layout != self.layout:
            self.layout = layout
            self.rows = {}
            for w in self.listbox.get_children():
                w.destroy()
            if not self.pending and not self.history and not self.paused:
                pack(self.listbox, label("Передач пока нет"))
            for j in self.paused:
                self.paused_row(j)
            for j in self.pending:
                row = pack(self.listbox, Gtk.Box(spacing=6))
                col = pack(row, Gtk.Box(orientation=Gtk.Orientation.VERTICAL), True)
                title = pack(col, label(j.caption))
                title.set_tooltip_text(" → ".join(j.route))
                detail = pack(col, style(label(), "muted"))
                stop = pack(row, button("×", lambda x=j: self.stop(x), "Отменить передачу"))
                self.rows[j] = (detail, stop)
            for index, (status, name, amount, route) in enumerate(self.history):
                col = pack(self.listbox, Gtk.Box(orientation=Gtk.Orientation.VERTICAL))
                row = pack(col, Gtk.Box(spacing=6))
                pack(row, label(name), True).set_tooltip_text(name)
                line = pack(col, Gtk.Box(spacing=5))
                for side, endpoint in enumerate(route):
                    if side:
                        pack(line, Gtk.Label(label="→"))
                    part = pack(line, style(label(endpoint), "muted"), True)
                    part.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
                    part.set_tooltip_text("\n→ ".join(route))
                result = status + " · " + amount
                pack(row, style(label(result, 19), "muted")).set_tooltip_text(result)
                remove = pack(row, button("×", lambda i=index: self.forget(i), "Убрать из истории"))
                if index == 0:
                    self.remove_last = remove
            self.listbox.show_all()
        for job, (detail, stop) in self.rows.items():
            detail.set_text(job.detail(now))
            stop.set_sensitive(not job.cancel.is_set())

    def forget(self, index):
        del self.history[index]
        self.update()

    def closed_popup(self, *_):
        self.popup = None
        self.layout = None
        self.rows = {}
        self.listbox = None
        self.remove_last = None

    def show(self):
        if self.popup:
            self.popup.present()
            return
        self.popup = Gtk.Window(
            title="Передачи", transient_for=self.app.window, destroy_with_parent=True
        )
        self.popup.set_default_size(390, 240)
        self.popup.connect("destroy", self.closed_popup)
        self.layout = None
        scroll = Gtk.ScrolledWindow()
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.popup.add(content)
        head = pack(content, Gtk.Box(spacing=6, margin=6))
        self.summary = pack(head, style(label(), "muted"), True)
        self.collapse = pack(head, button("Свернуть", self.popup.destroy))
        self.compare_toggle = pack(
            content, Gtk.CheckButton(label="Сравнивать файлы по центру", margin=6)
        )
        self.compare_toggle.set_active(self.compare)
        self.compare_toggle.set_tooltip_text(
            "Показывать размеры и даты при совпадении имён в новых передачах"
        )
        self.compare_toggle.connect("toggled", self.toggle_compare)
        pack(content, scroll, True)
        self.listbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=10)
        scroll.add(self.listbox)
        self.update()
        self.popup.show_all()


class FileRows:
    rows: list
    tree: Any

    def selection(self):
        from vp_sftp import Selection

        return Selection(self.rows[i] for i in self.marks.indices(self.index()))

    def status(self):
        raise NotImplementedError

    def make_tree(self):
        self.model = Gtk.ListStore(str, str, str, str)
        self.tree = Gtk.TreeView(model=self.model, headers_visible=False)
        self.tree.connect("button-press-event", self.click)
        self.tree.set_enable_search(False)
        self.tree.set_fixed_height_mode(True)
        for index, width in enumerate((24, 20, 60, 78)):
            cell = Gtk.CellRendererText()
            if index in (0, 1):
                cell.set_property("foreground", "#5cdeb2")
            if index == 2:
                cell.set_property("ellipsize", Pango.EllipsizeMode.MIDDLE)
            if index == 3:
                cell.set_property("xalign", 1.0)
                cell.set_property("foreground", "#98abc0")
            col = Gtk.TreeViewColumn("", cell, text=index)
            col.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
            col.set_fixed_width(width)
            col.set_expand(index == 2)
            self.tree.append_column(col)

    def select_all(self, clear=False):
        before = self.marks.rows
        self.marks.select_all(clear)
        self.show_marks(before)

    def show_marks(self, before):
        for i in before ^ self.marks.rows:
            self.model[i][0] = "✓" if i in self.marks.rows else ""
        self.status()

    def click(self, tree, event):
        if event.button != 1 or event.type != Gdk.EventType.BUTTON_PRESS:
            return False
        found = tree.get_path_at_pos(int(event.x), int(event.y))
        if not found:
            return False
        i = found[0].get_indices()[0]
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if event.state & Gdk.ModifierType.SHIFT_MASK:
            before = self.marks.rows
            self.marks.select_range(i, self.index(), ctrl)
            self.tree.grab_focus()
            self.cursor(i)
            self.show_marks(before)
            return True
        if ctrl or found[1] == tree.get_column(0):
            self.tree.grab_focus()
            self.toggle(i)
            return True
        self.marks.anchor = i
        return False

    def fill_rows(self):
        self.marks = MarkSet(len(self.rows))
        self.model.clear()
        for name, folder, size in self.rows:
            self.model.append(
                ["", "▸" if folder else "", name, "" if folder else format_size(size)]
            )

    def index(self):
        path = self.tree.get_cursor()[0]
        return path.get_indices()[0] if path else -1

    def cursor(self, i):
        if self.rows:
            idx = Gtk.TreePath.new_from_indices([max(0, min(i, len(self.rows) - 1))])
            self.tree.set_cursor(idx, None, False)
            self.tree.scroll_to_cell(idx, None, False, 0, 0)

    def toggle(self, i):
        if 0 <= i < len(self.rows):
            dest = self.marks.toggle(i)
            self.model[i][0] = "✓" if i in self.marks.rows else ""
            self.cursor(dest)
            self.status()


def notice(app, text):
    if app.note:
        app.note.destroy()
    box = app.note = style(Gtk.Box(), "files")
    box.set_halign(Gtk.Align.CENTER)
    box.set_valign(Gtk.Align.END)
    box.set_margin_bottom(12)
    width = max(15, min(len(text) + 2, 55, app.overlay.get_allocated_width() // 10))
    pack(box, label(text, width), True)
    app.overlay.add_overlay(box)
    app.overlay.set_overlay_pass_through(box, True)
    box.show_all()

    def hide():
        if app.note is box:
            app.note = None
            box.destroy()
        return False

    GLib.timeout_add(2300, hide)


class QuickPick(FileRows):
    """Transient file choice, bound to one foreground session and directory."""

    def __init__(self, pane, hint, name):
        from vp_sftp import entries, selected_entry

        self.pane, self.app, self.hint = pane, pane.app, hint
        self.app.quick = self
        self.socket, argv = pane.socket, pane.remote
        self.cancel = threading.Event()
        self.tree: Any = None
        self.box = None
        self.single = name is not None
        if self.single:
            self.app.clip = None
        GLib.timeout_add(350, self.pending)
        worker(
            lambda: selected_entry(argv, hint, name, self.cancel)
            if self.single
            else entries(argv, hint, self.cancel),
            self.loaded,
        )

    def valid(self):
        return (
            not self.app.closed
            and self.app.quick is self
            and self.app.ws.focus is self.pane
            and not self.app.editor
            and not self.app.manager
            and self.pane.ready()
            and self.pane.socket == self.socket
            and self.pane.terminal_directory() == self.hint
        )

    def pending(self):
        if self.app.quick is self and self.tree is None:
            notice(self.app, "Проверяем папку…  Esc — отмена")
        return False

    def loaded(self, result, error):
        if not self.valid():
            self.close(False)
            return False
        if error or not result or not result[1]:
            self.close()
            notice(
                self.app,
                "Выделите точное имя без кавычек или снимите выделение для списка"
                if self.single
                else "Не удалось прочитать папку"
                if error
                else "Нет доступных файлов и папок",
            )
            return False
        self.path, self.rows = result
        if self.single:
            self.accept(self.rows)
            return False
        box = self.box = style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4), "files")
        box.set_halign(Gtk.Align.CENTER)
        box.set_valign(Gtk.Align.START)
        box.set_margin_top(8)
        top = pack(box, Gtk.Box(spacing=4))
        self.info = pack(top, label(), True)
        self.info.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        pack(top, button("×", self.close, "Esc", 22))
        scroll = pack(box, Gtk.ScrolledWindow(), True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_overlay_scrolling(False)
        scroll.set_size_request(
            max(210, min(474, self.app.overlay.get_allocated_width() - 36)),
            max(
                48, min(200, len(self.rows) * 29 + 4, self.app.overlay.get_allocated_height() - 105)
            ),
        )
        self.make_tree()
        self.fill_rows()
        self.tree.connect("row-activated", lambda *_: self.choose())
        scroll.add(self.tree)
        pack(
            box,
            style(label("Ins / Пробел — отметить    Enter — копировать    Esc — закрыть"), "small"),
        )
        self.status()
        self.app.overlay.add_overlay(box)
        box.show_all()
        self.cursor(0)
        self.tree.grab_focus()

    def status(self):
        prefix = f"✓ {len(self.marks.rows)}" if self.marks.rows else "Копировать"
        self.info.set_text(f"{prefix}  ·  {location(self.pane)}  ·  {self.path}")

    def key(self, key):
        if key == "Escape":
            self.close()
        elif self.tree is None:
            return False
        elif key in ("Return", "KP_Enter"):
            self.choose()
        elif key in ("Insert", "KP_Insert", "space"):
            self.toggle(self.index())
        else:
            return key == "Tab"
        return True

    def choose(self):
        self.accept(self.selection())

    def accept(self, names):
        if names and self.valid():
            self.app.clip = (self.pane, self.path, names)
            desc = names[0] if len(names) == 1 else str(len(names)) + " объектов"
            notice(self.app, self.app.keys.hint("В буфере: " + desc, "quick_paste"))
        self.close()

    def close(self, focus=True):
        if self.app.quick is not self:
            return
        self.app.quick = None
        self.cancel.set()
        if self.box:
            self.box.destroy()
        if focus and not self.app.closed and self.pane.live and self.app.ws.focus is self.pane:
            self.pane.term.grab_focus()


def quick_files(pane, copy):
    app = pane.app
    if not pane.sync_files():
        if copy:
            app.clip = None
        notice(app, "Нет доступного сеанса файлов")
        return
    if not copy:
        source = app.clip
        if not source or (source[0] and not source[0].ready()):
            notice(app, "В файловом буфере нет доступных файлов")
            return
        # Terminal shortcuts always use the terminal, never a pinned panel path.
        transfer_here(pane, source, None, terminal_only=True)
        return
    hint = pane.terminal_directory()
    if not hint or not safe(hint):
        app.clip = None
        notice(app, app.keys.hint("Путь не распознан. Откройте файлы", "files"))
        return
    name = None
    if pane.term.get_has_selection():
        from vp_gtk import Vte

        getter = getattr(pane.term, "get_text_selected", None)
        if getter:
            name = getter(Vte.Format.TEXT) or ""
    QuickPick(pane, hint, name)


class FilePanel(FileRows):
    edit_menu = None
    listed_pin = None

    def edit_pin(self):
        if self.pane and self.pane.remote and self.pane.ready():
            from vp_sessions import identity

            try:
                return self.pane.socket, identity(self.pane.socket)
            except (OSError, ValueError):
                pass
        return None

    def edit_target(self, i):
        if (self.path and self.listed_pin and self.usable() and self.listed_pin == self.edit_pin()
                and self.address.get_text() == self.path and 0 <= i < len(self.rows)):
            name, folder, _ = self.rows[i]
            if not folder and safe(name):
                return self.listed_pin, posixpath.join(self.path, name)
        return None

    def edit_file(self, i, expected=None):
        if blocked(self.app, self.pane):
            return
        target = self.edit_target(i)
        if not target or (expected and target != expected):
            notice(self.app, "Выберите обычный файл в действующем сеансе SFTP")
            return
        if self.app.file_editor:
            self.app.file_editor.window.present()
            return
        from vp_edit_ui import Editor

        Editor(self, location(self.pane), *target)

    def edit_popup(self, tree, event):
        if event.button != 3 or event.type != Gdk.EventType.BUTTON_PRESS:
            return False
        found = tree.get_path_at_pos(int(event.x), int(event.y))
        if not found:
            return False
        i = found[0].get_indices()[0]
        target = self.edit_target(i)
        if not target:
            return False
        tree.grab_focus()
        self.cursor(i)
        menu = self.edit_menu = Gtk.Menu()
        item = Gtk.MenuItem(label="Редактировать")
        item.set_tooltip_text("F4")
        epoch = self.app.ws.lock_epoch

        def edit(_):
            if self.app.ws.lock_epoch == epoch:
                self.edit_file(i, target)

        item.connect("activate", edit)
        menu.append(item)
        menu.show_all()
        menu.popup_at_pointer(event)
        return True

    def __init__(self, pane):
        self.pane = pane
        self.app = pane.app
        self.follow_timer = None
        self.follow_until = 0
        self.listed_at = None
        self.box = style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3), "files")
        self.path = None
        self.rows = []
        self.marks = MarkSet(0)
        self.cancel = None
        self.loading = False
        top = pack(self.box, Gtk.Box(spacing=2))
        pack(top, button("↑", self.up, "На уровень выше"))
        pack(top, button("⌂", self.home, "Домой"))
        self.address = pack(top, Gtk.Entry(), True)
        self.address.set_width_chars(4)
        self.address.connect("activate", lambda x: self.open(x.get_text()))
        pack(top, button("↻", self.refresh, "Обновить · F5"))
        pack(
            top,
            button(
                "Две панели", self.app.toggle_compact, self.app.keys.hint("Развернуть", "compact")
            ),
        )
        pack(top, button("⇧", lambda: choose_upload(pane), "Выбрать файлы на ПК"))
        pack(top, button("⇩", self.download, "В папку на ПК"))
        pack(top, button("×", self.close, "Закрыть · Esc"))
        scroll = pack(self.box, Gtk.ScrolledWindow(), True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroll = scroll
        self.resize()
        self.make_tree()
        self.tree.connect("row-activated", lambda w, p, c: self.enter(p.get_indices()[0]))
        self.tree.connect("focus-in-event", pane.focused)
        self.address.connect("focus-in-event", pane.focused)
        scroll.add(self.tree)
        footer = pack(self.box, Gtk.Box(spacing=6))
        self.info = pack(footer, style(label(""), "small"), True)
        pack(footer, button("Копировать", self.copy, "Ctrl+C"))
        pack(footer, button("Вставить", self.paste, "Ctrl+V"))
        self.enable_drag()

    def enable_drag(self):
        self.tree.connect("button-press-event", self.edit_popup)
        targets = [internal_target()]
        self.direct_save = None
        if self.pane and self.pane.remote:
            self.direct_save = vp_export.DirectSave.for_widget(self.tree)
            if self.direct_save:
                targets.append(Gtk.TargetEntry.new(vp_export.XDS, Gtk.TargetFlags.OTHER_APP, 3))
        self.tree.enable_model_drag_source(
            Gdk.ModifierType.BUTTON1_MASK, targets, Gdk.DragAction.COPY
        )
        self.tree.connect("drag-begin", self.drag_begin)
        self.tree.connect("drag-data-get", self.drag_get)
        self.tree.connect("drag-failed", self.drag_failed)
        self.tree.connect("drag-end", self.drag_end)
        attach_drop(self.tree, self.pane, side=self)

    def resize(self):
        pair = self.pane.app.boxes[self.app.ws.owner(self.pane)]
        small = (
            len(self.app.ws.owner(self.pane).panes) > 1
            and pair.get_orientation() == Gtk.Orientation.VERTICAL
        )
        self.scroll.set_size_request(-1, 74 if small else 145)

    def navigation(self):
        # Short, local-only observation after a user gesture in this terminal.
        # No permanent polling or server commands; at most one new listing.
        if self.follow_timer is not None:
            GLib.source_remove(self.follow_timer)
        if self.listed_at is None:
            self.listed_at = self.pane.terminal_directory()
        self.follow_until = time.monotonic() + 2.5
        self.follow_timer = GLib.timeout_add(180, self.follow)

    def follow(self):
        p = self.pane
        if self.loading and time.monotonic() < self.follow_until:
            return True
        if (
            p.panel is self
            and p.live
            and p.term.is_focus()
            and p.term.get_mapped()
            and not self.app.closed
            and not self.app.manager
            and not self.app.editor
            and not self.marks.rows
            and not self.app.drag
            and self.path
            and not self.loading
            and self.address.get_text() == self.path
            and p.ready()
        ):
            hint = p.terminal_directory()
            if hint and hint != self.listed_at:
                self.follow_timer = None
                self.open(hint, hint=hint, follow=True)
                return False
            if time.monotonic() < self.follow_until:
                return True
        self.follow_timer = None
        return False

    def close(self):
        if self.follow_timer is not None:
            GLib.source_remove(self.follow_timer)
            self.follow_timer = None
        if self.cancel:
            self.cancel.set()
        if self.pane.panel is self:
            self.pane.panel = None
            self.box.destroy()
            if self.pane.live and self.app.ws.focus is self.pane:
                self.pane.term.grab_focus()

    def valid(self):
        return self.pane.panel is self and self.pane.ready()

    def usable(self):
        return bool(self.path and not self.loading and self.valid())

    def open(self, path, *, hint=None, follow=False):
        if not self.valid() or not safe(path):
            return
        argv = self.pane.remote if self.pane else None
        relative_home = argv and hint == path and (path == "~" or path.startswith("~/"))
        if path != "." and not path.startswith("/") and not relative_home:
            if not self.path:
                return
            path = posixpath.normpath(posixpath.join(self.path, path))
        if self.cancel:
            self.cancel.set()
        observed = hint or (self.pane.terminal_directory() if self.pane else None)
        pin = self.edit_pin()
        compact = isinstance(self, CompactSide)
        if compact and self.pair.active is self:
            self.pair.clear()
        flag = self.cancel = threading.Event()
        self.loading = True
        self.address.set_text(path)
        if compact:
            self.address.set_icon_from_icon_name(
                Gtk.EntryIconPosition.SECONDARY, "content-loading-symbolic"
            )
            self.status()
        else:
            self.info.set_text(location(self.pane) + " · …")
        self.tree.set_sensitive(False)

        def loaded(result, error):
            if flag.is_set() or self.app.closed or not self.valid():
                return False
            self.loading = False
            self.tree.set_sensitive(True)
            if compact:
                self.address.set_icon_from_icon_name(Gtk.EntryIconPosition.SECONDARY, None)
            if follow and (not self.pane.ready() or self.pane.terminal_directory() != observed):
                self.address.set_text(self.path)
                self.status()
                return False
            if error or not result or not safe(result[0]) or not result[0].startswith("/"):
                text = error or "Некорректный путь"
                if compact:
                    notice(self.app, text[:160])
                    self.address.set_tooltip_text(text[:500])
                else:
                    self.info.set_text(text[:160])
                    self.info.set_tooltip_text(text[:500])
                self.address.set_text(self.path or path)
                return False
            self.path, self.rows = result
            self.listed_pin = pin
            # A mux can be ready before the login prompt appears. An explicit
            # panel choice then still wins over a late first prompt.
            self.listed_at = observed or ("~" if argv and path == "." else None)
            self.fill_rows()
            self.address.set_text(self.path)
            self.status()
            if self.rows:
                self.cursor(0)
            if compact:
                self.address.set_tooltip_text(self.path)
                self.tree.get_selection().unselect_all()
                if self.address.is_focus() and not self.app.manager and not self.app.editor:
                    self.tree.grab_focus()
            elif not follow and self.app.ws.focus is self.pane:
                self.tree.grab_focus()
            return False

        def listing():
            import vp_sftp as backend

            return backend.entries(argv, path, flag)

        worker(listing, loaded)

    def status(self):
        note = f" · ✓ {len(self.marks.rows)}" if self.marks.rows else ""
        self.info.set_text(f"{location(self.pane)} · {len(self.rows)}{note}")
        self.info.set_tooltip_text(
            "F4 — редактировать по SFTP · Ctrl+A — всё · Ctrl+Shift+A — снять · Shift+щелчок — диапазон · Insert — отметить"
        )

    def home(self):
        self.open("." if self.pane.remote else str(Path.home()))

    def up(self):
        if self.path:
            self.open(posixpath.dirname(self.path) or "/")

    def refresh(self):
        self.open(self.path or ("." if self.pane.remote else self.pane.cwd()))

    def enter(self, i):
        if self.path and not self.loading and 0 <= i < len(self.rows) and self.rows[i][1]:
            self.open(posixpath.join(self.path, self.rows[i][0]))

    def chosen(self):
        return list(self.selection())

    def selection(self):
        if self.loading or not self.path:
            return ()
        return super().selection()

    def key(self, key, ctrl, shift, alt):
        if shift or alt:
            return False
        if ctrl:
            if key.lower() == "c":
                self.copy()
            elif key.lower() == "v":
                self.paste()
            elif key.lower() == "l":
                self.address.grab_focus()
            else:
                return False
        elif key == "Escape":
            self.close()
        elif key in ("Insert", "KP_Insert", "space"):
            self.toggle(self.index())
        elif key in ("Up", "Down"):
            self.cursor(self.index() + (-1 if key == "Up" else 1))
        elif key in ("Return", "KP_Enter"):
            self.enter(self.index())
        elif key == "BackSpace":
            self.up()
        elif key == "F4" and self.pane and self.pane.remote:
            self.edit_file(self.index())
        elif key == "F5":
            self.refresh()
        elif key == "Tab":
            self.pane.term.grab_focus()
        else:
            return False
        return True

    def copy(self):
        names = self.selection()
        if names:
            self.app.clip = (self.pane, self.path, names)
            self.info.set_text(f"В буфере: {len(names)}")

    def paste(self):
        if self.app.clip and self.path and not self.loading:
            self.app.transfers.submit(*self.app.clip, self.pane, self.path)
        else:
            self.info.set_text("Сначала Ctrl+C в списке файлов")

    def download(self):
        if blocked(self.app, self.pane):
            return
        epoch = self.app.ws.lock_epoch
        names = self.selection()
        if not names:
            return
        start = self.path
        token = self.pane.socket
        paths = chooser(self.app.window, True)
        if blocked(self.app, self.pane, epoch=epoch):
            return
        if paths and self.pane.panel is self and self.pane.socket == token and self.pane.ready():
            self.app.transfers.submit(self.pane, start, names, None, paths[0])

    def export_guard(self):
        pane, listing, epoch = self.pane, self.cancel, self.app.ws.lock_epoch
        if not pane or not pane.remote or not self.listed_pin:
            return None
        argv = pane.remote
        try:
            route, pin = _binding(pane)
        except (OSError, ValueError):
            return None
        if not route or pin != self.listed_pin:
            return None

        def valid(source, start, job=None):
            if (source is not pane or pane.remote is not argv or self.pane is not pane
                    or blocked(self.app, pane, epoch=epoch) or not self.usable()
                    or self.cancel is not listing or self.path != start
                    or self.address.get_text() != start or self.listed_pin != pin):
                return False
            if job is not None:
                return (job.keys[0], job.pins[0]) == (route, pin)
            try:
                return _binding(pane) == (route, pin)
            except (OSError, ValueError):
                return False

        return valid

    def drag_begin(self, widget, context):
        self.app.drag = None
        self.drag_context = context
        self.export = self.export_dest = None
        self.external_drop = False
        if blocked(self.app, self.pane):
            return
        names = self.selection()
        if names and self.usable():
            self.app.drag = (
                self.pane,
                self.path,
                names,
                self.pane.socket if self.pane else None,
                os.urandom(16),
            )
            if self.direct_save and (guard := self.export_guard()):
                self.direct_save.begin(context)
                self.export = guard
                context.connect("drop-performed", self.dropped)

    def dropped(self, context, ts):
        if self.drag_context == context:
            window = context.get_dest_window()
            self.external_drop = bool(window and window.get_window_type() == Gdk.WindowType.FOREIGN
                                      and context.get_selected_action() == Gdk.DragAction.COPY)

    def drag_get(self, widget, context, data, info, ts):
        widget.stop_emission_by_name("drag-data-get")
        drag = self.app.drag
        if self.drag_context != context:
            return
        if info == 3 and data.get_target().name() == vp_export.XDS:
            # No direct write to the proposed leaf; never invite a fallback
            # stream. Finish the gesture before displaying the queue's review.
            data.set(data.get_target(), 8, b"E")
            if self.export_dest is not None:
                self.export_dest = False
            elif self.direct_save and self.export and self.external_drop and drag:
                try:
                    self.export_dest = self.direct_save.read()
                except (ValueError, OSError):
                    self.export_dest = False
            return
        if (
            info == 1 and data.get_target().name() == "application/x-vulporyn-files"
            and (not self.direct_save or (context.get_dest_window()
                 and context.get_dest_window().get_window_type() != Gdk.WindowType.FOREIGN))
            and drag
            and drag[0] is self.pane
            and self.usable()
            and (not self.pane or self.pane.socket == drag[3])
        ):
            self.export_dest = False  # Internal request always wins.
            data.set(data.get_target(), 8, drag[4])

    def drag_failed(self, widget, context, reason):
        if self.drag_context == context:
            self.export_dest = False
        return False

    def drag_end(self, widget, context):
        if self.drag_context != context:
            return
        drag, guard, dest = self.app.drag, self.export, self.export_dest
        self.drag_context = self.export = self.export_dest = None
        self.app.drag = None
        if guard and self.direct_save:
            self.direct_save.clear()
            if drag and dest:
                def review():
                    self.app.transfers.submit(*drag[:3], None, dest, export=guard)
                    return False

                GLib.idle_add(review)


class CompactFiles:
    """Window-wide drawer. Neither side owns or starts an SSH master."""

    def __init__(self, app, pane, path, restored=None):
        self.app = app
        app.compact = self
        self.sides = [None, None]
        self.active = None
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.columns = pack(self.box, Gtk.Box(homogeneous=True, spacing=1), True)
        self.action = pack(self.box, style(Gtk.Box(spacing=8), "files"))
        self.count = pack(self.action, style(Gtk.Label(), "jade"))
        self.route = pack(self.action, style(label(), "small"), True)
        self.copy_button = pack(self.action, style(button("Копировать", self.copy), "jade"))
        pack(self.action, button("×", self.clear, "Снять выделение"))
        self.action.show_all()
        self.action.set_no_show_all(True)
        self.action.hide()
        app.workspace.pack1(self.box, False, False)
        app.workspace.set_position(max(150, min(310, app.overlay.get_allocated_height() // 3)))
        self.box.show_all()
        self.local = pane.cwd() if not pane.remote else str(Path.home())
        if restored:
            for i, (node, folder) in enumerate(restored):
                self.bind(i, node, folder)
                if not self.sides[i]:
                    self.app.compact = None
                    for side in self.sides:
                        if side:
                            side.dispose()
                    self.box.destroy()
                    return
        else:
            self.bind(0, None, self.local)
            self.bind(1, pane if pane.remote else None, path or pane.terminal_directory())
        self.sides[1].address.grab_focus()
        self.guard = GLib.timeout_add(450, self.check)

    def uses(self, pane):
        return any(s and s.pane is pane for s in self.sides)

    def check(self):
        if any(not s.valid() for s in self.sides):
            self.guard = None
            self.close()
            if not self.app.closed:
                notice(self.app, "Сеанс файлов завершён. Панели закрыты.")
            return False
        return True

    def bind(self, i, pane, path=None):
        if self.app.compact is not self:
            return
        if pane and (not pane.ready() or not pane.remote):
            notice(self.app, "Сеанс SSH больше не доступен")
            return
        old = self.sides[i]
        if old:
            if self.active is old:
                self.clear()
            old.dispose()
        side = self.sides[i] = CompactSide(self, i, pane)
        pack(self.columns, side.box, True)
        self.columns.reorder_child(side.box, i)
        side.box.show_all()
        hint = path or (pane.terminal_directory() if pane else self.local)
        side.open(hint or ".", hint=hint)
        if old:
            side.address.grab_focus()

    def clear(self):
        prev, self.active = self.active, None
        if prev:
            prev.select_all(clear=True)
            prev.tree.get_selection().unselect_all()
        self.action.hide()

    def choose(self, side):
        if self.active is not side:
            self.clear()
            self.active = side
        self.update()

    def update(self):
        src = self.active
        if not src or not all(self.sides):
            self.action.hide()
            return
        dst = self.sides[1 - src.index_side]
        names = src.chosen()
        self.action.set_visible(bool(names))
        if not names:
            return
        self.count.set_text(f"Выбрано: {len(names)}")
        route = (
            f"Из: {location(src.pane)} · {src.path}     В: {location(dst.pane)} · {dst.path or '…'}"
        )
        self.route.set_text(route)
        self.route.set_tooltip_text(route)
        self.copy_button.set_label("Копировать влево" if src.index_side else "Копировать вправо")
        self.copy_button.set_sensitive(
            src.usable() and dst.usable() and not (src.pane is dst.pane and src.path == dst.path)
        )

    def copy(self):
        src = self.active
        if src:
            dst = self.sides[1 - src.index_side]
            if src.usable() and dst.usable() and self.copy_button.get_sensitive():
                dst.receive((src.pane, src.path, src.selection()), dst.path)

    def refresh(self, job):
        for side in self.sides:
            target = job.target if job.dst_argv else None
            if side.pane is target and side.path == job.dest and side.usable():
                side.open(job.dest)

    def keyboard(self, focus, key, ctrl, shift, alt):
        if key == "Escape" and not (ctrl or alt or shift):
            self.close()
            return True
        for i, s in enumerate(self.sides):
            if focus == s.tree:
                if ctrl and not alt and key.lower() == "a":
                    s.select_all(clear=shift)
                    if shift:
                        self.clear()
                    else:
                        self.choose(s)
                    return True
                if not ctrl and not alt and key in ("Tab", "ISO_Left_Tab"):
                    self.sides[1 - i].tree.grab_focus()
                    return True
                if s.key(key, ctrl, shift, alt):
                    if key in ("Insert", "KP_Insert", "space") and not s.marks.rows:
                        self.clear()
                        s.tree.get_selection().unselect_all()
                    elif key in ("Up", "Down", "Insert", "KP_Insert", "space") and not s.loading:
                        self.choose(s)
                    return True
        return False

    def close(self):
        if self.app.compact is not self:
            return
        self.app.compact = None
        if self.guard:
            GLib.source_remove(self.guard)
        for side in self.sides:
            side.dispose()
        self.box.destroy()
        p = self.app.ws.focus
        if (p and p.live and not self.app.closed and not self.app.manager
                and not self.app.editor and not self.app.spaces):
            p.term.grab_focus()


class CompactSide(FilePanel):
    def __init__(self, pair, i, pane):
        self.pair, self.index_side, self.pane = pair, i, pane
        self.app = pair.app
        self.binding = pane.socket if pane else None
        self.box = style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2), "files")
        self.path = self.cancel = self.listed_at = None
        self.rows = []
        self.marks = MarkSet(0)
        self.loading = False
        top = pack(self.box, Gtk.Box(spacing=2))
        self.host = pack(top, button("", self.servers, location(pane)))
        caption = self.host.get_child()
        caption.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        caption.set_max_width_chars(23)
        caption.set_text(location(pane) + "  ⌄")
        style(self.host, "server" if pane else "local")
        pack(top, button("..", self.up, "На уровень выше · Backspace"))
        self.address = pack(top, Gtk.Entry(), True)
        self.address.set_width_chars(4)
        self.address.connect("activate", lambda e: self.open(e.get_text()))
        self.address.connect("changed", lambda e: self.pair.update())
        pack(top, button("↻", self.refresh, "Обновить · F5"))
        if i:
            pack(top, button("×", pair.close, "Скрыть панели · Esc"))
        self.scroll = pack(self.box, Gtk.ScrolledWindow(), True)
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroll.set_size_request(-1, 60)
        self.make_tree()
        self.tree.connect("row-activated", lambda w, p, c: self.enter(p.get_indices()[0]))
        self.scroll.add(self.tree)
        self.enable_drag()
        self.menu = None

    def servers(self):
        if not self.valid():
            return
        options = [("Этот ПК", lambda: self.pair.bind(self.index_side, None))]
        for page in self.app.ws.pages:
            for p in page.panes:
                if p.live and not p.ended and p.sync_files() and p.remote:
                    token = p.socket

                    def switch(node=p, binding=token):
                        if self.valid() and node.socket == binding:
                            self.pair.bind(self.index_side, node)

                    options.append((location(p), switch))
        if self.valid():
            if self.menu:
                self.menu.destroy()
            self.menu = Gtk.Menu()
            for title, callback in options:
                item = Gtk.MenuItem.new_with_label(title)
                item.connect("activate", lambda w, fn=callback: fn())
                self.menu.append(item)
            self.menu.show_all()
            self.menu.popup_at_widget(
                self.host, Gdk.Gravity.SOUTH_WEST, Gdk.Gravity.NORTH_WEST, Gtk.get_current_event()
            )

    def valid(self):
        return (
            self.app.compact is self.pair
            and self.pair.sides[self.index_side] is self
            and (not self.pane or (self.pane.socket == self.binding and self.pane.ready()))
        )

    def usable(self):
        return bool(
            self.path and not self.loading and self.address.get_text() == self.path and self.valid()
        )

    def dispose(self):
        if self.cancel:
            self.cancel.set()
        if self.menu:
            self.menu.destroy()
        self.box.destroy()

    def click(self, tree, event):
        if event.button != 1 or event.type != Gdk.EventType.BUTTON_PRESS:
            return False
        found = tree.get_path_at_pos(int(event.x), int(event.y))
        if not found:
            self.pair.clear()
            return False
        j = found[0].get_indices()[0]
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(event.state & Gdk.ModifierType.SHIFT_MASK)
        if not shift and (ctrl or found[1] == tree.get_column(0)):
            # Include a plain first click, but never turn the cursor after
            # deselecting the last item into an implicit copy selection.
            before = self.marks.rows.copy()
            if self.pair.active is self and not before and self.index() >= 0:
                self.marks.rows.add(self.index())
            self.marks.toggle(j)
            self.tree.grab_focus()
            self.cursor(j)
            self.show_marks(before)
            if self.marks.rows:
                self.pair.choose(self)
            else:
                self.pair.clear()
                self.tree.get_selection().unselect_all()
            return True
        if not shift:
            if j not in self.marks.rows:
                self.select_all(clear=True)
            self.cursor(j)
        result = super().click(tree, event)
        self.pair.choose(self)
        return result

    def selection(self):
        if self.pair.active is not self:
            return ()
        return super().selection()

    def status(self):
        self.pair.update()

    def refresh(self):
        self.open(self.path or ("." if self.pane else self.pair.local))

    def copy(self):
        self.app.clip = None
        names = self.selection() if self.usable() else ()
        if names:
            self.app.clip = (self.pane, self.path, names)
            notice(self.app, f"В файловом буфере: {len(names)}")

    def paste(self):
        if self.app.clip:
            self.receive(self.app.clip, self.path)
        else:
            notice(self.app, "Сначала скопируйте файлы в списке")

    def receive(self, source, dest, source_dirs=None):
        if self.usable():
            self.app.transfers.submit(*source, self.pane, dest, source_dirs=source_dirs)
        else:
            notice(self.app, "Сначала откройте папку назначения")


def chooser(window, folder=False, *, upload=False, count=0):
    dialog = Gtk.FileChooserDialog(
        title="Папка на ПК" if folder else "Файлы на ПК",
        transient_for=window,
        action=Gtk.FileChooserAction.SELECT_FOLDER if folder else Gtk.FileChooserAction.OPEN,
    )
    dialog.add_button("Отмена", Gtk.ResponseType.CANCEL)
    if upload:
        if count:
            dialog.set_title(f"{dialog.get_title()} · Уже выбрано: {count}")
        dialog.add_button("Добавить ещё…", 1)
    dialog.add_button("Выбрать", Gtk.ResponseType.OK)
    dialog.set_select_multiple(upload or not folder)
    dialog.set_local_only(True)
    try:
        result = dialog.run()
        if upload:
            return dialog.get_filenames() if result in (1, Gtk.ResponseType.OK) else [], result == 1
        return dialog.get_filenames() if result == Gtk.ResponseType.OK else []
    finally:
        dialog.destroy()


def paste_files(pane):
    if blocked(pane.app, pane):
        return
    epoch = pane.app.ws.lock_epoch
    if not pane.sync_files():
        alert(pane.app.window, "Сеанс файлов недоступен. Дождитесь входа по SSH.")
        return
    token = pane.socket
    clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    try:
        data = clipboard.wait_for_contents(Gdk.Atom.intern("x-special/gnome-copied-files", False))
        if data and data.get_length() > 0:
            rows = data.get_data().decode("utf-8").rstrip("\0").splitlines()
            if not rows or rows[0] != "copy":
                alert(pane.app.window, "Используйте копирование, а не вырезание.")
                return
            paths = local_uris(rows[1:])
        else:
            paths = local_uris(clipboard.wait_for_uris() or [])
    except ValueError:
        paths = []
    if blocked(pane.app, pane, epoch=epoch):
        return
    if not paths:
        alert(pane.app.window, "Скопируйте локальные файлы или папки в файловом менеджере.")
    elif pane.ready() and pane.socket == token and pane.app.ws.focus is pane:
        send_paths(pane, paths)


def choose_upload(pane, folder=False):
    if blocked(pane.app, pane):
        return
    epoch = pane.app.ws.lock_epoch
    if not pane.sync_files():
        alert(pane.app.window, "Дождитесь подключения SSH или откройте сервер через меню SSH.")
        return
    binding = pane.socket
    files = {}
    while pane.socket == binding and pane.ready() and pane.app.ws.focus is pane:
        chosen, more = chooser(pane.app.window, folder, upload=True, count=len(files))
        if (
            not chosen
            or blocked(pane.app, pane, epoch=epoch)
            or pane.socket != binding
            or not pane.ready()
            or pane.app.ws.focus is not pane
        ):
            return
        files.update(dict.fromkeys(chosen))
        if not more:
            send_paths(pane, list(files))
            return


def send_paths(pane, paths, dest=None):
    if not paths or any(not safe(p) or not os.path.isabs(p) for p in paths):
        alert(pane.app.window, "Выберите локальные файлы или папки.")
        return
    parents = tuple(os.path.dirname(p) for p in paths)
    names = tuple(os.path.basename(p) for p in paths)
    if len(set(names)) != len(names):
        alert(
            pane.app.window,
            "В группе совпадают имена",
            "Отправьте одноимённые объекты по отдельности.",
        )
        return
    transfer_here(
        pane,
        (None, parents[0], names),
        dest,
        source_dirs=parents if len(set(parents)) > 1 else None,
    )


def transfer_here(pane, source, dest, *, terminal_only=False, source_dirs=None):
    if not pane.live or blocked(pane.app, pane, source[0]):
        return
    epoch = pane.app.ws.lock_epoch
    if not pane.sync_files():
        alert(
            pane.app.window, "Не удалось определить сеанс. Дождитесь входа или откройте меню SSH."
        )
        return
    origin = source[0]
    if origin and not origin.ready():
        return
    hint = None
    if not dest:
        hint = pane.terminal_directory()
    if not terminal_only and not dest and pane.panel:
        if pane.panel.loading or not pane.panel.path:
            alert(pane.app.window, "Сначала дождитесь загрузки каталога.")
            return
        if not hint or pane.panel.listed_at in (None, hint) or pane.panel.tree.is_focus():
            dest = pane.panel.path
    if not pane.remote:
        pane.app.transfers.submit(*source, pane, dest or pane.cwd(), source_dirs=source_dirs)
        return
    argv = pane.remote
    source_key = origin.socket if origin else None

    def review(path, error):
        if blocked(pane.app, pane, origin, epoch=epoch):
            return False
        if not pane.ready() or pane.remote is not argv:
            return False
        if origin and (origin.socket != source_key or not origin.ready()):
            return False
        if error:
            alert(pane.app.window, "Не удалось получить папку SFTP", error[:420])
        else:
            pane.app.transfers.submit(*source, pane, path, edit_path=True, source_dirs=source_dirs)
        return False

    if dest:
        review(dest, "")
    else:
        from vp_sftp import remote_home

        if hint:
            worker(lambda: remote_home(argv, threading.Event(), hint), review)
        else:
            review("", "")


def internal_target():
    return Gtk.TargetEntry.new("application/x-vulporyn-files", Gtk.TargetFlags.SAME_APP, 1)


def file_targets():
    return [internal_target(), Gtk.TargetEntry.new("text/uri-list", 0, 2)]


def attach_tab_hover(tab, app, page):
    # A tab is navigation only. Never request data or accept a drop on its title.
    tab.drag_dest_set(Gtk.DestDefaults(0), file_targets(), Gdk.DragAction.COPY)
    timer = None

    def clear(*_):
        nonlocal timer
        if timer is not None:
            GLib.source_remove(timer)
            timer = None
        style(tab, "hoverfiles", False)

    def switch():
        nonlocal timer
        timer = None
        style(tab, "hoverfiles", False)
        if not app.closed and tab.get_mapped() and page in app.ws.pages and app.ws.page is not page:
            app.ws.page = page
            app.activate()
        return False

    def motion(widget, context, x, y, ts):
        nonlocal timer
        Gdk.drag_status(context, Gdk.DragAction(0), ts)
        if (
            app.ws.page is not page
            and timer is None
            and widget.drag_dest_find_target(context, None)
        ):
            style(tab, "hoverfiles")
            timer = GLib.timeout_add(450, switch)
        return True

    def reject(widget, context, x, y, ts):
        clear()
        Gtk.drag_finish(context, False, False, ts)
        return True

    tab.connect("drag-motion", motion)
    tab.connect("drag-leave", clear)
    tab.connect("drag-drop", reject)
    tab.connect("destroy", clear)


def insert_paths(pane, paths):
    if blocked(pane.app, pane):
        return
    epoch = pane.app.ws.lock_epoch
    try:
        text = drop_path_text(paths)
    except ValueError as exc:
        alert(pane.app.window, str(exc))
        return
    token = pane.socket
    page = pane.app.ws.owner(pane)
    if pane.app.ws.page is not page or not page or not pane.ready():
        return
    pane.app.select(pane)
    pane.term.grab_focus()
    if not alert(
        pane.app.window,
        "Вставить локальный путь без Enter?",
        f"{location(pane)} · Только текст, без копирования файлов.\n{text}",
        True,
    ):
        return
    if (
        pane.ready()
        and pane.socket == token
        and pane.app.ws.focus is pane
        and pane.app.ws.page is page
        and not blocked(pane.app, pane, epoch=epoch)
    ):
        if pane.suggest:
            pane.suggest.reset()
        if hasattr(pane.term, "paste_text"):
            pane.term.paste_text(text)
        else:
            pane.term.feed_child(text.encode("utf-8"))


def attach_drop(widget, pane, *, side=None):
    terminal = side is None
    app = side.app if side else pane.app
    widget.drag_dest_set(
        Gtk.DestDefaults(0) if terminal else Gtk.DestDefaults.ALL,
        file_targets(),
        Gdk.DragAction.COPY,
    )
    pending = {}
    last_text = None

    def route(w, context):
        target = w.drag_dest_find_target(context, None)
        if not target:
            return None, False
        state = w.get_window().get_device_position(context.get_device())[-1]
        text = bool(state & Gdk.ModifierType.SHIFT_MASK) and target.name() == "text/uri-list"
        if not text and not context.get_actions() & Gdk.DragAction.COPY:
            return None, False
        return target, text

    def motion(w, context, x, y, ts):
        nonlocal last_text
        target, text = route(w, context)
        last_text = context if text else None
        Gdk.drag_status(context, Gdk.DragAction.COPY if target else Gdk.DragAction(0), ts)
        return True

    def drop(w, context, x, y, ts):
        # TreeView's default already requested the data. On the terminal latch the
        # gesture here, before the user releases Shift or the URI data arrives.
        if terminal:
            target, text = route(w, context)
            # Nemo offers MOVE only with Shift. If the key was released between
            # mouse-up and GTK dispatch, retain that gesture for this drop only.
            if not target and context == last_text:
                target = w.drag_dest_find_target(context, None)
                text = True
            if not target or blocked(app, pane) or not pane.sync_files():
                Gtk.drag_finish(context, False, False, ts)
                return True
            pending.clear()
            pending[context] = (text, pane.socket, app.ws.lock_epoch)
            w.drag_get_data(context, target, ts)
        return True

    if terminal:
        widget.connect("drag-motion", motion)
    widget.connect("drag-drop", drop)

    def receive(w, context, x, y, data, kind, ts):
        # Never let VTE paste a URI by default. Never request source deletion.
        w.stop_emission_by_name("drag-data-received")
        epoch = app.ws.lock_epoch
        text = False
        if terminal:
            saved = pending.pop(context, None)
            if not saved:
                return
            text, binding, epoch = saved
            if epoch != app.ws.lock_epoch:
                Gtk.drag_finish(context, False, False, ts)
                return
            Gtk.drag_finish(context, not text and data.get_length() > 0, False, ts)
            if not pane.ready() or pane.socket != binding:
                return
        if blocked(app, pane, epoch=epoch) or (side and not side.usable()):
            return
        if pane and not pane.sync_files():
            GLib.idle_add(
                alert, pane.app.window, "Сеанс файлов недоступен. Дождитесь входа по SSH."
            )
            return
        token = pane.socket if pane else None
        listing = side.cancel if side else None

        def deliver(fn, *args):
            if blocked(app, pane, epoch=epoch):
                return False
            if side and (not side.usable() or side.cancel is not listing):
                return False
            if not pane or (pane.socket == token and pane.ready()):
                fn(*args)
            return False

        dest = None
        panel = side
        if not terminal:
            if not panel or w is not panel.tree or panel.loading or not panel.path:
                return
            dest = panel.path
            row = w.get_dest_row_at_pos(x, y)
            if row:
                index = row[0].get_indices()[0]
                if not 0 <= index < len(panel.rows):
                    return
                name, folder, _ = panel.rows[index]
                if folder:
                    dest = posixpath.join(panel.path, name)
        if kind == 1:
            drag = app.drag
            if drag and data.get_data() == drag[4]:
                app.drag = None
                source = drag[:3]
                origin = source[0]
                source_token = drag[3]

                def deliver_internal():
                    if not origin or (origin.socket == source_token and origin.ready()):
                        if isinstance(side, CompactSide):
                            deliver(side.receive, source, dest)
                        else:
                            deliver(transfer_here, pane, source, dest)
                    return False

                GLib.idle_add(deliver_internal)
        elif kind == 2:
            try:
                paths = local_uris(data.get_uris() or [])
            except ValueError:
                return
            if paths and text:
                GLib.idle_add(deliver, insert_paths, pane, paths)
            elif paths:
                if isinstance(side, CompactSide):
                    dirs = tuple(os.path.dirname(p) for p in paths)
                    names = tuple(os.path.basename(p) for p in paths)
                    GLib.idle_add(
                        deliver,
                        side.receive,
                        (None, dirs[0], names),
                        dest,
                        dirs if len(set(dirs)) > 1 else None,
                    )
                else:
                    GLib.idle_add(deliver, send_paths, pane, paths, dest)

    widget.connect("drag-data-received", receive)
