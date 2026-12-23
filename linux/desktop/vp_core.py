"""Session identities and user actions. No GUI or network at import time."""

from __future__ import annotations

import ipaddress
import json
import math
import os
import re
import shlex
import stat
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

VERSION = "0.1.1"
if sys.platform == 'darwin':
    VERSION = '0.1.2-beta.1'
AUTH = {"auto": "Автоматически", "password": "Пароль", "key": "SSH-ключ", "agent": "SSH-агент"}


def transfer_metrics(samples):
    """Active jobs only: (acknowledged bytes, planned bytes, seconds since plan)."""
    size = done = 0
    rate = 0.0
    known = True
    for amount, total, elapsed in samples:
        if total is None:
            known = False
            continue
        size += total
        done += amount
        if elapsed > 0:
            rate += amount / max(0.1, elapsed)
    if not known or not size:
        return None, rate, None
    # Last write may still be awaiting verification and final rename.
    percent = min(99, 100 * done // size)
    eta = math.ceil((size - done) / rate) if rate and done < size else None
    return percent, rate, eta


@dataclass(eq=False)
class Page:
    panes: list
    current: Any
    axis: str = "horizontal"
    title: str = ""
    locked: bool = False
    result: tuple | None = None  # latest unseen (pane, exit status), never persisted
    inactive_since: int = 0
    hints_muted: bool = False  # Tab lifetime, shared across both panes.


class Workspace:
    # Invalidate outstanding confirmations, even across a lock/unlock cycle.
    lock_epoch = 0

    def __init__(self):
        self.pages = []
        self.page = None

    @property
    def focus(self):
        return self.page.current if self.page else None

    def add(self, pane, *, adjacent=False):
        index = self.pages.index(self.page) + 1 if adjacent and self.page else len(self.pages)
        self.page = Page([pane], pane)
        self.pages.insert(index, self.page)
        return self.page

    def reorder(self, source, target):
        # Page identity owns both live panes. Only change the navigation order.
        if source is target or source not in self.pages or target not in self.pages:
            return False
        index = self.pages.index(target)
        self.pages.remove(source)
        self.pages.insert(index, source)
        return True

    def go(self, index):
        if 0 <= index < len(self.pages):
            self.page = self.pages[index]

    def cycle(self, delta):
        if self.page:
            self.go((self.pages.index(self.page) + delta) % len(self.pages))

    def split(self, axis, create):
        page = self.page
        if not page:
            return
        if len(page.panes) == 1:
            pane = create()
            page.panes.append(pane)
            page.current = pane
        page.axis = axis

    def move(self, key):
        page = self.page
        if not page:
            return
        x = key in ("Left", "Right")
        if len(page.panes) == 2 and (page.axis == "horizontal") == x:
            page.current = page.panes[int(key in ("Right", "Down"))]
        elif x:
            self.cycle(1 if key == "Right" else -1)

    def owner(self, pane):
        return next((p for p in self.pages if pane in p.panes), None)

    def remove(self, pane):
        page = self.owner(pane)
        if not page:
            return
        page.panes.remove(pane)
        if page.panes:
            page.current = page.panes[0]
        else:
            index = self.pages.index(page)
            self.pages.remove(page)
            if page is self.page:
                self.page = self.pages[min(index, len(self.pages) - 1)] if self.pages else None


@dataclass(frozen=True)
class Endpoint:
    user: str
    host: str
    port: int

    @property
    def identity(self):
        return (self.user, self.host.lower(), self.port)

    @classmethod
    def parse(cls, text):
        match = re.fullmatch(
            r"(?:([a-zA-Z0-9_][a-zA-Z0-9_.-]*)@)?"
            r"(\[[0-9a-fA-F:.]+\]|[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,252})(?::([0-9]{1,5}))?",
            text,
        )
        if not match:
            raise ValueError("Пример: user@server:2222 или user@[::1]:22. Без пароля.")
        user, host, port = match.groups()
        if host.startswith("["):
            host = str(ipaddress.IPv6Address(host[1:-1]))
        number = int(port or "22")
        if not 1 <= number <= 65535:
            raise ValueError("Порт должен быть от 1 до 65535.")
        return cls(user or "", host, number)

    @property
    def label(self):
        host = "[" + self.host + "]" if ":" in self.host else self.host
        return (
            ((self.user + "@") if self.user else "")
            + host
            + (f":{self.port}" if self.port != 22 else "")
        )

    def commands(self, socket, *, strict=False):
        """Use a per-pane SSH master. No agent forwarding, config exec or password storage."""
        target = ((self.user + "@") if self.user else "") + self.host
        common = [
            "/usr/bin/ssh",
            "-F",
            "none",
            "-p",
            str(self.port),
            "-S",
            socket,
            "-o",
            "ClearAllForwardings=yes",
            "-o",
            "ForwardAgent=no",
            "-o",
            "ForwardX11=no",
            "-o",
            "UpdateHostKeys=no",
            "-o",
            "ConnectTimeout=15",
            "-o",
            "ControlPersist=no",
            "-o",
            "ServerAliveInterval=20",
            "-o",
            "ServerAliveCountMax=3",
        ]
        checking = "StrictHostKeyChecking=yes" if strict else "StrictHostKeyChecking=ask"
        shell = common + ["-M", "-tt", "-o", checking, "--", target]
        # If the master exits before mux attachment, even a new TCP connection is forbidden.
        files = common + [
            "-T",
            "-s",
            "-o",
            "ControlMaster=no",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "ProxyCommand=/bin/false",
            "--",
            target,
            "sftp",
        ]
        return shell, files


def profile_file(home=None):
    base = (
        Path(home) if home else Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    )
    if not base.is_absolute():
        base = Path.home() / ".config"
    return base / "vulporyn" / "hosts"


def profiles(path):
    result = []
    try:
        with path.open(encoding="ascii") as f:
            for line in f.read(65536).splitlines():
                try:
                    result.append(Endpoint.parse(line))
                except ValueError:
                    continue
    except (OSError, UnicodeError):
        pass
    return result[:64]


def remember(path, endpoint, remove=False):
    items = [e for e in profiles(path) if e != endpoint]
    if not remove:
        items.insert(0, endpoint)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="ascii", dir=path.parent, delete=False
    ) as out:
        name = out.name
        try:
            out.writelines(e.label + "\n" for e in items[:64])
            out.close()
            os.replace(name, path)
        finally:
            out.close()
            Path(name).unlink(missing_ok=True)


