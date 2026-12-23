"""Offline SSH profile import. No config execution or implicit file access."""

from __future__ import annotations

import ipaddress
import os
import re
import stat
import sys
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
    group: str = ""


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


def _decode(data, *, registry=False):
    if len(data) > LIMIT:
        raise ValueError("Файл больше 1 МиБ.")
    try:
        text = data[2:].decode("utf-16-le") if registry else data.decode("utf-8-sig")
    except UnicodeError:
        raise ValueError("Нужен файл в UTF-8 или экспорт реестра в UTF-16LE с BOM.") from None
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]|\r(?!\n)", text):
        raise ValueError("В файле есть управляющие символы.")
    return text.replace("\r\n", "\n")


def _blocks(text):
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
    return _openssh(_decode(data))


def _openssh(text):
    blocks, names = _blocks(text)
    resolved = _resolve(blocks, names)
    return [_candidate(name, resolved.get(name, {})) for name in names]


def _metadata(value, limit):
    return (len(value) <= limit and value == value.strip() and value.isprintable()
            and len(value.encode('utf-16-le')) <= 2 * limit)


def _source(name, host, user, port, group, status='new'):
    valid_name = bool(name) and _metadata(name, 96)
    valid_group = _metadata(group, 64)
    if not valid_name or not valid_group:
        return Candidate(name if valid_name else '—', None, 'skip', 'Проверьте имя и группу профиля.',
                         group if valid_group else '')
    if status in ('invalid', 'protocol', 'skip'):
        reason = 'Поддерживается только SSH.' if status == 'protocol' else 'Неподдерживаемые параметры профиля.'
        return Candidate(name, None, 'skip', reason, group)
    if not user or status == 'missing':
        return Candidate(name, None, 'skip', 'Не указан логин.', group)
    port = port or '22'
    if not re.fullmatch(r'[0-9]{1,5}', port) or not 1 <= int(port) <= 65535:
        return Candidate(name, None, 'skip', 'Нужен порт от 1 до 65535.', group)
    try:
        endpoint = Endpoint(user, _host(host), int(port))
        SSHProfile(endpoint, name, group)
    except ValueError:
        return Candidate(name, None, 'skip', 'Проверьте логин и адрес сервера.', group)
    if status == 'proxy':
        return Candidate(name, endpoint, 'skip', 'Требуется прокси или шлюз. Прямой вход не создаётся.', group)
    if status not in ('new', 'key'):
        return Candidate(name, None, 'skip', 'Неподдерживаемые параметры профиля.', group)
    return Candidate(name, endpoint, status, KEY_WARNING if status == 'key' else '', group)


CSV_FIELDS = ('name', 'host', 'user', 'port', 'group')
CSV_ERROR = 'Проверьте формат CSV: name,host,user,port,group.'
CSV_CELL = re.compile(r'(?:"((?:[^"\n]|"")*)"|([^,"\n]*))(?=,|$)')


def _cells(line):
    # One physical line, exactly five fields. Quotes are never literal in bare fields.
    result = []
    pos = 0
    while True:
        match = CSV_CELL.match(line, pos)
        if not match or len(result) == len(CSV_FIELDS):
            raise ValueError(CSV_ERROR)
        result.append(match[2] if match[1] is None else match[1].replace('""', '"'))
        if match.end() == len(line):
            break
        pos = match.end() + 1
    if len(result) != len(CSV_FIELDS):
        raise ValueError(CSV_ERROR)
    return result


def _csv(text):
    lines = (line for line in text.split('\n') if line.strip())
    header = [field.lower() for field in _cells(next(lines))]
    if set(header) != set(CSV_FIELDS):
        raise ValueError(CSV_ERROR)
    for line in lines:
        yield _source(**dict(zip(header, _cells(line))))


REG_HEADERS = ('Windows Registry Editor Version 5.00', 'REGEDIT4')
REG_SESSIONS = 'hkey_current_user\\software\\simontatham\\putty\\sessions\\'
REG_ERROR = 'Проверьте структуру экспорта PuTTY (.reg).'
REG_NUMBERS = ('portnumber', 'proxymethod', 'proxytype')
REG_KEYS = ('publickeyfile', 'detachedcertificate')
REG_ROUTES = ('proxyhost', 'proxytelnetcommand', 'proxycommand')


