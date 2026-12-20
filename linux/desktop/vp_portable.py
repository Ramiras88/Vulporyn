"""VPD1: a narrow projection, never a copy of the user's config directory."""

from __future__ import annotations

import os
import re
import stat
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

from vp_core import (DEFAULT_KEYS, ENVIRONMENTS, PROFILE_COLORS, Endpoint, SSHBook,
                     SSHProfile, Shortcuts, _read_book, _validate_keys)

LIMIT = 8 * 1024 * 1024
FILENAME = 'vulporyn.vp1'
EDITORS = ('inline', 'wide')
FILTERS = ('row', 'left')
LOGS = ('off', 'text', 'accent')
COLORS = tuple(PROFILE_COLORS)
ENVS = tuple(ENVIRONMENTS)
INVALID = 'Недопустимые переносные данные.'


@dataclass(frozen=True)
class State:
    items: tuple = ()
    editor: str = 'inline'
    filters: str = 'row'
    log: str = 'text'
    view: str = 'palette'
    overrides: tuple = ()


def _overrides(mapping):
    _validate_keys(mapping, 'drawer')
    return tuple((k, mapping[k]) for k, v in DEFAULT_KEYS.items() if mapping[k] != v)


def export(book, keys, editor, filters, log, mask):
    if not mask & 13 or mask & ~15:
        raise ValueError('Выберите данные для копии.')
    items = []
    if mask & 1:
        for p in book.items:
            items.append(SSHProfile(p.endpoint, p.name, p.group if mask & 2 else '',
                                    favorite=p.favorite if mask & 2 else False,
                                    color=(p.color or 'jade') if mask & 2 else 'jade',
                                    tags=p.tags if mask & 2 else (),
                                    environment=p.environment if mask & 2 or p.guard else '', guard=p.guard))
    appearance = (editor, filters, log, book.view) if mask & 4 else ('inline', 'row', 'text', 'palette')
    return State(tuple(items), *appearance, _overrides(keys.mapping) if mask & 8 else ())


def encode(state):
    if len(state.items) > SSHBook.max_profiles:
        raise ValueError(INVALID)
    lines: list[tuple[str, ...]] = [('VPD1', str(EDITORS.index(state.editor)), str(FILTERS.index(state.filters)),
              str(LOGS.index(state.log)), str(SSHBook.views.index(state.view)))]
    seen = set()
    for p in state.items:
        if p.auth != 'auto' or p.key or p.retry or p.endpoint.identity in seen:
            raise ValueError(INVALID)
        seen.add(p.endpoint.identity)
        row = ('H', p.name, p.label, p.group, str(COLORS.index(p.color or 'jade')),
               str(int(p.favorite)), str(ENVS.index(p.environment)), ' '.join(p.tags))
        if p.note or p.guard or p.last_seen:
            row += (p.note.encode('utf-8').hex(), str(int(p.guard)), str(p.last_seen))
        lines.append(row)
    if _overrides({**DEFAULT_KEYS, **dict(state.overrides)}) != state.overrides:
        raise ValueError(INVALID)
    lines.extend(('K', cmd, key) for cmd, key in state.overrides)
    data = ''.join('\t'.join(row) + '\n' for row in lines).encode('utf-8')
    if len(data) > LIMIT:
        raise ValueError('Размер данных превышает 8 МиБ.')
    return data


def _choice(value, choices):
    if value not in tuple(map(str, range(len(choices)))):
        raise ValueError(INVALID)
    return choices[int(value)]