# Named tokens only: configuration never supplies CSS or command options.
PROFILE_COLORS = {
    "jade": "Нефритовый",
    "blue": "Голубой",
    "iris": "Сиреневый",
    "amber": "Янтарный",
    "rose": "Розовый",
    "ice": "Бирюзовый",
}


ENVIRONMENTS = {"": "Не задано", "prod": "Рабочее", "test": "Тестовое", "dev": "Разработка",
                "home": "Дом · HOME"}
NOTE_FORBIDDEN = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\ud800-\udfff\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]")


def parse_tags(text):
    """Editor's comma/space list; preserve the first spelling of each tag."""
    tags = {}
    for token in re.split(r"[, ]+", text):
        if token:
            name = token.removeprefix("#")
            tags.setdefault(name.casefold(), name)
    return tuple(tags.values())


@dataclass(frozen=True)
class SSHProfile:
    endpoint: Endpoint
    name: str = ""
    group: str = ""
    auth: str = "auto"
    key: str = ""
    favorite: bool = False
    color: str = ""
    retry: str = ""
    tags: tuple[str, ...] = ()
    environment: str = ""
    note: str = field(default="", repr=False)
    guard: bool = False
    last_seen: int = field(default=0, repr=False)

    def __post_init__(self):
        if (not isinstance(self.note, str) or len(self.note) > 512 or NOTE_FORBIDDEN.search(self.note)
                or len(self.note.encode("utf-16-le")) > 1024):
            raise ValueError("Заметка: до 512 единиц UTF-16, без управляющих символов, кроме перевода строки.")
        if type(self.guard) is not bool or (self.guard and self.environment != "prod"):
            raise ValueError("Запуск в режиме «Только просмотр» доступен только для PROD.")
        if type(self.last_seen) is not int or not 0 <= self.last_seen <= 9999999999:
            raise ValueError("Проверьте время входа в профиль.")
        if not isinstance(self.environment, str) or self.environment not in ENVIRONMENTS:
            raise ValueError("Проверьте окружение профиля.")
        if (not isinstance(self.tags, tuple) or len(self.tags) > 12
                or any(not isinstance(t, str) or not 1 <= len(t) <= 32 or not t.isprintable()
                       or re.search(r"[,\s#]", t) for t in self.tags)
                or len({t.casefold() for t in self.tags}) != len(self.tags)):
            raise ValueError("До 12 разных тегов по 32 символа. Разделитель — запятая или пробел.")
        if not isinstance(self.retry, str) or (
            self.retry and (self.auth != "key" or not re.fullmatch("[0-9a-f]{96}", self.retry))
        ):
            raise ValueError("Проверьте разрешение на повторный вход.")
        if not isinstance(self.color, str) or (self.color and self.color not in PROFILE_COLORS):
            raise ValueError("Проверьте цвет профиля.")
        if (
            not isinstance(self.endpoint, Endpoint)
            or len(self.endpoint.label) > 342
            or Endpoint.parse(self.endpoint.label) != self.endpoint
        ):
            raise ValueError("Проверьте адрес сервера.")
        if (
            not isinstance(self.auth, str)
            or self.auth not in AUTH
            or type(self.favorite) is not bool
        ):
            raise ValueError("Проверьте способ входа и отметку избранного.")
        for value, limit in ((self.name, 96), (self.group, 64), (self.key, 4096)):
            if not isinstance(value, str) or len(value) > limit or not value.isprintable():
                raise ValueError("Проверьте длину полей и уберите управляющие символы.")
        if self.auth == "key":
            if not Path(self.key).is_absolute() or "%" in self.key or "${" in self.key:
                raise ValueError("Укажите полный путь к ключу без подстановок OpenSSH.")
        elif self.key:
            raise ValueError("Путь нужен только для входа по файлу ключа.")

    @property
    def label(self):
        # Always show the actual destination, not a nickname, for file operations.
        return self.endpoint.label

    def for_session(self):
        """Private catalog text and login times are not connection parameters."""
        return replace(self, note="", last_seen=0) if self.note or self.last_seen else self

    def commands(self, socket, *, batch=False):
        if batch and self.auth != "key":
            raise ValueError("Для автоповтора нужен SSH-ключ.")
        master, files = self.endpoint.commands(socket, strict=batch)
        if self.auth == "auto":
            return master, files
        options = ["-o", "IdentityFile=none", "-o", "KbdInteractiveAuthentication=no"]
        if batch:
            options += ["-o", "BatchMode=yes", "-o", "ConnectionAttempts=1",
                        "-o", "NumberOfPasswordPrompts=0", "-o", "AddKeysToAgent=no"]
        if self.auth == "password":
            options += [
                "-o",
                "PreferredAuthentications=password",
                "-o",
                "PubkeyAuthentication=no",
                "-o",
                "IdentityAgent=none",
            ]
        else:
            options += [
                "-o",
                "PreferredAuthentications=publickey",
                "-o",
                "PasswordAuthentication=no",
            ]
            if self.auth == "key":
                options += ["-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", "-i", self.key]
        # Never pass identity options to SFTP, which only attaches to the open master.
        master[-2:-2] = options
        return master, files