def _putty_row(name, fields):
    host = fields.get('hostname', '')
    user = fields.get('username', '')
    port = str(fields.get('portnumber', 0))
    if fields.get('protocol', '').lower() != 'ssh':
        status = 'protocol'
    elif (fields.get('proxymethod') or fields.get('proxytype')
          or ('proxymethod' not in fields and 'proxytype' not in fields
              and any(fields.get(k) for k in REG_ROUTES))):
        status = 'proxy'
    else:
        status = 'key' if any(fields.get(k) for k in REG_KEYS) else 'new'
    return _source(name, host, user, port, '', status)


def _putty(text):
    from urllib.parse import unquote

    name = None
    seen = set()
    lines = iter(text.strip().split('\n'))
    if next(lines) not in REG_HEADERS:
        raise ValueError(REG_ERROR)
    fields = {}
    for line in lines:
        line = line.strip(' \t')
        if not line or line.startswith(';'):
            continue
        if line.startswith('['):
            if name is not None:
                yield _putty_row(name, fields)
            name, fields = None, {}
            if not line.endswith(']') or line.startswith('[-'):
                raise ValueError(REG_ERROR)
            path = line[1:-1]
            if not path.lower().startswith(REG_SESSIONS):
                continue
            raw = path[len(REG_SESSIONS):]
            if not raw or '\\' in raw:
                raise ValueError(REG_ERROR)
            if re.search(r'%(?![a-fA-F0-9]{2})', raw):
                raise ValueError(REG_ERROR)
            try:
                decoded = unquote(raw, errors='strict')
            except UnicodeError:
                raise ValueError(REG_ERROR) from None
            if decoded.lower() == 'default settings':
                continue
            if raw.lower() in seen:
                raise ValueError(REG_ERROR)
            seen.add(raw.lower())
            name = decoded
            continue
        if name is None:
            continue
        match = re.fullmatch(r'"([^"\\]*)"=(.*)', line)
        if not match:
            raise ValueError(REG_ERROR)
        key, value = match[1].lower(), match[2]
        if key in fields:
            raise ValueError(REG_ERROR)
        if key in REG_NUMBERS:
            if not re.fullmatch(r'dword:[0-9a-fA-F]{8}', value):
                raise ValueError(REG_ERROR)
            fields[key] = int(value[6:], 16)
        elif key in ('hostname', 'username', 'protocol') + REG_KEYS + REG_ROUTES:
            if not re.fullmatch(r'"(?:[^"\\]|\\["\\])*"', value):
                raise ValueError(REG_ERROR)
            # Never keep a path, proxy address or command in the projection.
            fields[key] = value != '""' if key in REG_KEYS + REG_ROUTES else value[1:-1]
    if name is not None:
        yield _putty_row(name, fields)


MOBA_SECTION = re.compile(r'\[Bookmarks(?:_[0-9]+)?\]')
MOBA_ERROR = 'Проверьте структуру экспорта сеансов MobaXterm.'


def _moba_row(name, value, group):
    match = re.fullmatch(r'#[0-9]+#([^#]+)#.*', value)
    if not match:
        raise ValueError(MOBA_ERROR)
    fields = match[1].rstrip(' ').removesuffix('; logout').rstrip(' ').split('%', 64)
    if not re.fullmatch(r'[0-9]+', fields[0]):
        raise ValueError(MOBA_ERROR)
    if fields[0] != '0':
        return _source(name, '', '', '', group, 'protocol')
    # Older, compact SSH export: only the exact direct-connection layout.
    if fields[5:] == ['-1', '-1', '', '', '', '', '0', '0', '0', '', '1080', '', '0', '0', '1']:
        host, port, user = fields[1:4]
        return _source(name, host, user, port, group,
                       'invalid' if not port or user.startswith(('<', '[')) else 'new')
    if not 24 <= len(fields) <= 64:
        raise ValueError(MOBA_ERROR)
    # Indices are relative to the protocol, not the icon. Never expand a command,
    # credential alias or key path. Even a partially specified route vetoes import.
    fields.extend([''] * max(0, 37 - len(fields)))
    host, port, user = fields[1:4]
    if not port:
        status = 'invalid'
    elif (any(fields[i] for i in (8, 10, 15, 20, 22, 26, 35, 36))
            or fields[9] not in ('', '22') or fields[19] not in ('', '0')
            or fields[27] not in ('', '0', '1')):
        status = 'proxy'
    elif fields[12] != '0' or user.startswith(('<', '[')):
        status = 'missing'
    else:
        status = 'key' if fields[14] else 'new'
    return _source(name, host, user, port, group, status)


