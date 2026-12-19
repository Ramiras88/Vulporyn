"""Offline, deliberately small OpenSSH config subset. No config execution."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from vp_core import Endpoint, SSHProfile, _read_book

LIMIT = 1024 * 1024
HOSTS = 4096
IGNORED = {
    "serveraliveinterval", "serveralivecountmax", "connecttimeout", "tcpkeepalive",
    "compression", "loglevel", "visualhostkey", "addkeystoagent", "usekeychain",
}
DEFAULTS = {
    "forwardagent": "no", "forwardx11": "no", "batchmode": "no",
    "addressfamily": "any", "stricthostkeychecking": "ask", "identitiesonly": "no",
    "proxyjump": "none", "proxycommand": "none",
}
ROUTES = {"proxyjump": "ProxyJump", "proxycommand": "ProxyCommand"}
KEY_WARNING = "Только адрес. Настройте ключ вручную перед подключением."


@dataclass(frozen=True)
class Candidate:
    name: str
    endpoint: Endpoint | None
    status: str
    reason: str = ""


TOKEN = re.compile(r'''[ \t]*(?:"([^"]*)"|'([^']*)'|([^ \t'"#]+))(?=[ \t]|$)''')


def _arguments(text):
    # Whole quoted arguments only; never unescape, expand or interpolate input.
    result = []
    pos = 0
    while pos < len(text):
        token = TOKEN.match(text, pos)
        if token is None:
            if text[pos:].lstrip(" \t").startswith("#"):
                break
            raise ValueError("Проверьте кавычки в файле OpenSSH.")
        result.append(next(part for part in token.groups() if part is not None))
        pos = token.end()
    return result


def _blocks(data):
    if len(data) > LIMIT:
        raise ValueError("Файл OpenSSH больше 1 МиБ.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError:
        raise ValueError("Нужен файл OpenSSH в UTF-8.") from None
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]|\r(?!\n|$)", text):
        raise ValueError("В файле есть управляющие символы.")
    names = []
    options = {}
    blocks = [(("*",), options)]
    count = 0
    for number, line in enumerate(text.split("\n"), 1):
        line = line.strip(" \t\r")
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([a-zA-Z0-9_.-]+)(?:[ \t]*=|[ \t]+|$)(.*)", line)
        if not match:
            raise ValueError(f"Ошибка формата OpenSSH в строке {number}.")
        key = match[1].lower()
        if key in ("include", "match"):
            raise ValueError(f"Строка {number}: {key.title()} не поддерживается. Импорт отменён.")
        # Do not keep arbitrary option names, command text, key paths or passwords.
        if key in IGNORED:
            continue
        if key == "identityfile":
            options[key] = True
            continue
        if key not in DEFAULTS and key not in ("host", "hostname", "port", "user"):
            options["unsupported"] = True
            continue
        try:
            args = _arguments(match[2].strip(" \t"))
        except ValueError:
            if key == "host":
                raise
            args = []

        if key == "host":
            count += len(args)
            if count > HOSTS:
                raise ValueError("Допустимо до 4096 имён Host.")
            if not args or any(not s or s == "!" or (s.startswith("!") or "*" in s or "?" in s)
                               and not re.fullmatch(r"!?[a-zA-Z0-9_.*?:-]{1,253}", s) for s in args):
                raise ValueError(f"Строка {number}: проверьте список Host.")
            options = {}
            blocks.append((tuple(args), options))
            names.extend(s for s in args if not s.startswith("!") and "*" not in s and "?" not in s)
        else:
            value = args[0] if len(args) == 1 and len(args[0]) <= 342 else ""
            options.setdefault(key, value)
    return blocks, names


def _resolve(blocks, names):
    # OpenSSH matches Host selectors case-sensitively. Only Preview folds profile names.
    values = {name: {} for name in names if len(name) <= 96}
    for selectors, options in blocks:
        matches, excluded = set(), set()
        for token in selectors:
            pattern = token.removeprefix("!")
            found = excluded if token.startswith("!") else matches
            if pattern == "*":
                found.update(values)
            elif "*" in pattern or "?" in pattern:
                found.update(name for name in values if fnmatchcase(name, pattern))
            elif pattern in values:
                found.add(pattern)
        for name in selectors:
            if name in values and name not in excluded:
                values[name]["declared"] = True
        for name in matches - excluded:
            for key, value in options.items():
                values[name].setdefault(key, value)
    return values


def _host(host):
    if ":" in host:
        if "%" in host:
            raise ValueError
        if host.startswith("[") and host.endswith("]"):
            host = host[1:-1]
        return str(ipaddress.IPv6Address(host))
    if re.fullmatch(r"(?:0[xX][a-fA-F0-9]+|[0-9]+)(?:\.(?:0[xX][a-fA-F0-9]+|[0-9]+))*", host):
        return str(ipaddress.IPv4Address(host))
    if len(host) > 253 or not all(
        re.fullmatch(r"[a-zA-Z0-9_](?:[a-zA-Z0-9_-]{0,61}[a-zA-Z0-9_])?", part)
        for part in host.removesuffix(".").split(".")
    ):
        raise ValueError
    return host


def _valid_alias(name):
    if len(name) > 96:
        return False
    if ":" in name:
        try:
            _host(name)
            return True
        except ValueError:
            return False
    return ".." not in name and bool(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", name))


def _candidate(name, values):
    if not _valid_alias(name):
        return Candidate("—", None, "skip", "Недопустимое имя Host (до 96 знаков).")
    if not values.get("declared"):
        return Candidate(name, None, "skip", "Имя исключено условием Host.")
    if "user" not in values:
        return Candidate(name, None, "skip", "Не указан User")
    port = values.get("port", "22")
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        return Candidate(name, None, "skip", "Нужен порт от 1 до 65535.")
    try:
        if not values["user"]:
            raise ValueError
        endpoint = Endpoint(values["user"], _host(values.get("hostname", name)), int(port))
        SSHProfile(endpoint, name)  # Round-trip through the same checks as a manual save.
    except ValueError:
        return Candidate(name, None, "skip", "Проверьте User и HostName. Подстановки не поддерживаются.")
    for key, option in ROUTES.items():
        if values.get(key, "none").lower() != "none":
            return Candidate(name, endpoint, "skip", f"Требуется {option}. Прямое подключение вместо него не создаётся.")
    manual = "identityfile" in values or values.get("identitiesonly", "").lower() == "yes"
    for key, allowed in DEFAULTS.items():
        if key == "identitiesonly" and values.get(key, "").lower() == "yes":
            continue
        if values.get(key, allowed).lower() != allowed:
            return Candidate(name, endpoint, "skip", "Настройки подключения нельзя перенести безопасно.")
    if "unsupported" in values:
        return Candidate(name, endpoint, "skip", "Есть неподдерживаемые параметры OpenSSH.")
    if manual:
        return Candidate(name, endpoint, "key", KEY_WARNING)
    return Candidate(name, endpoint, "new")


def parse_config(data):
    blocks, names = _blocks(data)
    resolved = _resolve(blocks, names)
    return [_candidate(name, resolved.get(name, {})) for name in names]


def read_config(path):
    path = Path(path)
    if not path.is_absolute() or str(path).startswith(("//", "\\\\")):
        raise ValueError("Выберите локальный файл OpenSSH.")
    try:
        data = _read_book(path, LIMIT)
    except (OSError, ValueError):
        data = None
    if data is None:
        raise ValueError("Нужен доступный обычный файл OpenSSH до 1 МиБ, не ссылка.")
    return parse_config(data)


class Preview:
    """One read-only projection of a manager snapshot, until explicit save."""

    def __init__(self, book, candidates):
        self.book = book
        self.snapshot = book.snapshot
        self.before = tuple(book.items)
        self.groups = ["OpenSSH"] + [g for g in book.groups() if g != "OpenSSH"]
        names = {p.name.casefold() for p in self.before}
        addresses = {p.endpoint.identity for p in self.before}
        self.rows = []
        self.allowed = set()
        self.defaults = set()
        for i, row in enumerate(candidates):
            if row.status in ("new", "key") and row.endpoint:
                name, address = row.name.casefold(), row.endpoint.identity
                if name in names or address in addresses:
                    row = Candidate(row.name, row.endpoint, "duplicate", "Такое имя или адрес уже есть. Профиль не заменится.")
                else:
                    names.add(name)
                    addresses.add(address)
                    self.allowed.add(i)
                    if row.status == "new":
                        self.defaults.add(i)
            self.rows.append(row)
        self.selected = self.defaults.copy()

    def toggle(self, index):
        if index in self.allowed:
            self.selected.symmetric_difference_update({index})

    def toggle_bulk(self):
        if self.selected:
            self.selected.clear()
        else:
            self.selected.update(self.defaults)  # Manual key setup always requires individual consent.

    def save(self, group):
        if self.snapshot != self.book.snapshot or self.before != tuple(self.book.items):
            raise ValueError("Профили изменены. Откройте менеджер заново.")
        if not self.selected or not self.selected <= self.allowed or group not in self.groups:
            raise ValueError("Проверьте выбранные профили и группу.")
        saved = [SSHProfile(row.endpoint, row.name, group) for i, row in enumerate(self.rows)
                 if i in self.selected and row.endpoint]
        # Same directory lock, stale snapshot check and single replace as a manual edit.
        self.book._write(self.book.items + saved, self.book.view)
        return saved