@contextmanager
def _lock_directory(folder):
    # Lock the directory, not the file that will be replaced on every successful save.
    if os.name != "posix":
        yield
        return
    import fcntl

    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _read_book(path, limit):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        raise ValueError("Нужен обычный файл профилей допустимого размера.")

    # A FIFO or link can replace even a checked regular file before open().
    def opener(name, flags):
        return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))

    with open(path, "rb", opener=opener) as file:
        opened = os.fstat(file.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
            raise ValueError("Файл настроек изменился при открытии.")
        data = file.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Файл профилей слишком большой.")
    return data


def ssh_details(target, *, ready, ended):
    """Use only the original destination and chosen auth mode, never the command line."""
    profile = target if isinstance(target, SSHProfile) else SSHProfile(target)
    address = profile.label + (":22" if profile.endpoint.port == 22 else "")
    status = "Сеанс открыт" if ready else "Запуск клиента, вход не подтверждён"
    if ended:
        status = "Сеанс завершён"
    return (
        f"Адрес: {address}\nРежим входа: {AUTH[profile.auth]}\nКлиент: OpenSSH (Linux)\n\n{status}"
    )


def ssh_interrupted(status):
    """Offer a manual action only: a remote shell can also deliberately exit 255."""
    signal = status & 0x7F
    return 0 < signal < 0x7F or status == (255 << 8)


def _atomic_setting(path, data):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + "-")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def conflict_compare(path):
    try:
        return _read_book(path.with_name("conflict-view"), 16) == b"compare"
    except (OSError, ValueError):
        return False