def _moba(text):
    sections = set()
    metadata = set()
    group = ''
    for line in text.split('\n'):
        if not line.strip():
            continue
        if MOBA_SECTION.fullmatch(line):
            if line in sections:
                raise ValueError(MOBA_ERROR)
            sections.add(line)
            metadata.clear()
            group = ''
            continue
        name, sep, value = line.partition('=')
        if not sections or not sep or line.startswith('[') and ']=' not in line:
            raise ValueError(MOBA_ERROR)
        if name in ('SubRep', 'ImgNum'):
            if name in metadata or 'rows' in metadata:
                raise ValueError(MOBA_ERROR)
            metadata.add(name)
            if name == 'SubRep':
                # Bound shared metadata before reusing it for every session.
                group = value if _metadata(value, 64) else '\0'
            elif not re.fullmatch(r'[0-9]+', value):
                raise ValueError(MOBA_ERROR)
        else:
            metadata.add('rows')
            yield _moba_row(name, value, group)


def _bounded(rows):
    result = []
    for row in rows:
        if len(result) >= HOSTS:
            raise ValueError('Допустимо до 4096 профилей.')
        result.append(row)
    if not result:
        raise ValueError('Нет профилей для импорта в выбранном файле.')
    return result


def parse_sources(data: bytes) -> tuple[str, list[Candidate]]:
    registry = data.startswith(b'\xff\xfe')
    text = _decode(data, registry=registry)
    # Choose one grammar. Once identified, a malformed export must not fall through.
    first = next((s for s in map(str.strip, text.split('\n')) if s and not s.startswith('#')), '')
    if registry or first in REG_HEADERS:
        return 'PuTTY', _bounded(_putty(text))
    if MOBA_SECTION.fullmatch(first):
        return 'MobaXterm', _bounded(_moba(text))
    if ',' in first and any(field.strip('"').lower() == 'host' for field in first.split(',')):
        return 'CSV', _bounded(_csv(text))
    if re.search(r'(?m)^(?:profiles|groups|encrypted)[ \t]*:', text):
        from vp_tabby import parse
        return 'Tabby', _bounded(_source(*fields) for fields in parse(text))
    if re.search(r'(?im)^[ \t]*host(?:[ \t=]|$)', text):
        return 'OpenSSH', _openssh(text)
    raise ValueError('Не удалось определить формат файла SSH.')


def _read_darwin(path):
    from vp_export import darwin_directory, darwin_mount

    if not path.name or '..' in path.parts:
        raise ValueError('Некорректный путь.')
    with darwin_directory(str(path.parent)) as (parent, mount):
        # Refuse special files before opening. Recheck the descriptor before
        # reading: the directory entry could have changed since lstat.
        before = os.lstat(path.name, dir_fd=parent)
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= LIMIT:
            raise ValueError('Проверьте тип и размер файла.')
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(path.name, flags, dir_fd=parent)
        with os.fdopen(fd, 'rb') as source:
            opened = os.fstat(fd)
            if (not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened)
                    or darwin_mount(fd) != mount):
                raise ValueError('Файл заменён.')
            data = source.read(before.st_size + 1)
            after = os.fstat(fd)
            if (len(data) != before.st_size or before.st_size != after.st_size
                    or before.st_mtime_ns != after.st_mtime_ns or before.st_ctime_ns != after.st_ctime_ns):
                raise ValueError('Файл изменился.')
            return data


