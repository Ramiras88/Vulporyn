"""Synchronous file panels. Use trusted trees: SFTP v3 cannot pin parent dirs."""

import errno
import hashlib
import io
import os
import posixpath
import secrets
import stat
import struct
import subprocess
import threading
import time
from collections import deque
from contextlib import ExitStack, closing, contextmanager, suppress
from itertools import islice

_LIMIT = 20000
_CHUNK = 32768
_WINDOW = 32
_PACKET = 1024 * 1024
_TIMEOUT = 30
_INIT, _VERSION, _OPEN, _CLOSE, _READ, _WRITE, _LSTAT, _FSTAT = range(1, 9)
_OPENDIR, _READDIR, _REMOVE, _MKDIR, _RMDIR, _REALPATH = range(11, 17)
_RENAME = 18
_STATUS, _HANDLE, _DATA, _NAME, _ATTRS = range(101, 106)
_EXTENDED, _EXTENDED_REPLY = 200, 201
_LIMITS = b"limits@openssh.com"
_POSIX_RENAME = b"posix-rename@openssh.com"


class _OpenLimit(OSError):
    """An explicit handle limit during OPEN, before writing or publishing anything."""

    capacity = 0


def _check(cancel):
    if cancel.is_set():
        raise InterruptedError("Transfer cancelled")
    if getattr(cancel, "disconnected", False):
        raise ConnectionError("Связь прервалась")


def _safe(name):
    return (
        isinstance(name, str)
        and name not in ("", ".", "..")
        and name.isprintable()
        and not any(c in name for c in "/\\:")
        and len(name.encode("utf-8")) <= 255
    )


