"""Bounded in-memory UTF-8 documents over an existing SFTP master only."""

import posixpath as path
import secrets
import stat
import struct
import threading
from codecs import BOM_UTF8
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from typing import NamedTuple

import vp_sftp as s
from vp_sessions import identity

LIMIT = 1 << 20


def decode(raw):
    if len(raw) > LIMIT or b'\0' in raw:
        raise ValueError('Not a small text file')
    text = raw.decode('utf-8-sig')
    if '\r\n' in text and '\n' not in text.replace('\r\n', ''):
        text = text.replace('\r\n', '\n')
    if '\r' in text:
        raise ValueError('Mixed or unsupported line endings')
    return text


def encode(original, text):
    if len(text) > LIMIT or '\r' in text or '\0' in text:
        raise ValueError('Invalid draft')
    if b'\r\n' in original:
        text = text.replace('\n', '\r\n')
    result = text.encode('utf-8-sig' if original.startswith(BOM_UTF8) else 'utf-8')
    if len(result) > LIMIT:
        raise ValueError('Draft too large')
    return result


def differences(server, draft):
    """Only a short preview; bound SequenceMatcher even on repeated blank lines."""
    from difflib import SequenceMatcher

    left, right = server.split('\n'), draft.split('\n')
    start = 0
    while start < min(len(left), len(right)) and left[start] == right[start]:
        start += 1
    end, other = len(left), len(right)
    while min(end, other) > start and left[end - 1] == right[other - 1]:
        end -= 1
        other -= 1
    a, b = left[start:min(end, start + 512)], right[start:min(other, start + 512)]
    rows = []
    for tag, i, j, k, m in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == 'equal':
            continue
        for offset in range(max(j - i, m - k)):
            for sign, lines, pos, stop in [('−', a, i + offset, j), ('+', b, k + offset, m)]:
                if pos < stop:
                    line = lines[pos]
                    rows.append((sign, start + pos + 1, line if len(line) <= 512 else line[:511] + '…'))
                    if len(rows) == 100:
                        return rows + [('…', 0, 'Показаны первые 100 строк отличий')]
    if max(end, other) > start + 512:
        rows.append(('…', 0, 'Показан первый фрагмент отличий'))
    return rows


class Metadata(NamedTuple):
    mode: int
    size: int
    modified: int
    uid: int
    gid: int


@dataclass(frozen=True)
class Document:
    meta: Metadata
    raw: bytes = field(repr=False)

    @property
    def text(self):
        return decode(self.raw)


def _info(side, name, handle=None):
    op, arg = (s._FSTAT, handle) if handle is not None else (s._LSTAT, s._string(name))
    return Metadata(*side.call(op, arg, s._ATTRS).attrs(owner=True))


def _snapshot(side, name):
    s._directory(side, path.dirname(name), side.cancel)
    info = _info(side, name)
    if not stat.S_ISREG(info.mode) or info.mode & 0o7000 or info.size > LIMIT:
        raise ValueError('Unsafe file')
    with side.open(name) as handle:
        if _info(side, name, handle) != info or side.realpath(name) != name:
            raise OSError('File changed during open')
        raw = side.read(handle, 0, info.size) if info.size else b''
        eof = side.call(s._READ, handle + struct.pack('>QI', info.size, 1), s._DATA)
        if eof is not None or len(raw) != info.size or _info(side, name, handle) != info:
            raise OSError('File changed during read')
    if _info(side, name) != info:
        raise OSError('File changed during close')
    return Document(info, raw)


class Recovery(OSError):
    """The destination may have changed. Never label this an untouched conflict."""

    def __init__(self, backup):
        super().__init__('Check remote destination and backup')
        self.backup = backup


class Changed(Exception):
    def __init__(self, current):
        super().__init__('Remote file changed')
        self.current = current


def _compare(side, name, original):
    current = _snapshot(side, name)
    if current != original:
        raise Changed(current)