def _read_local(path):
    if sys.platform == 'darwin':
        return _read_darwin(path)
    if sys.platform == 'win32':  # Offline parser tests on the Windows build host.
        return _read_book(path, LIMIT)
    if sys.platform != 'linux':
        raise ValueError('Не удалось проверить локальный файл.')
    # GTK's local-only chooser can still return a path through a symlink or
    # a network mount. Pin each component and inspect the leaf before any read.
    from vp_export import local_mount, mount_id

    if '..' in path.parts or not path.name:
        raise ValueError('Некорректный путь.')
    with open('/proc/self/mountinfo', 'rb') as mounts:
        lines = mounts.readlines()
    fd = None
    try:
        for i, part in enumerate(path.parts):
            flags = os.O_PATH | os.O_NOFOLLOW
            if i + 1 < len(path.parts):
                flags |= os.O_DIRECTORY
            parent = fd
            fd = os.open(part, flags, dir_fd=parent)
            if parent is not None:
                os.close(parent)
            local_mount(mount_id(fd), lines)
        assert fd is not None
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= LIMIT:
            raise ValueError('Проверьте тип и размер файла.')

        # Reopen the pinned inode, not a possibly exchanged name in its parent.
        def pinned(_name, flags):
            return os.open(f'/proc/self/fd/{fd}', flags | os.O_NONBLOCK)

        with open(path, 'rb', opener=pinned) as source:
            if not os.path.samestat(before, os.fstat(source.fileno())):
                raise ValueError('Файл заменён.')
            data = source.read(before.st_size + 1)
            after = os.fstat(source.fileno())
            if (len(data) != before.st_size or before.st_size != after.st_size
                    or before.st_mtime_ns != after.st_mtime_ns or before.st_ctime_ns != after.st_ctime_ns):
                raise ValueError('Файл изменился.')
        return data
    finally:
        if fd is not None:
            os.close(fd)


def _read_source(path):
    path = Path(path)
    if not path.is_absolute() or str(path).startswith(("//", "\\\\")):
        raise ValueError("Выберите локальный файл профилей SSH.")
    try:
        data = _read_local(path)
    except (OSError, ValueError):
        data = None
    if data is None:
        raise ValueError("Нужен обычный локальный файл до 1 МиБ. Ссылки и сетевые папки не поддерживаются.")
    return data


def read_config(path):
    return parse_config(_read_source(path))


def read_sources(path):
    return parse_sources(_read_source(path))


class Preview:
    """One read-only projection of a manager snapshot, until explicit save."""

    def __init__(self, book, candidates, format_name="OpenSSH"):
        self.book = book
        self.snapshot = book.snapshot
        self.before = tuple(book.items)
        self.format_name = format_name
        self.groups = book.groups()
        if format_name in ("OpenSSH", "PuTTY"):
            self.groups = [format_name] + [g for g in self.groups if g != format_name]
            self.destinations = [*self.groups, ""]
        else:
            self.destinations = [None, *self.groups, ""]
        # Only the index decides the destination. A real group may have either label.
        self.group_labels = ["Из файла" if g is None else g or "Без группы" for g in self.destinations]
        names = {p.name.lower() for p in self.before}
        addresses = {p.endpoint.identity for p in self.before}
        self.rows = []
        self.allowed = set()
        self.defaults = set()
        for i, row in enumerate(candidates):
            if row.status in ("new", "key") and row.endpoint:
                name, address = row.name.lower(), row.endpoint.identity
                if name in names or address in addresses:
                    row = Candidate(row.name, row.endpoint, "duplicate", "Такое имя или адрес уже есть. Профиль не заменится.", row.group)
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

    def destination(self, row, index):
        if type(index) is not int or not 0 <= index < len(self.destinations):
            raise ValueError("Выберите группу для импорта.")
        group = self.destinations[index]
        return row.group if group is None else group

    def save(self, group):
        if self.snapshot != self.book.snapshot or self.before != tuple(self.book.items):
            raise ValueError("Профили изменены. Откройте менеджер заново.")
        if not self.selected or not self.selected <= self.allowed:
            raise ValueError("Проверьте выбранные профили и группу.")
        # Legacy OpenSSH callers pass a literal group, never a translated label.
        if isinstance(group, str):
            if group not in self.groups:
                raise ValueError("Выберите группу для импорта.")
            group = self.destinations.index(group)
        saved = [SSHProfile(row.endpoint, row.name, self.destination(row, group)) for i, row in enumerate(self.rows)
                 if i in self.selected and row.endpoint]
        # Same directory lock, stale snapshot check and single replace as a manual edit.
        self.book._write(self.book.items + saved, self.book.view)
        return self.book.items[len(self.before):]