def decode(data):
    if not data.endswith(b'\n') or len(data) > LIMIT or data.count(b'\n') > 1 + SSHBook.max_profiles + 64:
        raise ValueError(INVALID)
    lines = data[:-1].decode('utf-8').split('\n')
    kind, editor, filters, log, view = lines[0].split('\t', 4)
    if kind != 'VPD1':
        raise ValueError(INVALID)
    items, seen, changes = [], set(), {}
    for line in lines[1:]:
        row = line.split('\t', 11)
        if row[0] == 'H' and not changes and len(items) < SSHBook.max_profiles:
            if len(row) not in (8, 11):
                raise ValueError(INVALID)
            _, name, address, group, color, favorite, environment, tags = row[:8]
            note, guard, last_seen = '', False, 0
            if len(row) == 11:
                raw, flag, timestamp = row[8:]
                if (len(raw) > 3072 or not re.fullmatch('[0-9a-f]*', raw) or len(raw) % 2
                        or not re.fullmatch('0|[1-9][0-9]{0,9}', timestamp)):
                    raise ValueError(INVALID)
                try:
                    note = bytes.fromhex(raw).decode('utf-8')
                except UnicodeError:
                    raise ValueError(INVALID) from None
                guard = _choice(flag, (False, True))
                last_seen = int(timestamp)
            if len(address) > 342 or len(tags) > 395:
                raise ValueError(INVALID)
            endpoint = Endpoint.parse(address)
            if endpoint.identity in seen:
                raise ValueError(INVALID)
            seen.add(endpoint.identity)
            items.append(SSHProfile(endpoint, name, group, color=_choice(color, COLORS),
                                    favorite=_choice(favorite, (False, True)),
                                    environment=_choice(environment, ENVS),
                                    note=note, guard=guard, last_seen=last_seen,
                                    tags=tuple(tags.split(' ')) if tags else ()))
        elif row[0] == 'K' and len(changes) < 64:
            _, cmd, key = row
            if cmd not in DEFAULT_KEYS or cmd in changes or key == DEFAULT_KEYS[cmd]:
                raise ValueError(INVALID)
            changes[cmd] = key
        else:
            raise ValueError(INVALID)
    return State(tuple(items), _choice(editor, EDITORS), _choice(filters, FILTERS),
                 _choice(log, LOGS), _choice(view, SSHBook.views),
                 _overrides({**DEFAULT_KEYS, **changes}))


CHANGED = 'Папка недоступна или изменена. Откройте её заново.'
OCCUPIED = 'Папка не пуста. Выберите другую папку.'


def _validate_folder(folder, expected=None):
    if not folder.is_absolute() or folder.resolve(strict=True) != folder:
        raise ValueError(CHANGED)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or (expected and not os.path.samestat(info, expected)):
        raise ValueError(CHANGED)
    return info


@contextmanager
def _locked(folder, expected=None):
    # Pin all I/O to the opened directory, even if a mount is detached or
    # replaced mid-save. Release between operations so USB media can unmount.
    info = _validate_folder(folder, expected)
    if os.name == 'nt':  # Offline format/storage tests on the Windows development host.
        yield folder, info, None
        return
    import fcntl

    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if not os.path.samestat(info, os.fstat(fd)):
            raise ValueError(CHANGED)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield Path('/proc/self/fd') / str(fd), info, fd
        _validate_folder(folder, info)
    finally:
        os.close(fd)