class File:
    """Immutable route: no profile lookup, local fallback or new SSH connection."""

    def __init__(self, argv, pin, name):
        if not argv or not pin or not path.isabs(name) or not s._safe(path.basename(name)):
            raise ValueError('Expected remote file')
        self.argv = tuple(argv)
        self.socket, self.expected = pin
        if self.argv[self.argv.index('-S') + 1] != self.socket or self.argv[-1] != 'sftp':
            raise ValueError('Wrong SSH channel')
        self.name = name

    def check(self):
        if identity(self.socket) != self.expected:
            raise ConnectionError('SSH session changed')

    @contextmanager
    def channel(self):
        self.check()
        with s._side(self.argv, threading.Event()) as side:
            self.check()
            yield side

    def load(self):
        with self.channel() as side:
            doc = _snapshot(side, self.name)
            decode(doc.raw)
            self.check()
            return doc

    def copy(self, original, text):
        target = self.name + '.mine'
        if not s._safe(path.basename(target)):
            raise ValueError('Copy name too long')
        with self.channel() as side:
            s._directory(side, path.dirname(target), side.cancel)
            s._absent(side, [target])
            with self.stage(side, encode(original.raw, text)) as (name, doc):
                s._absent(side, [target])
                # The absence probe takes a round trip. A substituted link
                # must never reach RENAME (even when it points to equal bytes).
                if _snapshot(side, name) != doc:
                    raise OSError('Copy stage changed')
                self.check()
                side.publish(name, target)
                _compare(side, target, doc)
        return doc

    @contextmanager
    def stage(self, side, raw, original=None):
        directory = path.join(path.dirname(self.name), '.vp-edit-' + secrets.token_hex(16))
        name = directory + '/new'
        self.check()
        side.mkdir(directory, 0o700)
        info = None
        try:
            if side.lstat(directory)[0] != stat.S_IFDIR | 0o700:
                raise PermissionError('Insecure staging directory')
            with side.open(name, True) as handle:
                info = _info(side, name, handle)
                if info.mode != stat.S_IFREG | 0o600 or info.size:
                    raise PermissionError('Unsafe staging permissions')
                if original and (info.uid, info.gid) != (original.meta.uid, original.meta.gid):
                    raise PermissionError('Unsafe staging owner')
                if raw:
                    side.write(handle, 0, raw)
                if original:
                    # SSH_FXP_FSETSTAT: only ordinary mode bits, never chown/set-id.
                    side.call(10, handle + s._uint(4) + s._uint(original.meta.mode & 0o777))
                final = _info(side, name, handle)
            expected = original.meta if original else info
            if (final.mode, final.uid, final.gid) != (expected.mode, expected.uid, expected.gid):
                raise PermissionError('Metadata mismatch')
            staged = Document(final, raw)
            if _snapshot(side, name) != staged:
                raise OSError('Stage changed')
            yield name, staged
            info = None
        finally:
            with suppress(OSError, ValueError):
                if info and side.lstat(directory)[0] == stat.S_IFDIR | 0o700:
                    try:
                        current = _snapshot(side, name)
                    except FileNotFoundError:
                        pass
                    else:
                        if raw.startswith(current.raw) and current.meta.uid == info.uid:
                            side.remove(name)
                side.rmdir(directory)

    def save(self, original, text):
        raw = encode(original.raw, text)
        with self.channel() as side:
            _compare(side, self.name, original)
            if not original.meta.mode & stat.S_IWUSR:
                raise PermissionError('Read only')
            # Check write access without truncating, creating or writing.
            with side.handle(s._OPEN, s._string(self.name) + s._uint(2) + s._uint(0)) as handle:
                if _info(side, self.name, handle) != original.meta:
                    raise PermissionError('Metadata mismatch')
            with self.stage(side, raw, original) as (stage, staged):
                if side.lstat(path.dirname(stage))[0] != stat.S_IFDIR | 0o700:
                    raise PermissionError('Staging directory changed')
                _compare(side, self.name, original)
                self.check()
                backup = path.dirname(stage) + '/old'
                try:
                    side.publish(self.name, backup)
                except OSError as exc:
                    # The server may have moved the file but lost the reply.
                    raise Recovery(backup) from exc
                try:
                    if _snapshot(side, stage) != staged:
                        raise OSError('Stage changed')
                    _compare(side, backup, original)
                    if _info(side, stage) != staged.meta:
                        raise OSError('Stage metadata changed')
                    self.check()
                    side.publish(stage, self.name)
                except Exception:
                    try:
                        if not stat.S_ISREG(side.lstat(backup)[0]):
                            raise OSError('Unsafe backup')
                        s._absent(side, [self.name])
                        side.publish(backup, self.name)
                    except (OSError, ValueError) as exc:
                        raise Recovery(backup) from exc
                    raise
                try:
                    _compare(side, self.name, staged)
                    _compare(side, backup, original)
                    side.remove(backup)
                except (Changed, OSError, ValueError) as exc:
                    raise Recovery(backup) from exc
                return staged