def set_conflict_compare(path, value):
    setting = path.with_name("conflict-view")
    setting.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _lock_directory(setting.parent):
        _read_book(setting, 16)
        _atomic_setting(setting, b"compare" if value else b"corner")


LOG_MODES = {"text": "А · Цвет текста", "accent": "Б · Акцент на сбоях", "off": "Выключено"}


def log_mode(path):
    try:
        raw = _read_book(path.with_name("log-mode"), 16)
    except (OSError, ValueError):
        raw = None
    return {b"accent\n": "accent", b"off\n": "off"}.get(raw, "text")


def set_log_mode(path, mode):
    if mode not in LOG_MODES:
        raise ValueError("Неизвестный режим подсветки.")
    setting = path.with_name("log-mode")
    setting.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _lock_directory(setting.parent):
        _read_book(setting, 16)
        _atomic_setting(setting, (mode + "\n").encode("ascii"))


EDITOR_LAYOUTS = {"inline": "В одну строку", "wide": "Широкие кнопки"}


def editor_layout(path):
    try:
        raw = _read_book(path.with_name("ssh-editor-layout"), 16)
    except (OSError, ValueError):
        raw = None
    return "wide" if raw == b"wide\n" else "inline"


def set_editor_layout(path, layout):
    if layout not in EDITOR_LAYOUTS:
        raise ValueError("Неизвестный вид формы SSH.")
    setting = path.with_name("ssh-editor-layout")
    setting.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _lock_directory(setting.parent):
        _read_book(setting, 16)
        _atomic_setting(setting, (layout + "\n").encode("ascii"))


def filter_layout(path):
    try:
        raw = _read_book(path.with_name("ssh-filter-layout"), 16)
    except (OSError, ValueError):
        raw = None
    return "left" if raw == b"left\n" else "row"


def set_filter_layout(path, layout):
    if layout not in ("row", "left"):
        raise ValueError("Неизвестное расположение фильтров SSH.")
    setting = path.with_name("ssh-filter-layout")
    setting.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _lock_directory(setting.parent):
        _read_book(setting, 16)
        _atomic_setting(setting, (layout + "\n").encode("ascii"))


class ReconnectPolicy:
    """Opt-out, independent of the address book. Never persist a reconnect target."""

    def __init__(self, path):
        self.path = path.with_name("ssh-manual-reconnect")
        self.blocked = False

    def enabled(self):
        if self.blocked:
            return False
        try:
            return _read_book(self.path, 4) in (None, b"on\n")
        except (OSError, ValueError):
            return False

    def set_enabled(self, value):
        # If disabling fails on disk, keep it disabled in this instance.
        if not value:
            self.blocked = True
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with _lock_directory(self.path.parent):
            _read_book(self.path, 4)
            _atomic_setting(self.path, b"on\n" if value else b"off\n")
        self.blocked = False