def _snapshot(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(INVALID)
    blob = _read_book(path, LIMIT + 64)
    after = path.lstat()
    if (not blob or not os.path.samestat(info, after) or after.st_nlink != 1
            or info.st_ctime_ns != after.st_ctime_ns or len(blob) != after.st_size):
        raise ValueError(CHANGED)
    return info.st_dev, info.st_ino, info.st_ctime_ns, blob


def _publish_new(tmp, path):
    if os.name == 'nt':
        os.rename(tmp, path)  # Windows rename refuses an existing target.
        return
    # RENAME_NOREPLACE works on removable filesystems without hard links.
    import ctypes

    rename = getattr(ctypes.CDLL(None, use_errno=True), 'renameat2', None)
    if rename is None:
        os.link(tmp, path)
        tmp.unlink()
    elif rename(-100, os.fsencode(tmp), -100, os.fsencode(path), 1):
        raise OSError(ctypes.get_errno(), 'Не удалось создать копию.')


def _empty(root, ignore=None):
    with os.scandir(root) as entries:
        if any(entry.name != ignore for entry in entries):
            raise ValueError(OCCUPIED)


def _write(folder, blob, expected=None, before=None):
    with _locked(folder, expected) as (root, info, directory):
        path = root / FILENAME
        if before is None:
            _empty(root)
        elif _snapshot(path) != before:
            raise ValueError(CHANGED)
        fd, name = tempfile.mkstemp(prefix='.vp-', dir=root)
        tmp = Path(name)
        own = os.fstat(fd)
        try:
            with os.fdopen(fd, 'wb') as out:
                out.write(blob)
                out.flush()
                os.fsync(out.fileno())
            if not os.path.samestat(own, tmp.lstat()) or _snapshot(tmp)[-1] != blob:
                raise ValueError(CHANGED)
            _validate_folder(folder, info)
            if before is None:
                _empty(root, tmp.name)
                _publish_new(tmp, path)
            else:
                if _snapshot(path) != before:
                    raise ValueError(CHANGED)
                os.replace(tmp, path)
            if directory is not None:
                os.fsync(directory)
            after = _snapshot(path)
            if after[-1] != blob:
                raise ValueError(CHANGED)
            return after
        finally:
            try:
                if os.path.samestat(own, tmp.lstat()):
                    tmp.unlink()
            except FileNotFoundError:
                pass


def create(folder, state, password, *, selected=None):
    from vp_portable_crypto import seal

    folder = Path(folder)
    parent = _validate_folder(folder.parent)
    try:
        existing = _validate_folder(folder, selected)
    except FileNotFoundError:
        if selected is not None:
            raise ValueError(CHANGED) from None
        existing = None
    blob = seal(encode(state), password)
    if existing is None:
        # A new leaf only. Never recreate missing parents or a selected mount.
        _validate_folder(folder.parent, parent)
        folder.mkdir(mode=0o700)
        existing = _validate_folder(folder)
        _validate_folder(folder.parent, parent)
    _write(folder, blob, existing)


def protected(folder):
    from vp_portable_crypto import encrypted

    with _locked(Path(folder)) as (root, _, _fd):
        return encrypted(_snapshot(root / FILENAME)[-1])


def attach(folder, password):
    from vp_portable_crypto import unseal

    folder = Path(folder)
    with _locked(folder) as (root, info, _fd):
        before = _snapshot(root / FILENAME)
        state = decode(unseal(before[-1], password))
        return Session(folder, info, before, state, password)


class Session:
    def __init__(self, folder, info, before, state, password):
        self.folder, self._info, self._before = folder, info, before
        self.state, self._password = state, password
        self.key_view = 'drawer'
        self._temporary = {}
        self.closed = False

    def close(self):
        self.closed = True
        self._password = None
        self._temporary.clear()

    def temporary(self, name):
        if self.closed:
            raise ValueError(CHANGED)
        return self._temporary.get(name)

    def remember(self, name, previous, data):
        if self.temporary(name) != previous:
            raise ValueError('Список изменился. Откройте его заново.')
        self._temporary[name] = data

    def book(self):
        return PortableBook(self)

    def keys(self):
        return PortableShortcuts(self)

    def change(self, **fields):
        from vp_portable_crypto import seal

        if self.closed:
            raise ValueError(CHANGED)
        state = replace(self.state, **fields)
        blob = seal(encode(state), self._password)
        try:
            self._before = _write(self.folder, blob, self._info, self._before)
        except OSError as exc:
            raise ValueError('Копия не сохранена. Проверьте диск и откройте папку заново.') from exc
        self.state = state


class PortableBook(SSHBook):
    """Keep the manager's snapshot/preview semantics without any local paths."""

    def __init__(self, session):
        self.session = session
        self.items, self.view = list(session.state.items), session.state.view
        self.snapshot = (session.state.items, self.view)

    def _write(self, items, view):
        if self.snapshot != (self.session.state.items, self.session.state.view):
            raise ValueError(CHANGED)
        items = [p if p.color else replace(p, color='jade') for p in items]
        self.session.change(items=tuple(items), view=view)
        self.items, self.view = items, view
        self.snapshot = (tuple(items), view)


class PortableShortcuts(Shortcuts):
    def __init__(self, session):
        self.session = session
        self.view = session.key_view  # The editor's own presentation is window-only.
        self.mapping = {**DEFAULT_KEYS, **dict(session.state.overrides)}
        self.index = _validate_keys(self.mapping, self.view)

    def _commit(self, mapping, view):
        index = _validate_keys(mapping, view)
        if _overrides(self.mapping) != self.session.state.overrides:
            raise ValueError(CHANGED)
        if mapping != self.mapping:
            self.session.change(overrides=_overrides(mapping))
        self.session.key_view = self.view = view
        self.mapping, self.index = mapping, index


def ssh_commands(profile, socket):
    # Explicit, interactive managed login only. No local identities or agent;
    # use a hashed trust file scoped to this window's private runtime directory.
    if getattr(profile, 'auth', 'auto') != 'auto':
        raise ValueError(INVALID)
    shell, files = profile.commands(socket)
    trust = str(PurePosixPath(socket).with_name('known_hosts'))
    options = ('IdentityAgent=none', 'IdentityFile=none', 'PubkeyAuthentication=no',
               'HostbasedAuthentication=no', 'GSSAPIAuthentication=no',
               'UserKnownHostsFile=' + trust, 'HashKnownHosts=yes')
    for args in (shell, files):
        args[1:1] = [arg for option in options for arg in ('-o', option)]
    return shell, files