def _attrs(info):
    if (
        os.name == "nt"
        and getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        return stat.S_IFLNK, 0
    return info.st_mode, info.st_size


class _Local:
    path = os.path
    realpath = staticmethod(os.path.realpath)

    def address(self, path):
        return path, None

    def open(self, path, write=False):
        filename, dir_fd = self.address(path)

        def opener(name, flags):
            flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            return os.open(name, flags, 0o600, dir_fd=dir_fd)

        return open(filename, "xb" if write else "rb", opener=opener)

    @staticmethod
    def fstat(handle):
        return _attrs(os.fstat(handle.fileno()))

    @staticmethod
    def read(handle, offset, length):
        return handle.read(length)

    @staticmethod
    def write(handle, offset, data):
        if handle.write(data) != len(data):
            raise OSError("Incomplete local write")

    @staticmethod
    def lstat(path):
        return _attrs(os.lstat(path))

    @staticmethod
    def scan(path):
        with os.scandir(path) as items:
            for item in items:
                yield item.name, *_attrs(item.stat(follow_symlinks=False))


class _LocalDestination(_Local):
    """Remember selected directories, not just their names, across conflict prompts."""

    local_pin = None

    def __init__(self):
        self.directories = {}
        self.anchors = {}
        self.pins = {}
        self.stages = {}
        self.stack = ExitStack()

    def close(self):
        try:
            self.release_window()
        finally:
            while self.anchors:
                os.close(self.anchors.popitem()[1])

    def release_window(self):
        self.stack.close()
        self.pins.clear()

    def _remember(self, path, info):
        if not stat.S_ISDIR(_attrs(info)[0]):
            raise NotADirectoryError(f"Link or not a directory: {path}")
        identity = info.st_dev, info.st_ino
        if self.directories.setdefault(path, identity) != identity:
            raise OSError(f"Destination directory changed: {path}")

    @contextmanager
    def walk(self, directory, cancel=None):
        # Walk one component at a time: O_NOFOLLOW applies only to the last
        # component, and joining the entire path can exceed PATH_MAX.
        drive, rest = os.path.splitdrive(directory)
        path = drive + os.sep
        initial = not self.directories
        fd = temporary = None
        try:
            for name in (path, *filter(None, rest.split(os.sep))):
                if cancel is not None:
                    _check(cancel)
                path = os.path.join(path, name)
                if os.name == "nt":
                    # Win32 offline tests have no dir_fd. Check reparse points too.
                    info = os.lstat(path)
                elif path in self.anchors:
                    # Check each component without reopening the job's base per file.
                    info = os.lstat(name, dir_fd=fd)
                    fd = self.anchors[path]
                else:
                    flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW
                    fd = os.open(name, flags, dir_fd=fd)
                    if temporary is not None:
                        os.close(temporary)
                        temporary = None
                    # Always pin the selected root, even for unusually deep paths.
                    if initial and (len(self.anchors) < _WINDOW or path == directory):
                        self.anchors[path] = fd
                    else:
                        temporary = fd
                    if self.local_pin:
                        from vp_export import check_directory

                        check_directory(path, fd, self.local_pin)
                    info = os.fstat(fd)
                self._remember(path, info)
            yield fd
        finally:
            if temporary is not None:
                os.close(temporary)

    def address(self, path):
        directory, name = os.path.split(path)
        if directory not in self.pins:
            # A preflight may visit thousands of directories, but a write
            # window never needs more than _WINDOW distinct parents.
            if len(self.pins) >= _WINDOW:
                self.release_window()
            self.pins[directory] = self.stack.enter_context(self.walk(directory))
        elif os.name == "nt":
            with self.walk(directory):
                pass
        fd = self.pins[directory]
        return (name if fd is not None else path), fd

    def recheck(self):
        # Once per parent, not per chunk or file in a pipelined download.
        # Never replace the pins: cleanup must still use the original parents.
        for directory in self.pins:
            with self.walk(directory):
                pass

    def info(self, path):
        name, fd = self.address(path)
        info = os.lstat(name, dir_fd=fd)
        if stat.S_ISDIR(_attrs(info)[0]):
            # Snapshot even an empty merge candidate *before* asking the user.
            self._remember(path, info)
        return info

    def lstat(self, path):
        return _attrs(self.info(path))

    def mkdir(self, path, mode):
        name, fd = self.address(path)
        os.mkdir(name, mode, dir_fd=fd)
        self._remember(path, os.lstat(name, dir_fd=fd))

    def rmdir(self, path):
        name, fd = self.address(path)
        self._remember(path, os.lstat(name, dir_fd=fd))
        os.rmdir(name, dir_fd=fd)

    def open(self, path, write=False):
        handle = super().open(path, write)
        try:
            if write:
                self.stages[path] = os.fstat(handle.fileno())
            return handle
        except BaseException:
            handle.close()
            raise

    def _owned(self, stage):
        name, fd = self.address(stage)
        info = os.lstat(name, dir_fd=fd)
        if not stat.S_ISREG(_attrs(info)[0]) or not os.path.samestat(info, self.stages[stage]):
            raise OSError(f"Temporary file changed: {stage}")
        return name, fd

    def remove(self, stage):
        name, fd = self._owned(stage)
        os.unlink(name, dir_fd=fd)
        del self.stages[stage]

    def publish(self, stage, target, *, replace=False):
        if os.path.dirname(stage) != os.path.dirname(target):
            raise OSError("Temporary file outside destination")
        name, fd = self._owned(stage)
        out = os.path.basename(target) if fd is not None else target
        if replace:
            os.replace(name, out, src_dir_fd=fd, dst_dir_fd=fd)
            del self.stages[stage]
        else:
            # Atomic no-replace. Both names are relative to the same pinned parent.
            os.link(name, out, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            self.remove(stage)


def _uint(n):
    return struct.pack(">I", n)


def _string(value):
    if isinstance(value, str):
        value = value.encode("utf-8")
    return _uint(len(value)) + value


class _Packet(io.BytesIO):
    def take(self, n):
        data = self.read(n)
        if len(data) != n:
            raise OSError("Truncated SFTP packet")
        return data

    def uint(self):
        return int.from_bytes(self.take(4), "big")

    def string(self):
        return self.take(self.uint())

    def attrs(self, detailed=False, *, owner=False):
        flags = self.uint()
        if flags & ~0x8000000F:
            raise OSError("Invalid SFTP v3 attributes")
        size = int.from_bytes(self.take(8), "big") if flags & 1 else None
        ownership = (self.uint(), self.uint()) if flags & 2 else None
        mode = self.uint() if flags & 4 else 0
        modified = None
        if flags & 8:
            self.uint()
            modified = self.uint()
        if flags & 0x80000000:
            for _ in range(self.uint()):
                self.string()
                self.string()
        if owner:
            if ownership is None or modified is None or size is None or not mode:
                raise OSError("Missing SFTP file metadata")
            return mode, size, modified, *ownership
        return (mode, size, modified) if detailed else (mode, size)

    def name(self):
        name = self.string().decode("utf-8", "surrogateescape")
        self.string()  # human-readable longname, never parsed
        return name, *self.attrs()


class _Remote:
    """One SSH child per side. Group independent requests, never their dependencies."""

    path = posixpath

    def __init__(self, process, cancel):
        self.process, self.cancel = process, cancel
        self.seq = 0
        self.has_limits = False
        self.can_replace = False
        self.deadline = None
        self.done = threading.Event()

    def watch(self):
        while not self.done.wait(0.05):
            deadline = self.deadline
            if deadline and time.monotonic() > deadline:
                if self.deadline != deadline:
                    continue
                self.process.kill()
                return
            # Let a normal reply finish so we can remove our staging file.
            if (
                deadline
                and self.cancel.is_set()
                and not self.done.wait(0.25)
                and self.deadline == deadline
            ):
                self.process.kill()
                return

    def exchange(self, request=None):
        # A supplied buffer contains framed requests. None drains the next reply.
        self.deadline = time.monotonic() + _TIMEOUT
        try:
            if request is not None:
                self.process.stdin.write(request)
                self.process.stdin.flush()
            header = self.process.stdout.read(4)
            if len(header) != 4:
                raise ConnectionError("SSH disconnected: check host key, login and SFTP subsystem")
            length = int.from_bytes(header, "big")
            if not 5 <= length <= _PACKET:
                raise OSError("Invalid SFTP packet size")
            data = self.process.stdout.read(length)
            if len(data) != length:
                raise ConnectionError("Incomplete SFTP packet")
            return _Packet(data)
        except OSError as error:
            _check(self.cancel)
            if time.monotonic() >= self.deadline:
                raise TimeoutError("SFTP request timed out") from error
            raise
        finally:
            self.deadline = None

    def call(self, op, args, expected=_STATUS):
        return self.batch(op, [args], expected)[0]

    def batch(self, op, requests, expected, *, missing_ok=False, ack=None):
        """Drain the entire window before raising a server error or closing a handle."""
        if not 1 <= len(requests) <= _WINDOW:
            raise ValueError("Bad SFTP window")
        # CLOSE, stage verification and removal must still work on cancellation.
        if op not in (_CLOSE, _LSTAT, _REMOVE, _RMDIR):
            _check(self.cancel)
        pending = {}
        frames = bytearray()
        for index, args in enumerate(requests):
            if len(args) + 5 > _PACKET:
                raise ValueError("SFTP packet too large")
            self.seq = (self.seq + 1) & 0xFFFFFFFF
            pending[self.seq] = index
            frames.extend(_string(bytes([op]) + _uint(self.seq) + args))
        result = [None] * len(requests)
        failure = None
        for i in range(len(requests)):
            reply = self.exchange(frames if not i else None)
            try:
                kind = reply.take(1)[0]
                index = pending.pop(reply.uint(), None)
                if index is None:
                    raise OSError("SFTP request ID mismatch")
                try:
                    value = self.decode(op, expected, kind, reply, requests[index])
                except FileNotFoundError:
                    if op == _LSTAT and missing_ok:
                        continue
                    raise
                # Track successful OPEN/RENAME individually, even when a sibling fails.
                if ack is not None:
                    ack(index, value)
                if expected == _DATA and value is not None:
                    part = value.string()
                    if not 0 < len(part) <= int.from_bytes(requests[index][-4:], "big"):
                        raise OSError("Invalid SFTP read length")
                    result[index] = part
                elif expected != _STATUS:
                    result[index] = value
            except OSError as error:
                # Never turn a mixed failure (e.g. permission denied + limit) into a retry.
                if failure is None or isinstance(failure, _OpenLimit):
                    failure = error
        if failure is not None:
            raise failure
        return result

    @staticmethod
    def decode(op, expected, kind, reply, request=None):
        if kind == _STATUS:
            code = reply.uint()
            if code == 1 and op in (_READDIR, _READ):
                return None
            if code:
                message = reply.string()[:300].decode("utf-8", "replace")
                if (
                    op == _EXTENDED
                    and expected == _EXTENDED_REPLY
                    and request == _string(_LIMITS)
                    and code in (3, 8)
                ):
                    # The server may advertise limits but restrict the query by policy.
                    return None
                if (
                    op == _OPEN
                    and code == 4
                    and message.strip().casefold()
                    in {
                        "too many open files",
                        "too many open files in system",
                        "too many open handles",
                    }
                ):
                    raise _OpenLimit(message)
                error = {2: FileNotFoundError, 3: PermissionError, 11: FileExistsError}
                raise error.get(code, OSError)(f"SFTP {code}: {message!r}")
        if kind != expected:
            raise OSError("Unexpected SFTP reply")
        return reply

    def handle_limit(self):
        if not self.has_limits:
            return _WINDOW
        reply = self.call(_EXTENDED, _string(_LIMITS), _EXTENDED_REPLY)
        if reply is None:
            return 1
        _, _, _, maximum = struct.unpack(">QQQQ", reply.take(32))
        return min(_WINDOW, maximum or _WINDOW)

    def realpath(self, path):
        packet = self.call(_REALPATH, _string(path), _NAME)
        if packet.uint() != 1:
            raise OSError("Invalid SFTP realpath")
        return packet.name()[0]

    def lstat(self, path):
        return self.call(_LSTAT, _string(path), _ATTRS).attrs()

    def mkdir(self, path, mode):
        self.call(_MKDIR, _string(path) + _uint(4) + _uint(mode))

    def rmdir(self, path):
        self.call(_RMDIR, _string(path))

    def remove(self, path):
        self.call(_REMOVE, _string(path))

    def publish(self, stage, target):
        # Standard v3 RENAME, never the overwriting posix-rename extension.
        self.call(_RENAME, _string(stage) + _string(target))

    @staticmethod
    def open_args(path, write):
        # WRITE | CREAT | EXCL, permissions only; otherwise READ.
        flags = _uint(2 | 8 | 32) + _uint(4) + _uint(0o600) if write else _uint(1) + _uint(0)
        return _string(path) + flags

    def open(self, path, write=False):
        return self.handle(_OPEN, self.open_args(path, write))

    def fstat(self, handle):
        return self.call(_FSTAT, handle, _ATTRS).attrs()

    def read(self, handle, offset, length):
        length = min(length, _CHUNK * _WINDOW)
        return b"".join(
            self.read_blocks(
                [
                    (handle, offset + pos, min(_CHUNK, length - pos))
                    for pos in range(0, length, _CHUNK)
                ]
            )
        )

    def read_blocks(self, blocks):
        """One bounded window across offsets of one file or across distinct handles."""
        data = [bytearray() for _ in blocks]
        missing = [i for i, (_, _, n) in enumerate(blocks) if n]
        # Bound request bytes too: a long opaque handle can fill the pipe.
        slots = min(_WINDOW, 4096 // (21 + max(len(h) for h, _, _ in blocks)))
        while missing:
            current, missing = missing[:slots], missing[slots:]
            requests = []
            for i in current:
                handle, offset, n = blocks[i]
                done = len(data[i])
                requests.append(handle + struct.pack(">QI", offset + done, n - done))
            replies = self.batch(_READ, requests, _DATA)
            for i, part in zip(current, replies):
                if part is None:
                    raise OSError("Premature EOF in SFTP read")
                data[i].extend(part)
                if len(data[i]) < blocks[i][2]:
                    missing.append(i)
        return data

    def write(self, handle, offset, data):
        # A window is acknowledged in full before progress, CLOSE or publication.
        requests = [
            handle + struct.pack(">Q", offset + i) + _string(data[i : i + _CHUNK])
            for i in range(0, len(data), _CHUNK)
        ]
        self.batch(_WRITE, requests, _STATUS)

    @contextmanager
    def handle(self, op, args):
        with self.handles(op, [args]) as handles:
            yield handles[0]

    @contextmanager
    def handles(self, op, requests, created=None):
        opened = {}

        def remember(index, packet):
            if created is not None:
                created(index)
            raw = packet.string()
            if len(raw) > 256:
                raise OSError("Oversized SFTP v3 handle")
            opened[index] = _string(raw)

        try:
            self.batch(op, requests, _HANDLE, ack=remember)
            yield [opened[i] for i in range(len(requests))]
        except BaseException as error:
            if isinstance(error, _OpenLimit) and len(opened) < len(requests):
                error.capacity = len(opened)
            if opened:
                try:
                    self.batch(_CLOSE, list(opened.values()), _STATUS)
                except OSError:
                    if isinstance(error, _OpenLimit):
                        raise  # Do not retry if CLOSE itself failed.
            raise
        # A failed CLOSE must prevent publication.
        self.batch(_CLOSE, list(opened.values()), _STATUS)

    def scan(self, path):
        with self.handle(_OPENDIR, _string(path)) as handle:
            seen = 0
            while True:
                _check(self.cancel)
                page = self.call(_READDIR, handle, _NAME)
                if page is None:
                    return
                count = page.uint()
                seen += count
                if not count or seen > _LIMIT + 2:
                    raise OSError("Empty or oversized SFTP directory page")
                for _ in range(count):
                    name, mode, size = page.name()
                    if name in (".", ".."):
                        continue
                    if _safe(name) and (not mode or (stat.S_ISREG(mode) and size is None)):
                        mode, size = self.lstat(posixpath.join(path, name))
                    yield name, mode, size


@contextmanager
def _destination(argv, cancel):
    if argv is None:
        with closing(_LocalDestination()) as side:
            yield side
    else:
        with _side(argv, cancel) as side:
            yield side


@contextmanager
def _side(argv, cancel):
    _check(cancel)
    if argv is None:
        yield _Local()
        return
    if not isinstance(argv, (list, tuple)) or not argv:
        raise ValueError("Expected SSH argument list")
    with subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, shell=False
    ) as process:
        assert process.stdin is not None and process.stdout is not None
        side = _Remote(process, cancel)
        watcher = threading.Thread(target=side.watch, daemon=True)
        watcher.start()
        try:
            reply = side.exchange(_string(bytes([_INIT]) + _uint(3)))
            if reply.take(1)[0] != _VERSION or reply.uint() != 3:
                raise OSError("SFTP v3 required")
            while reply.tell() < len(reply.getbuffer()):
                name, version = reply.string(), reply.string()
                if name == _LIMITS and version == b"1":
                    side.has_limits = True
                if name == _POSIX_RENAME and version == b"1":
                    side.can_replace = True
            yield side
        finally:
            side.done.set()
            watcher.join()
            with suppress(OSError):
                process.stdin.close()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
    # Only reached after *every* protocol acknowledgement, including CLOSE.
    # Some subsystems (e.g. AsyncSSH) close without an SSH exit-status;
    # OpenSSH reports -1, truncated by the platform to an unsigned exit code.
    missing_status = 0xFFFFFFFF if os.name == "nt" else 255
    if process.returncode not in (0, missing_status):
        raise OSError(f"SSH exited with status {process.returncode}")


def _directory(side, path, cancel):
    path = os.fspath(path)
    p = side.path
    drive, rest = p.splitdrive(path)
    parts = rest.replace(p.sep, "/").split("/")
    if not p.isabs(path) or len(parts) > 256 or not all(_safe(n) for n in parts if n):
        raise ValueError(f"Unsafe directory: {path!r}")
    base = drive + p.sep
    if isinstance(side, _LocalDestination):
        base = p.join(base, *filter(None, parts))
        with side.walk(base, cancel):
            pass
    else:
        for n in parts:
            if n:
                _check(cancel)
                base = p.join(base, n)
                if not stat.S_ISDIR(side.lstat(base)[0]):
                    raise NotADirectoryError(f"Link or not a directory: {base}")
    if side.realpath(base) != base:
        raise ValueError(f"Directory redirects elsewhere: {base}")
    return base


def _remote_path(side, path):
    if path in ("~", ".") or path.startswith("~/"):
        home = side.realpath(".")
        if path.startswith("~/"):
            suffix = path[2:]
            if not suffix or suffix.startswith("/"):
                raise ValueError("Invalid home-relative directory")
            return side.path.join(home, suffix)
        return home
    return path


def remote_home(argv, cancel, hint="."):
    if not argv:
        raise ValueError("Missing SSH session")
    with _side(argv, cancel) as side:
        return _directory(side, _remote_path(side, hint), cancel)


class Selection(tuple):
    """Literal names with the original file/folder types, kept across queued transfers."""

    folders: tuple

    def __new__(cls, rows):
        rows = tuple(rows)
        names = super().__new__(cls, (row[0] for row in rows))
        names.folders = tuple(row[1] for row in rows)
        return names


def selected_entry(argv, path, name, cancel):
    """One literal basename, never a command, shell pattern or display column."""
    if not _safe(name) or name.strip() != name:
        raise ValueError("Выделите только имя файла или папки")
    with _side(argv, cancel) as side:
        if argv is not None:
            path = _remote_path(side, path)
        base = _directory(side, path, cancel)
        mode, _ = side.lstat(side.path.join(base, name))
        if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
            raise ValueError("Не файл или папка")
        return base, Selection([(name, stat.S_ISDIR(mode))])


def entries(argv, path, cancel):
    """Return canonical directory and safe (name, directory, bytes) rows."""
    with _side(argv, cancel) as side:
        if argv is not None:
            path = _remote_path(side, path)
        path = _directory(side, path, cancel)
        rows = []
        with closing(side.scan(path)) as scan:
            for i, (name, mode, size) in enumerate(scan):
                _check(cancel)
                if i >= _LIMIT:
                    raise ValueError("Too many directory entries")
                if _safe(name) and (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                    is_dir = stat.S_ISDIR(mode)
                    rows.append((name, is_dir, 0 if is_dir else size or 0))
        rows.sort(key=lambda r: (not r[1], r[0].casefold(), r[0]))
        return path, rows


def _lstats(side, paths, *, missing_ok=False, detailed=False):
    if isinstance(side, _Remote):
        replies = side.batch(_LSTAT, [_string(p) for p in paths], _ATTRS, missing_ok=missing_ok)
        return [r.attrs(detailed) if r is not None else None for r in replies]
    result = []
    for path in paths:
        try:
            result.append(_detail(side, path) if detailed else side.lstat(path))
        except FileNotFoundError:
            if not missing_ok:
                raise
            result.append(None)
    return result


def _absent(side, paths):
    for path, attrs in zip(paths, _lstats(side, paths, missing_ok=True)):
        if attrs is not None:
            raise FileExistsError(f"Already exists: {path}")


def _detail(side, path):
    if isinstance(side, _Remote):
        return side.call(_LSTAT, _string(path), _ATTRS).attrs(True)
    info = side.info(path) if isinstance(side, _LocalDestination) else os.lstat(path)
    return (*_attrs(info), info.st_mtime)


def _spare(dst, target, name, folder, reserved, cancel):
    stem, ext = (name, "") if folder else dst.path.splitext(name)
    for i in range(1, _LIMIT + 1):
        _check(cancel)
        suffix = f" ({i})" + ext
        room = 255 - len(suffix.encode())
        if room < 1:
            raise ValueError("File extension too long")
        candidate = stem.encode()[:room].decode("utf8", "ignore") + suffix
        key = dst.path.normcase(candidate)
        if key in reserved or not _safe(candidate):
            continue
        if _lstats(dst, [dst.path.join(target, candidate)], missing_ok=True)[0] is None:
            reserved.add(key)
            return candidate
    raise FileExistsError("No free copy name")


def _check_overlaps(roots, target):
    # With a trailing separator, descendants sort immediately after their root,
    # and e.g. "docs-old" is never treated as a child of "docs".
    paths = sorted(os.path.normcase(os.path.join(d, name, "")) for name, d in roots.items())
    prefix = os.path.normcase(os.path.join(target, "")) if target is not None else None
    protected = set()
    previous = None
    for path in paths:
        if previous is not None and path.startswith(previous):
            raise ValueError("Overlapping sources")
        if prefix is not None and prefix.startswith(path):
            raise ValueError("Cannot copy a directory into itself")
        if prefix is not None and path.startswith(prefix):
            # Never merge through a destination branch containing any selection,
            # even if the source in that branch is skipped or copied later.
            protected.add(path[len(prefix) :].partition(os.sep)[0])
        previous = path
    return protected


def _check_remote_overlap(src, dst, target, cancel):
    """Different SSH masters can see the same directory. Probe only risky routes."""
    try:
        _directory(src, target, cancel)
    except FileNotFoundError:
        return  # A deeper directory may exist on the other server only.
    _directory(dst, target, cancel)
    marker = _stage(dst, dst.path.join(target, "probe"))
    owned = False
    original = None
    try:
        with dst.open(marker, write=True):  # exclusive, empty, random name
            owned = True
            original = _detail(dst, marker)
            _verify(original[:2], 0, marker)
        _check(cancel)
        # Only an explicit NO_SUCH_FILE is evidence of independent roots.
        if _lstats(src, [marker], missing_ok=True)[0] is not None:
            raise ValueError("Пути источника и назначения пересекаются")
    finally:
        if owned:
            current = _detail(dst, marker)
            _verify(current[:2], 0, marker)
            if original is not None and current != original:
                raise OSError("Временный файл проверки изменился")
            dst.remove(marker)


def _plan(
    src,
    base,
    names,
    dst,
    target,
    same,
    cancel,
    resolve=None,
    aliases=None,
    compare=False,
    skipped=None,
    replacements=None,
    roots=None,
    planned=None,
    snapshots=None,
):
    """Plan before writing. Only explicitly merged directories are reused."""
    plan = []
    remaining = _LIMIT - len(names)
    policies = {}
    merged = []
    prompted = False
    protected = _check_overlaps(roots, target if same else None) if roots is not None else None
    expected = dict(zip(names, names.folders)) if isinstance(names, Selection) else None
    relay = isinstance(src, _Remote) and isinstance(dst, _Remote)
    probe = False

    def visit(parent, children, directory, inspect=True):
        nonlocal remaining, prompted, probe
        seen = set()
        reserved = (
            {dst.path.normcase(n) for n in children if _safe(n)} if inspect and resolve else set()
        )
        children = iter(children)
        folder = dst.path.join(target, *parent)
        while group := list(islice(children, _WINDOW)):
            _check(cancel)
            if len(parent) >= 64:
                raise ValueError("Selection too large or deeply nested")
            for name in group:
                if not _safe(name):
                    raise ValueError(f"Unsafe filename: {name!r}")
                key = dst.path.normcase(name)
                if key in seen:
                    raise ValueError(f"Duplicate selection: {name}")
                seen.add(key)
            existing = [None] * len(group)
            if inspect:
                destinations = [dst.path.join(folder, n) for n in group]
                if resolve is None:
                    _absent(dst, destinations)
                else:
                    existing = _lstats(dst, destinations, missing_ok=True, detailed=True)
            if roots is not None and not parent:
                paths = [src.path.join(roots[n], n) for n in group]
            else:
                paths = [src.path.join(directory, n) for n in group]
            details = _lstats(src, paths, detailed=snapshots is not None)
            for name, path, attrs, prior in zip(group, paths, details, existing):
                mode, size = attrs[:2]
                _check(cancel)
                parts = parent + (name,)
                if not parent and expected is not None:
                    matches = stat.S_ISDIR(mode) if expected[name] else stat.S_ISREG(mode)
                    if not matches:
                        raise ValueError(f"Тип выбранного объекта изменился: {name}")
                merge = False
                if prior is not None and resolve is not None:
                    if not all(stat.S_ISREG(m) or stat.S_ISDIR(m) for m in (mode, prior[0])):
                        raise ValueError("Unsafe conflict")
                    kind = tuple("folder" if stat.S_ISDIR(m) else "file" for m in (mode, prior[0]))
                    action = policies.get(kind)
                    relative = "/".join(parts)
                    out = dst.path.join(folder, name)
                    if action is None:
                        prompted = True
                        if compare:
                            pair = (_detail(src, path), prior)
                            if pair[0][:2] != (mode, size):
                                raise OSError("File changed")
                            action, repeat = resolve(relative, kind, pair)
                        else:
                            action, repeat = resolve(relative, kind)
                        _check(cancel)
                        if repeat:
                            policies[kind] = action
                    if action == "skip":
                        if skipped is not None:
                            skipped.append(relative)
                        continue
                    if action == "both" and aliases is not None:
                        aliases[parts] = _spare(
                            dst, folder, name, stat.S_ISDIR(mode), reserved, cancel
                        )
                    elif action in ("replace", "merge"):
                        if relay and not parent and (path == out or base.startswith(out + "/") or base == out):
                            if same:
                                raise ValueError("Пути источника и назначения пересекаются")
                            probe = True
                        if protected and dst.path.normcase(parts[0]) in protected:
                            raise ValueError("Destination overlaps selected sources")
                        if same and src.path.normcase(path) == src.path.normcase(out):
                            raise ValueError("Источник и назначение совпадают")
                        if action == "merge" and kind == ("folder", "folder"):
                            if same and not parent:
                                a, b = map(src.path.normcase, (path, out))
                                if src.path.splitdrive(a)[0] == src.path.splitdrive(b)[
                                    0
                                ] and src.path.commonpath([a, b]) in (a, b):
                                    raise ValueError(
                                        "Нельзя объединять вложенные друг в друга папки"
                                    )
                            merge = True
                            merged.append(out)
                        elif (
                            action == "replace"
                            and kind == ("file", "file")
                            and replacements is not None
                        ):
                            if isinstance(dst, _Remote) and not dst.can_replace:
                                raise OSError(
                                    "Сервер не поддерживает атомарную замену. Выберите «Сохранить оба»."
                                )
                            if None in prior:
                                raise OSError("Не хватает данных для замены")
                            replacements[parts] = prior
                        else:
                            raise ValueError("Несовместимые типы объектов")
                    else:
                        raise InterruptedError("Cancelled")
                if stat.S_ISREG(mode) and size is not None:
                    if snapshots is not None:
                        snapshots[path] = attrs if isinstance(src, _Remote) else _identity(src, path)
                    plan.append((parts, size))
                elif stat.S_ISDIR(mode):
                    if relay and not parent and (target == path or target.startswith(path + "/")):
                        if same:
                            raise ValueError("Cannot copy a directory into itself")
                        probe = True
                    if same and src.path.normcase(path) == src.path.normcase(target):
                        raise ValueError("Cannot copy a directory into itself")
                    if not merge:
                        plan.append((parts, None))
                    # Close the parent before descending. Charge even pending siblings
                    # against the job's selection cap, not a separate cap per level.
                    names_here = []
                    with closing(src.scan(path)) as scan:
                        for child, _, _ in scan:
                            _check(cancel)
                            if remaining <= 0:
                                raise ValueError("Selection too large")
                            if not _safe(child):
                                raise ValueError(f"Unsafe filename: {child!r}")
                            names_here.append(child)
                            remaining -= 1
                    visit(parts, names_here, path, merge)
                else:
                    raise ValueError(f"Link, special file or missing attributes: {path}")

    visit((), names, base)
    # Even the last callback may change a destination, including a later merge.
    if planned is not None:
        planned(sum(size for _, size in plan if size is not None))
    if roots is not None and prompted:
        # A conflict dialog may have been open while a source parent disappeared.
        for directory in dict.fromkeys(roots.values()):
            _directory(src, directory, cancel)
    if isinstance(dst, _LocalDestination):
        _directory(dst, target, cancel)
    for path in merged:
        _directory(dst, path, cancel)
    if probe:
        _check_remote_overlap(src, dst, target, cancel)
    return plan


def _verify(attrs, size, path):
    mode, actual = attrs
    if not stat.S_ISREG(mode) or size != actual:
        raise OSError(f"Unexpected file type or size: {path}")


def _stage(dst, target):
    return dst.path.join(dst.path.dirname(target), ".vp-" + secrets.token_hex(16) + ".part")


def _discard_files(dst, paths):
    """Best effort for owned stages only. A failed slot must not hide its siblings."""
    if not paths:
        return True
    if not isinstance(dst, _Remote):
        removed = 0
        for path in paths:
            with suppress(OSError):
                dst.remove(path)  # Verifies type and identity relative to the original parent.
                removed += 1
        return removed == len(paths)

    requests = [_string(path) for path in paths]
    regular = []

    def checked(i, reply):
        if stat.S_ISREG(reply.attrs()[0]):
            regular.append(requests[i])

    # batch drains every reply even on error. Only positive LSTAT replies qualify.
    with suppress(OSError):
        dst.batch(_LSTAT, requests, _ATTRS, ack=checked)
    if regular:
        try:
            dst.batch(_REMOVE, regular, _STATUS)
        except OSError:
            return False
    return len(regular) == len(paths)


class Resume:
    """Volatile, one job only. No argv, master, file handle or credentials."""

    def __init__(self):
        self.partial = None
        self.remaining = deque()
        self.snapshots = {}
        self.count = self.total = self.ack = self.limit = 0
        self.prefix = self.source_hash = self.local_stage = None
        self.parents = {}
        self.local_pin = None
        self.sides = None


def _identity(side, path, handle=None):
    if isinstance(side, _Remote):
        if handle is None:
            return _detail(side, path)
        return side.call(_FSTAT, handle, _ATTRS).attrs(True)
    info = os.lstat(path) if handle is None else os.fstat(handle.fileno())
    # Win32 fixture: path and descriptor disagree about st_ctime on recent Python.
    changed = info.st_ctime_ns if os.name != "nt" else 0
    return (*_attrs(info), info.st_mtime_ns, changed, info.st_dev, info.st_ino)


def _source_matches(src, path, snapshot, reader=None):
    if not stat.S_ISREG(snapshot[0]) or _identity(src, path, reader) != snapshot:
        raise OSError(f"Источник изменился: {path}")


@contextmanager
def _reopen(dst, state, target, cancel):
    stage = state.partial
    if dst.path.dirname(stage) != dst.path.dirname(target) or stage == target:
        raise ValueError("Неверный путь временного файла")
    _directory(dst, dst.path.dirname(target), cancel)
    _absent(dst, [target])
    mode, size = dst.lstat(stage)
    if not (stat.S_ISREG(mode) and size and state.ack <= size <= state.limit):
        raise OSError("Временный файл изменился")
    if isinstance(dst, _Remote):
        if dst.realpath(stage) != stage:
            raise OSError("Перенаправление временного файла")
        # SFTP READ | WRITE. Never CREATE, APPEND or TRUNCATE an old path.
        opened = dst.handle(_OPEN, _string(stage) + _uint(3) + _uint(0))
    else:
        dst.directories.update(state.parents)
        dst.stages[stage] = state.local_stage
        dst.recheck()
        name, fd = dst._owned(stage)
        flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        opened = os.fdopen(os.open(name, flags, dir_fd=fd), "r+b")
    with opened as writer:
        _verify(dst.fstat(writer), size, stage)
        if isinstance(dst, _LocalDestination):
            info = os.fstat(writer.fileno())
            if not os.path.samestat(info, state.local_stage) or info.st_nlink != 1:
                raise OSError("Подмена временного файла")
        _verify(dst.lstat(stage), size, stage)
        yield writer, size


def _file_hash(side, path, size, cancel):
    digest = hashlib.sha256()
    with side.open(path) as handle:
        _verify(side.fstat(handle), size, path)
        offset = 0
        while offset < size:
            _check(cancel)
            data = side.read(handle, offset, min(_CHUNK * _WINDOW, size - offset))
            if not data:
                raise OSError(f"Premature EOF: {path}")
            digest.update(data)
            offset += len(data)
        _verify(side.fstat(handle), size, path)
    return digest.digest()


def _prefix(src, reader, dst, writer, size, state, digest, cancel):
    # A disconnect can leave some (not all) writes of the last window on disk.
    # Compare every byte, including those whose ACK never reached us.
    offset = 0
    for end in (state.ack, size):
        while offset < end:
            _check(cancel)
            n = min(_CHUNK * _WINDOW, end - offset)
            data = src.read(reader, offset, n)
            if len(data) != n or data != dst.read(writer, offset, n):
                raise OSError("Ранее переданные данные изменились")
            digest.update(data)
            offset += n
        if end == state.ack and digest.digest() != state.prefix:
            raise OSError("Контрольная сумма переданных данных изменилась")
    return offset


def _copy_one(src, path, size, dst, target, cancel, total, progress, original=None, resume=None):
    prior = resume.partial if resume else None
    stage = prior or _stage(dst, target)
    owned = False
    offset = limit = 0
    digest = hashlib.sha256() if resume else None
    source_hash = None
    try:
        _verify(src.lstat(path), size, path)
        # SFTP v3 only exposes second-resolution mtime, not inode/ctime. For a
        # multi-window remote source, fingerprint even its unsent suffix first.
        if resume and isinstance(src, _Remote) and (prior or size > _CHUNK * _WINDOW):
            source_hash = _file_hash(src, path, size, cancel)
            if prior and source_hash != resume.source_hash:
                raise OSError(f"Содержимое источника изменилось: {path}")
        with src.open(path) as reader:
            _verify(src.fstat(reader), size, path)
            if resume:
                _source_matches(src, path, resume.snapshots[path], reader)
            opened = _reopen(dst, resume, target, cancel) if prior else dst.open(stage, write=True)
            with opened as output:
                if prior:
                    writer, length = output
                    offset = limit = _prefix(src, reader, dst, writer, length, resume, digest, cancel)
                    _verify(dst.lstat(stage), offset, stage)
                    _absent(dst, [target])
                    progress(total + offset)
                else:
                    writer = output
                owned = True
                network = isinstance(src, _Remote) or isinstance(dst, _Remote)
                block = _CHUNK * _WINDOW if network else _CHUNK
                while offset < size:
                    _check(cancel)
                    data = src.read(reader, offset, min(block, size - offset))
                    if not data:
                        raise OSError(f"Premature EOF: {path}")
                    _check(cancel)
                    limit = offset + len(data)
                    if resume and isinstance(src, _Remote) and source_hash is None:
                        source_hash = hashlib.sha256(data).digest()
                    dst.write(writer, offset, data)
                    if digest is not None:
                        digest.update(data)
                    offset = limit
                    progress(total + offset)
                _check(cancel)
                _verify(src.fstat(reader), size, path)
                if resume:
                    _source_matches(src, path, resume.snapshots[path], reader)
                    _source_matches(src, path, resume.snapshots[path])
                    if source_hash and digest is not None and digest.digest() != source_hash:
                        raise OSError(f"Содержимое источника изменилось: {path}")
        if prior and resume:
            _directory(dst, dst.path.dirname(target), cancel)
            _verify(dst.lstat(stage), size, stage)
            if digest is None or _file_hash(dst, stage, size, cancel) != digest.digest():
                raise OSError("Содержимое временного файла изменилось")
            _source_matches(src, path, resume.snapshots[path])
            _directory(dst, dst.path.dirname(target), cancel)
        _verify(dst.lstat(stage), size, stage)
        if isinstance(dst, _LocalDestination):
            dst.recheck()
        if original is None:
            _absent(dst, [target])
            _check(cancel)
            dst.publish(stage, target)
        else:
            if isinstance(src, _Remote) and isinstance(dst, _Remote) and path == target:
                if _lstats(src, [stage], missing_ok=True)[0] is not None:
                    raise ValueError("Источник и назначение совпадают")
            if _detail(dst, target) != original:
                raise OSError(f"Destination changed: {target}")
            _check(cancel)
            if isinstance(dst, _Remote):
                dst.call(_EXTENDED, _string(_POSIX_RENAME) + _string(stage) + _string(target))
            else:
                dst.publish(stage, target, replace=True)
        owned = False
        if resume:
            resume.partial = None
    except (ConnectionError, TimeoutError):
        if owned and resume and digest is not None and limit and not cancel.is_set():
            resume.partial = stage
            resume.source_hash = source_hash
            resume.ack, resume.limit, resume.prefix = offset, limit, digest.digest()
            if isinstance(dst, _LocalDestination):
                resume.local_stage = dst.stages[stage]
                resume.parents = dst.directories.copy()
            owned = False
        raise
    finally:
        if owned and (not prior or cancel.is_set()):
            _discard_files(dst, [stage])
            if resume:
                resume.partial = None


def resume_files(state, src_argv, dst_argv, cancel, progress):
    """Use only the original, uncommitted suffix, never a new directory scan."""
    if not state.partial or not state.remaining or state.sides != (bool(src_argv), bool(dst_argv)):
        raise ValueError("Нет подходящей незавершённой передачи")
    with _side(src_argv, cancel) as src, _destination(dst_argv, cancel) as dst:
        if isinstance(dst, _LocalDestination):
            dst.directories.update(state.parents)
            dst.local_pin = state.local_pin
        # A later item may have changed too. Refuse before touching the first one.
        new_dirs = set()
        for path, target, size in state.remaining:
            _check(cancel)
            _directory(src, src.path.dirname(path), cancel)
            if size is None:
                _directory(src, path, cancel)
                new_dirs.add(target)
            else:
                _source_matches(src, path, state.snapshots[path])
            parent = dst.path.dirname(target)
            if parent not in new_dirs:
                _directory(dst, parent, cancel)
                _absent(dst, [target])
        if isinstance(dst, _LocalDestination):
            dst.release_window()
        while state.remaining:
            _check(cancel)
            path, target, size = state.remaining[0]
            _directory(src, src.path.dirname(path), cancel)
            _directory(dst, dst.path.dirname(target), cancel)
            _absent(dst, [target])
            if size is None:
                _directory(src, path, cancel)
                dst.mkdir(target, 0o700)
            else:
                _source_matches(src, path, state.snapshots[path])
                _copy_one(src, path, size, dst, target, cancel, state.total, progress, resume=state)
                state.total += size
                state.count += 1
            state.remaining.popleft()
            if isinstance(dst, _LocalDestination):
                dst.recheck()
                dst.release_window()
        return state.count


@contextmanager
def _open_files(side, paths, owned=None):
    """Record only stages actually created by this call, including partial OPEN success."""
    write = owned is not None
    if isinstance(side, _Remote):
        requests = [side.open_args(path, write) for path in paths]
        with side.handles(_OPEN, requests, owned.add if write else None) as handles:
            yield handles
    else:
        with ExitStack() as stack:
            handles = []
            for i, path in enumerate(paths):
                try:
                    f = side.open(path, write)
                except OSError as error:
                    if error.errno not in (errno.EMFILE, errno.ENFILE):
                        raise
                    limit = _OpenLimit(str(error))
                    limit.capacity = len(handles)
                    raise limit from error
                handles.append(stack.enter_context(f))
                if write:
                    owned.add(i)
            yield handles


def _verify_files(side, paths, sizes, handles=None):
    if handles is None:
        attrs = _lstats(side, paths)
    elif isinstance(side, _Remote):
        attrs = [r.attrs() for r in side.batch(_FSTAT, handles, _ATTRS)]
    else:
        attrs = [side.fstat(h) for h in handles]
    for info, size, path in zip(attrs, sizes, paths):
        _verify(info, size, path)


def _copy_small(src, paths, sizes, dst, targets, cancel, total, progress):
    """At most _WINDOW one-block files. No publication before all writes and closes succeed."""
    stages = [_stage(dst, target) for target in targets]
    owned = set()
    try:
        _verify_files(src, paths, sizes)
        with _open_files(src, paths) as readers:
            _verify_files(src, paths, sizes, readers)
            if isinstance(src, _Remote):
                data = src.read_blocks([(h, 0, n) for h, n in zip(readers, sizes)])
            else:
                data = [src.read(h, 0, n) for h, n in zip(readers, sizes)]
                if any(len(part) != n for part, n in zip(data, sizes)):
                    raise OSError("Premature EOF in local read")
            _check(cancel)
            with _open_files(dst, stages, owned) as writers:
                if isinstance(dst, _Remote):
                    requests = [h + bytes(8) + _string(b) for h, b in zip(writers, data) if b]
                    if requests:
                        dst.batch(_WRITE, requests, _STATUS)
                else:
                    for handle, part in zip(writers, data):
                        _check(cancel)
                        dst.write(handle, 0, part)
                progress(total + sum(sizes))
                _check(cancel)
                _verify_files(src, paths, sizes, readers)
        _check(cancel)
        _verify_files(dst, stages, sizes)
        if isinstance(dst, _LocalDestination):
            dst.recheck()
        _absent(dst, targets)
        _check(cancel)
        if isinstance(dst, _Remote):
            requests = [_string(a) + _string(b) for a, b in zip(stages, targets)]
            dst.batch(_RENAME, requests, _STATUS, ack=lambda i, _: owned.discard(i))
        else:
            for i, target in enumerate(targets):
                _check(cancel)
                dst.publish(stages[i], target)
                owned.discard(i)
    except BaseException as error:
        cleaned = _discard_files(dst, [stages[i] for i in owned])
        if isinstance(error, _OpenLimit) and not cleaned:
            raise OSError("Cannot retry: incomplete temporary file cleanup") from error
        raise


def _next_group(plan, start, width):
    end = start
    while end < min(start + width, len(plan)):
        size = plan[end][1]
        if size is None or size > _CHUNK:
            break
        end += 1
    return plan[start : max(end, start + 1)]


def _local_roots(src, base, names, source_dirs, dst, cancel):
    checked = {base: base}
    roots = {}
    seen = set()
    for name, directory in zip(names, source_dirs):
        _check(cancel)
        if not _safe(name) or (os.name == "nt" and name.endswith((" ", "."))):
            raise ValueError(f"Unsafe filename: {name!r}")
        key = dst.path.normcase(name)
        if key in seen:
            raise ValueError(f"Duplicate selection: {name}")
        seen.add(key)
        directory = os.fspath(directory)
        if directory not in checked:
            checked[directory] = _directory(src, directory, cancel)
        roots[name] = checked[directory]
    if roots[names[0]] != base:
        raise ValueError("First source directory must match src_dir")
    return roots


def copy_files(
    src_argv,
    src_dir,
    names,
    dst_argv,
    dst_dir,
    cancel,
    progress,
    *,
    resolve=None,
    compare=False,
    skipped=None,
    planned=None,
    source_dirs=None,
    resume=None,
    local_pin=None,
):
    """Copy files/trees, publishing per file. Completed files survive cancellation.

    For local sources only, source_dirs may be a tuple of absolute parent
    directories parallel to names. Its first directory must match src_dir.
    """
    if not isinstance(names, (list, tuple)) or not names or len(names) > _LIMIT:
        raise ValueError("Invalid file selection")
    if source_dirs is not None and (
        src_argv is not None or not isinstance(source_dirs, tuple) or len(source_dirs) != len(names)
    ):
        raise ValueError("Expected one local source directory per name")
    with _side(src_argv, cancel) as src, _destination(dst_argv, cancel) as dst:
        if local_pin is not None:
            if not isinstance(dst, _LocalDestination) or local_pin[0] != dst_dir:
                raise ValueError("Изменилась папка назначения")
            dst.local_pin = local_pin
            if resume is not None:
                resume.local_pin = local_pin
        base = _directory(src, src_dir, cancel)
        roots = None
        if source_dirs is not None:
            roots = _local_roots(src, base, names, source_dirs, dst, cancel)
        target = _directory(dst, dst_dir, cancel)
        aliases = {}
        replacements = {}
        if resume is not None:
            if resume.sides is not None or not (src_argv or dst_argv):
                raise ValueError("Expected a fresh SFTP transfer")
            resume.sides = (bool(src_argv), bool(dst_argv))
        plan = _plan(
            src,
            base,
            names,
            dst,
            target,
            src_argv == dst_argv,
            cancel,
            resolve,
            aliases,
            compare,
            skipped,
            replacements,
            roots,
            planned,
            resume.snapshots if resume else None,
        )
        # Never replay a replacement decision after losing the connection.
        if replacements or (resume and any(None in x for x in resume.snapshots.values())):
            resume = None

        def source(parts):
            return src.path.join(base if roots is None else roots[parts[0]], *parts)

        def destination(parts):
            if aliases:
                for i in range(1, len(parts) + 1):
                    if parts[:i] in aliases:
                        return dst.path.join(
                            target, *parts[: i - 1], aliases[parts[:i]], *parts[i:]
                        )
            return dst.path.join(target, *parts)

        width = 1 if src_argv is None and dst_argv is None else None
        count = total = index = 0
        created = []
        try:
            while index < len(plan):
                _check(cancel)
                if isinstance(dst, _LocalDestination):
                    dst.release_window()  # Previous window has finished its cleanup.
                group = _next_group(plan, index, width or _WINDOW)
                if replacements:
                    for i, (parts, _) in enumerate(group):
                        if parts in replacements:
                            group = group[: max(1, i)]
                            break
                if width is None and len(group) > 1:
                    # Query once per job, only when we would open files in parallel.
                    width = min(s.handle_limit() for s in (src, dst) if isinstance(s, _Remote))
                    group = group[:width]
                if len(group) > 1:
                    paths = [source(p) for p, _ in group]
                    targets = [destination(p) for p, _ in group]
                    sizes = [size for _, size in group]
                    try:
                        _copy_small(src, paths, sizes, dst, targets, cancel, total, progress)
                    except _OpenLimit as error:
                        # Same session, same uncommitted position. Shrink for the rest of this job.
                        width = max(1, min(len(group) // 2, error.capacity or 1))
                        continue
                    total += sum(sizes)
                    count += len(group)
                else:
                    parts, size = group[0]
                    out = destination(parts)
                    if size is None:
                        dst.mkdir(out, 0o700)
                        created.append(out)
                    else:
                        _copy_one(
                            src,
                            source(parts),
                            size,
                            dst,
                            out,
                            cancel,
                            total,
                            progress,
                            replacements.get(parts),
                            resume,
                        )
                        total += size
                        count += 1
                if isinstance(dst, _LocalDestination):
                    # The pinned inode was safe even if moved during link/rename/mkdir,
                    # but that is not success at the requested destination.
                    dst.recheck()
                index += len(group)
            return count
        except BaseException:
            if resume and resume.partial:
                resume.remaining.extend((source(p), destination(p), n) for p, n in plan[index:])
                resume.total, resume.count = total, count
                raise
            for path in reversed(created):
                with suppress(OSError):
                    dst.rmdir(path)  # Empty directories created by this call only.
            raise