class SSHBook:
    """One snapshot per manager. Opening never creates or migrates any files."""

    views = ("palette", "drawer", "catalog")
    max_profiles = 4096
    limit = 8 * 1024 * 1024

    def __init__(self, path):
        self.legacy = path
        self.path = path.with_name("ssh-profiles.v1")
        self.snapshot = _read_book(self.path, self.limit)
        if self.snapshot is None:
            self.view = "palette"
            self.before = _read_book(path, 65536)
            endpoints: dict[tuple[str, str, int], Endpoint] = {}
            for line in (self.before or b"").decode("ascii").splitlines():
                if line:
                    endpoint = Endpoint.parse(line)
                    # Preserve the first spelling in the old, most-recent-first list.
                    endpoints.setdefault(endpoint.identity, endpoint)
                    if len(endpoints) > self.max_profiles:
                        raise ValueError(f"Допустимо до {self.max_profiles} профилей.")
            self.items = [SSHProfile(e) for e in endpoints.values()]
            return
        try:
            def unique_fields(pairs):
                fields = dict(pairs)
                if len(fields) != len(pairs):
                    raise ValueError
                return fields

            data = json.loads(self.snapshot.decode("utf-8"), object_pairs_hook=unique_fields)
            if (
                not isinstance(data, dict)
                or set(data) != {"version", "view", "items"}
                or type(data["version"]) is not int or data["version"] != 1
                or data["view"] not in self.views
                or not isinstance(data["items"], list)
                or len(data["items"]) > self.max_profiles
            ):
                raise ValueError
            self.view = data["view"]
            self.items = []
            for row in data["items"]:
                optional = {"color", "retry", "tags", "environment", "note", "guard", "last_seen"}
                if not isinstance(row, dict) or set(row) - optional != {
                    "address",
                    "name",
                    "group",
                    "auth",
                    "key",
                    "favorite",
                }:
                    raise ValueError
                if "tags" in row:
                    if not isinstance(row["tags"], list) or len(row["tags"]) > 12:
                        raise ValueError
                    row["tags"] = tuple(row["tags"])
                self.items.append(SSHProfile(Endpoint.parse(row.pop("address")), **row))
            if len({p.endpoint.identity for p in self.items}) != len(self.items):
                raise ValueError
        except (ValueError, TypeError, RecursionError) as err:
            raise ValueError("Не удалось прочитать ssh-profiles.v1. Файл не изменён.") from err

    def groups(self):
        names = {p.group for p in self.items if p.group}
        return sorted(names, key=lambda name: (name.casefold(), name))

    def tags(self):
        names = {}
        for profile in self.items:
            for tag in profile.tags:
                names.setdefault(tag.casefold(), tag)
        return sorted(names.values(), key=str.casefold)

    def find(self, query="", favorites=False, group="", *, tag="", environment=None,
             opened=None, recent=False):
        words = query.casefold().split()
        required = {word[1:] for word in words if word.startswith("#")}
        if tag:
            required.add(tag.casefold())
        plain = [word for word in words if not word.startswith("#")]
        rows = []
        for profile in self.items:
            if ((recent and not profile.last_seen) or (favorites and not profile.favorite) or (group and group != profile.group)
                    or (environment is not None and environment != profile.environment)
                    or (opened is not None and profile.endpoint.identity not in opened)):
                continue
            if required and not required.issubset(t.casefold() for t in profile.tags):
                continue
            if plain:
                text = " ".join((profile.name, profile.group, profile.label, *profile.tags)).casefold()
                if not all(word in text for word in plain):
                    continue
            rows.append(profile)
        if recent:
            return sorted(rows, key=lambda p: p.last_seen, reverse=True)
        return sorted(rows, key=lambda p: not p.favorite)

    def choices(self, query="", favorites=False, group="", *, tag="", environment=None,
                opened=None, recent=False):
        query = query.strip()
        filtered = recent or favorites or group or tag or environment is not None or opened is not None
        target = None
        if query and "#" not in query:
            try:
                target = Endpoint.parse(query)
            except ValueError:
                pass
        # Match the canonical spelling (including implicit :22) before applying filters.
        rows = self.find(target.label if target else query, favorites, group,
                         tag=tag, environment=environment, opened=opened, recent=recent)
        if not target:
            return rows
        # An explicit address must never silently select a different port or login.
        saved = next((p for p in self.items if p.endpoint.identity == target.identity), None)
        if saved:
            if recent:
                return [saved] if saved in rows else []
            return [saved] + [p for p in rows if p != saved] if saved in rows else []
        explicit = "@" in query or ":" in query
        if filtered:
            return [] if explicit else rows
        if explicit or (not rows and not query.isdecimal()):
            rows.insert(0, SSHProfile(target))
        return rows

    def save(self, profile, old=None):
        if any(p.endpoint.identity == profile.endpoint.identity and p != old for p in self.items):
            raise ValueError("Этот адрес уже есть. Измените существующий профиль.")
        rows = self.items.copy()
        if old is None:
            rows.insert(0, profile)
        else:
            if old.endpoint.identity != profile.endpoint.identity:
                profile = replace(profile, last_seen=0)
            rows[rows.index(old)] = profile
        self._write(rows, self.view)

    def record_login(self, target, when):
        # Do not overwrite any metadata edited while authentication was pending.
        for profile in self.items:
            if (profile.endpoint, profile.name, profile.auth, profile.key) == (
                    target.endpoint, target.name, target.auth, target.key):
                if profile.last_seen == when:
                    return False
                self.save(replace(profile, last_seen=when), profile)
                return True
        return False

    def clear_recent(self):
        if any(p.last_seen for p in self.items):
            self._write([replace(p, last_seen=0) for p in self.items], self.view)

    def remove(self, profile):
        rows = self.items.copy()
        rows.remove(profile)
        self._write(rows, self.view)

    def set_view(self, view):
        self._write(self.items, view)

    def _write(self, items, view):
        if view not in self.views or len(items) > self.max_profiles:
            raise ValueError(f"Проверьте вид менеджера и число профилей (до {self.max_profiles}).")
        rows = [
            {
                "address": p.label,
                "name": p.name,
                "group": p.group,
                "auth": p.auth,
                "key": p.key,
                "favorite": p.favorite,
                **({"color": p.color} if p.color else {}),
                **({"retry": p.retry} if p.retry else {}),
                **({"tags": p.tags} if p.tags else {}),
                **({"environment": p.environment} if p.environment else {}),
                **({"note": p.note} if p.note else {}),
                **({"guard": True} if p.guard else {}),
                **({"last_seen": p.last_seen} if p.last_seen else {}),
            }
            for p in items
        ]
        data = json.dumps({"version": 1, "view": view, "items": rows}, ensure_ascii=False).encode(
            "utf-8"
        )
        if len(data) > self.limit:
            raise ValueError("Недостаточно места в файле профилей.")
        folder = self.path.parent
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with _lock_directory(folder):
            if self.snapshot != _read_book(self.path, self.limit) or (
                self.snapshot is None and _read_book(self.legacy, 65536) != self.before
            ):
                raise ValueError("Профили изменены в другом окне. Откройте менеджер заново.")
            _atomic_setting(self.path, data)
        self.items, self.view, self.snapshot = items, view, data


class MarkSet:
    def __init__(self, count):
        self.count = count
        self.rows = set()
        self.anchor = None

    def select_all(self, clear=False):
        self.rows = set() if clear else set(range(self.count))
        self.anchor = None

    def select_range(self, row, cursor, additive=False):
        if not 0 <= row < self.count:
            return
        if self.anchor is None:
            self.anchor = cursor if 0 <= cursor < self.count else row
        lo, hi = sorted((self.anchor, row))
        selected = set(range(lo, hi + 1))
        self.rows = self.rows | selected if additive else selected

    def toggle(self, row):
        if 0 <= row < self.count:
            self.anchor = row
            self.rows.symmetric_difference_update({row})
        return min(row + 1, self.count - 1)

    def indices(self, row):
        return sorted(self.rows) if self.rows else ([row] if 0 <= row < self.count else [])


def drop_path_text(paths):
    if not paths or any(
        not p.startswith("/") or not p.isprintable() or any(n in (".", "..") for n in p.split("/"))
        for p in paths
    ):
        raise ValueError("Укажите локальные пути без управляющих символов")
    text = shlex.join(paths)
    if len(text.encode("utf-8")) > 4096:
        raise ValueError("Слишком длинная строка для вставки")
    return text


def local_uris(uris):
    from urllib.parse import unquote, urlsplit

    result = []
    for uri in uris:
        if not uri.startswith("file:/") or any(ord(c) < 32 for c in uri):
            raise ValueError("Not a local file")
        u = urlsplit(uri)
        path = unquote(u.path, errors="strict").rstrip("/")
        if (
            u.netloc not in ("", "localhost")
            or u.query
            or u.fragment
            or not path.startswith("/")
            or any(c in (".", "..") for c in path.split("/"))
            or any(ord(c) < 32 or ord(c) == 127 for c in path)
        ):
            raise ValueError("Invalid file URI")
        result.append(path)
    return result


# Stable action IDs, independent of translations and GTK key symbols.
SHORTCUTS = {
    "new": ("Вкладки", "Новая вкладка", "Ctrl+Shift+T"),
    "close_tab": ("Вкладки", "Закрыть вкладку", "Ctrl+Shift+W"),
    "clone": ("Вкладки", "Дублировать сеанс", "Ctrl+Shift+K"),
    "rename": ("Вкладки", "Переименовать вкладку", "Ctrl+Shift+R"),
    "next": ("Вкладки", "Следующая вкладка", "Ctrl+Tab"),
    "prev": ("Вкладки", "Предыдущая вкладка", "Ctrl+Shift+Tab"),
    "sh": ("Вкладки", "Открыть sh", "Ctrl+Shift+D"),
    "horizontal": ("Области", "Области рядом", "Ctrl+Shift+E"),
    "vertical": ("Области", "Одна над другой", "Ctrl+Shift+O"),
    "toggle": ("Области", "Другая область", "Ctrl+Shift+J"),
    "close_one": ("Области", "Закрыть область", "Ctrl+Shift+X"),
    "Left": ("Области", "Область слева", "Alt+Left"),
    "Right": ("Области", "Область справа", "Alt+Right"),
    "Up": ("Области", "Область сверху", "Alt+Up"),
    "Down": ("Области", "Область снизу", "Alt+Down"),
    "ssh": ("SSH", "SSH · Палитра", "Ctrl+K"),
    "ssh_catalog": ("SSH", "SSH · Каталог", "Ctrl+Shift+S"),
    "profile_new": ("SSH", "SSH · Новый профиль", "Ctrl+N"),
    "profile_edit": ("SSH", "SSH · Изменить профиль", "F2"),
    "favorite": ("SSH", "SSH · Избранное в списке", "Space"),
    "select_text": ("SSH", "SSH · Выделить текст", "Ctrl+A"),
    "files": ("SFTP", "SFTP · Файлы", "Ctrl+Shift+F"),
    "compact": ("SFTP", "Две файловые панели", "Ctrl+Shift+G"),
    "quick_copy": ("SFTP", "Копировать файл из ls или выбрать из списка", "Ctrl+Alt+C"),
    "quick_paste": ("SFTP", "Вставить файлы в текущий каталог", "Ctrl+Alt+V"),
    "upload": ("SFTP", "SFTP · Выбрать файлы", "Ctrl+Shift+U"),
    "paste_files": ("SFTP", "SFTP · Файлы из буфера", "Alt+V"),
    "copy": ("Текст", "Копировать", "Ctrl+Shift+C"),
    "selection": ("Текст", "Копировать выделение", "Ctrl+C"),
    "paste": ("Текст", "Вставить текст", "Ctrl+V"),
    "paste2": ("Текст", "Вставить текст · 2", "Ctrl+Shift+V"),
    "paste3": ("Текст", "Вставить текст · 3", "Shift+Insert"),
    "search": ("Текст", "Поиск по выводу", "Ctrl+Shift+L"),
    "commands": ("Текст", "Команды", "Ctrl+Shift+B"),
    "fix": ("Текст", "Исправить ввод RU → EN", "Ctrl+Shift+Y"),
    "suggest": ("Текст", "Подсказки команд", "Ctrl+Space"),
    "history_up": ("Текст", "История вверх", "Shift+PgUp"),
    "history_down": ("Текст", "История вниз", "Shift+PgDn"),
    "keys": ("Вкладки", "Горячие клавиши", "Ctrl+Shift+,"),
    **{f"tab{i}": ("Вкладки", f"Вкладка {i}", f"Alt+{i}") for i in range(1, 10)},
}
DEFAULT_KEYS = {cmd: item[2] for cmd, item in SHORTCUTS.items()}
MANAGER_KEYS = {"profile_new", "profile_edit", "favorite", "select_text"}
KEY_NAMES = {
    "comma": ",",
    "less": ",",
    "period": ".",
    "greater": ".",
    "space": "Space",
    "Page_Up": "PgUp",
    "Prior": "PgUp",
    "Page_Down": "PgDn",
    "Next": "PgDn",
}


def chord(key, ctrl=False, shift=False, alt=False):
    if key == "ISO_Left_Tab":
        key, shift = "Tab", True
    key = KEY_NAMES.get(key, key)
    prefix = ("Ctrl+" if ctrl else "") + ("Shift+" if shift else "") + ("Alt+" if alt else "")
    return prefix + (key.upper() if len(key) == 1 else key)


def action(key, ctrl=False, shift=False, alt=False, *, bindings=None, selected=False):
    cmd = (bindings or _DEFAULTS).lookup(key, ctrl, shift, alt)
    if cmd in MANAGER_KEYS:
        return None
    if cmd == "selection":
        return "copy" if selected else None
    return "paste" if cmd in ("paste2", "paste3") else cmd


def _validate_keys(mapping, view):
    if view not in ("drawer", "palette") or mapping.keys() != DEFAULT_KEYS.keys():
        raise ValueError("Неизвестный вид или действие")
    index = {}
    for cmd, value in mapping.items():
        if value == "":
            continue
        if not isinstance(value, str) or not re.fullmatch(
            r"(?:Ctrl\+)?(?:Shift\+)?(?:Alt\+)?(?:[A-Z0-9,.]|F(?:[1-9]|1[0-2])|"
            r"Left|Right|Up|Down|Tab|Insert|PgUp|PgDn|Home|End|Space)",
            value,
        ):
            raise ValueError("Нужно Ctrl или Alt с клавишей либо F1–F12")
        *mods, key = value.split("+")
        function_key = key.startswith("F") and len(key) > 1
        if value == "Ctrl+C" and cmd != "selection":
            raise ValueError("Ctrl+C без выделения прерывает команду")
        if ("Alt" in mods and key in ("Tab", "Space", "F4")) or (
            "Ctrl" in mods and (key == "F4" or ("Alt" in mods and function_key))
        ):
            raise ValueError("Системное сочетание недоступно")
        if not (
            "Ctrl" in mods
            or "Alt" in mods
            or function_key
            or value in ("Shift+Insert", "Shift+PgUp", "Shift+PgDn")
            or (cmd == "favorite" and value == "Space")
        ):
            raise ValueError("Нужно Ctrl или Alt с клавишей либо F1–F12")
        if value in index:
            raise ValueError("Повторяющееся сочетание")
        index[value] = cmd
    return index


class Shortcuts:
    def __init__(self, path):
        self.path = path
        self.original = None
        self.view = "drawer"
        self.mapping = DEFAULT_KEYS.copy()
        if path is not None:
            self.original = _read_book(path, 8192)
            if self.original is not None:
                try:
                    data = json.loads(self.original)
                except RecursionError as exc:
                    raise ValueError("Ошибка формата") from exc
                if not (
                    isinstance(data, dict)
                    and set(data) == {"view", "overrides"}
                    and isinstance(data["overrides"], dict)
                ):
                    raise ValueError("Ошибка формата")
                # Upgrades must not steal a previously assigned chord.
                for cmd in ("quick_copy", "quick_paste", "compact", "search", "commands", "fix", "suggest"):
                    if (
                        cmd not in data["overrides"]
                        and self.mapping[cmd] in data["overrides"].values()
                    ):
                        self.mapping[cmd] = ""
                self.mapping.update(data["overrides"])
                self.view = data["view"]
        self.index = _validate_keys(self.mapping, self.view)

    def lookup(self, key, ctrl=False, shift=False, alt=False):
        return self.index.get(chord(key, ctrl, shift, alt))

    def hint(self, title, cmd):
        key = self.mapping[cmd]
        return title + ("     " + key if key else "")

    def assign(self, cmd, value):
        owner = self.index.get(value)
        if owner and owner != cmd:
            raise ValueError("Занято: " + SHORTCUTS[owner][1])
        self._commit({**self.mapping, cmd: value}, self.view)

    def prefer(self, view):
        self._commit(self.mapping, view)

    def reset(self):
        self._commit(DEFAULT_KEYS.copy(), self.view)

    def _commit(self, mapping, view):
        index = _validate_keys(mapping, view)
        overrides = {k: v for k, v in mapping.items() if v != DEFAULT_KEYS[k]}
        raw = json.dumps({"view": view, "overrides": overrides}, sort_keys=True).encode()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with _lock_directory(self.path.parent):
            if _read_book(self.path, 8192) != self.original:
                raise ValueError("Настройки изменились. Откройте редактор заново.")
            _atomic_setting(self.path, raw)
        self.original, self.mapping, self.view = raw, mapping, view
        self.index = index


_DEFAULTS = Shortcuts(None)
