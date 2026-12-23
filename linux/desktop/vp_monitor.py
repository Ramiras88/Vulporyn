"""One read-only Linux monitor channel per explicitly enabled SSH pane."""
from __future__ import annotations

import os
import queue
import re
import selectors
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
from collections import deque
from contextlib import ExitStack
from typing import NamedTuple

from vp_sessions import identity


class Sample(NamedTuple):
    cs: int | None
    total: int | None
    idle: int | None
    cores: int | None
    ram: int | None
    available: int | None
    disk: int | None
    used: int | None
    rx: int | None
    tx: int | None


class Point(NamedTuple):
    stamp: float
    cpu: float | None
    rx: float | None
    tx: float | None
    memory: tuple | None
    disk: tuple | None
    uptime: int | None
    cores: int | None


LIMIT = 256


def parse(line):
    if len(line) > LIMIT or not re.fullmatch(rb'VP1(?: (?:[0-9]{1,20}|-)){10}\n', line):
        raise ValueError
    fields = [None if x == b'-' else int(x) for x in line.split()[1:]]
    if any(n is not None and n >= 1 << 64 for n in fields):
        raise ValueError
    return Sample(*fields)


def delta(a, b):
    if a is not None and b is not None and a >= b:
        return a - b


class History:
    def __init__(self):
        self.points = deque(maxlen=32)
        self.previous = None

    def add(self, s, now):
        old, self.previous = self.previous, s
        cpu = rx = tx = None
        while self.points and self.points[0].stamp < now - 60:
            self.points.popleft()
        elapsed = delta(s.cs, old.cs) if old and self.points else None
        if old and elapsed and elapsed <= 6000:
            total, idle = delta(s.total, old.total), delta(s.idle, old.idle)
            if (total and idle is not None and idle <= total and s.idle <= s.total
                    and old.idle <= old.total and s.cores == old.cores):
                cpu = 100 * (total - idle) / total
            if (received := delta(s.rx, old.rx)) is not None:
                rx = received * 100 / elapsed
            if (sent := delta(s.tx, old.tx)) is not None:
                tx = sent * 100 / elapsed
        memory = disk = None
        if s.ram and (used := delta(s.ram, s.available)) is not None:
            memory = used, s.ram, s.available
        if s.disk and (free := delta(s.disk, s.used)) is not None:
            disk = s.used, s.disk, free
        point = Point(now, cpu, rx, tx, memory, disk,
                      s.cs // 100 if s.cs is not None else None, s.cores or None)
        self.points.append(point)
        return point


class _DarwinMaster(NamedTuple):
    route: tuple
    profile: object


def _darwin_pin(path):
    info = os.lstat(path)
    if (not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or not info.st_ino):
        raise ValueError
    return info.st_dev, info.st_ino, info.st_ctime_ns


def register_darwin(pane):
    """Snapshot once at primary login, without contacting the master."""
    from vp_core import SSHProfile
    try:
        if (sys.platform != 'darwin' or type(pane.endpoint) is not SSHProfile
                or not pane.catalog_saved or not pane.established or pane.manual or pane.mux or pane.tmux
                or not pane.live or pane.ended or pane.app.closed or pane.app.portable
                or not pane.socket or not pane.pid or pane.pid <= 0
                or pane.remote != pane.endpoint.commands(pane.socket)[1]):
            return None
        return _DarwinMaster((pane.socket, _darwin_pin(pane.socket), pane.pid), pane.endpoint)
    except (AttributeError, OSError, TypeError, ValueError):
        return None


def darwin_master(pane):
    saved = getattr(pane, 'monitor_session', None)
    if isinstance(saved, _DarwinMaster) and saved == register_darwin(pane):
        return saved


def argv(fd, *, history=False):
    # Both probes require the same pinned, authenticated master. Never take
    # a free-form command, username or address from a caller.
    if history:
        from vp_history_probe import PROBE
    else:
        from vp_monitor_probe import PROBE

    # ssh closes inherited fds. Resolve the parent's O_PATH pin, never a
    # potentially replaced pathname. No alternate host, user config or TCP.
    return ['/usr/bin/ssh', '-F', 'none', '-S', f'/proc/{os.getpid()}/fd/{fd}',
            '-o', 'ControlMaster=no', '-o', 'ProxyCommand=/bin/false', '-o', 'BatchMode=yes',
            '-o', 'ForwardAgent=no', '-o', 'ForwardX11=no', '-o', 'ClearAllForwardings=yes',
            '-o', 'UpdateHostKeys=no', '-o', 'StrictHostKeyChecking=yes',
            '-T', '-e', 'none', '--', 'vp-mux.invalid', PROBE]


def launch(fd, expected, pid, stop, *, history=False):
    info = os.fstat(fd)
    if history and (not stat.S_ISSOCK(info.st_mode) or info.st_mode & 0o077):
        raise ValueError
    if (info.st_dev, info.st_ino, info.st_ctime_ns) != expected or info.st_uid != os.getuid():
        raise ValueError
    # Verify the listening process too, including a manual Bash foreground job.
    # This local peer check does not send a mux session request.
    with socket.socket(socket.AF_UNIX) as peer:
        peer.settimeout(.5)
        peer.connect(f'/proc/self/fd/{fd}')
        actual, uid, _ = struct.unpack('3i', peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if actual != pid or uid != os.getuid():
            raise ValueError
    args = argv(fd, history=history)
    if stop.is_set():
        raise ValueError
    return subprocess.Popen(args, stdin=subprocess.DEVNULL if history else subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, bufsize=0, start_new_session=True,
                            env={'PATH': '/usr/bin:/bin', 'SSH_ASKPASS_REQUIRE': 'never', 'LC_ALL': 'C'})


def _mux_reply(peer, stop, deadline):
    def read(size):
        data = bytearray()
        while len(data) < size:
            if stop.is_set() or time.monotonic() >= deadline:
                raise ValueError
            try:
                part = peer.recv(size - len(data))
            except TimeoutError:
                continue
            if not part:
                raise ValueError
            data.extend(part)
        return bytes(data)

    size, = struct.unpack('!I', read(4))
    if not 8 <= size <= 256:
        raise ValueError
    return read(size)


class Collector(threading.Thread):
    """One worker, one child, at most one outstanding exchange. No GTK calls."""

    def __init__(self, route):
        super().__init__(daemon=False)
        self.master = route if isinstance(route, _DarwinMaster) else None
        self.route = self.master.route if self.master else route
        self.stop = threading.Event()
        self.inbox = queue.Queue(1)
        self.outbox = queue.Queue(1)
        self.lock = threading.Lock()
        self.child = None
        self.busy = False
        self.generation = 0

    def request(self, generation):
        if self.busy or self.stop.is_set():
            return False
        self.busy = True
        self.inbox.put_nowait((generation, time.monotonic() + 6))
        return True

    def invalidate(self):
        with self.lock:
            self.generation += 1

    def result(self):
        try:
            item = self.outbox.get_nowait()
        except queue.Empty:
            return None
        self.busy = False
        return item

    def close(self):
        self.stop.set()
        self.invalidate()
        child = self.child
        if child is not None:
            child.kill()

    def run(self):
        if self.stop.is_set():
            return
        try:
            if sys.platform == 'darwin':
                if self.master and self.busy:
                    self._darwin()
                return
            path, expected, pid = self.route
            fd = os.open(path, os.O_PATH | os.O_NOFOLLOW)
            try:
                if self.stop.is_set():
                    return
                self.child = launch(fd, expected, pid, self.stop)
                with self.child as child:
                    try:
                        self.serve(child)
                    finally:
                        child.kill()
            finally:
                os.close(fd)
        except (ValueError, OSError, subprocess.SubprocessError):
            pass  # No host text, exceptions or raw samples in diagnostics.
        finally:
            self.stop.set()

    def _darwin(self):
        # OpenSSH PROTOCOL.mux v4, passenger only. macOS has no O_PATH pin.
        # Use the verified connection itself: no pathname reopen, no ssh/TCP.
        from vp_monitor_probe import PROBE

        path, expected, pid = self.route
        if self.stop.is_set() or _darwin_pin(path) != expected:
            raise ValueError
        deadline = time.monotonic() + 5
        with socket.socket(socket.AF_UNIX) as peer, ExitStack() as local:
            peer.settimeout(.5)
            peer.connect(path)
            # Wait for the accepted peer to speak before reading LOCAL_PEERPID.
            hello = struct.pack('!II', 1, 4)
            # OpenSSH also advertises its optional info extension in v4.
            # No extension is requested or used by the metrics channel.
            info = struct.pack('!I4sI1s', 4, b'info', 1, b'0')
            if _mux_reply(peer, self.stop, deadline) not in (hello, hello + info):
                raise ValueError
            # Darwin SOL_LOCAL: LOCAL_PEERPID, LOCAL_PEERCRED (xucred v0 prefix).
            if (peer.getsockopt(0, 2) != pid or peer.getsockopt(0, 1, 128)[:8] != struct.pack('=II', 0, os.getuid())
                    or self.stop.is_set() or _darwin_pin(path) != expected):
                raise ValueError
            peer.sendall(struct.pack('!I', len(hello)) + hello)
            with ExitStack() as remote:
                incoming, stdin = os.pipe()
                remote.callback(os.close, incoming)
                local.callback(os.close, stdin)
                stdout, outgoing = os.pipe()
                local.callback(os.close, stdout)
                remote.callback(os.close, outgoing)
                stderr = remote.enter_context(open(os.devnull, 'wb'))
                # NEW_SESSION id 0, no tty, X11, agent, subsystem, escapes or env.
                command = PROBE.encode('ascii')
                msg = struct.pack('!10I', 0x10000002, 0, 0, 0, 0, 0, 0, 0xffffffff, 0, len(command)) + command
                if self.stop.is_set() or _darwin_pin(path) != expected:
                    raise ValueError
                peer.sendall(struct.pack('!I', len(msg)) + msg)
                for fd in (incoming, outgoing, stderr.fileno()):
                    rights = (socket.SOL_SOCKET, socket.SCM_RIGHTS, struct.pack('i', fd))
                    if peer.sendmsg([b'\0'], [rights]) != 1:
                        raise ValueError
            reply = _mux_reply(peer, self.stop, deadline)
            if len(reply) != 12 or reply[:8] != struct.pack('!II', 0x80000006, 0):
                raise ValueError
            self._exchange(stdin, stdout)

    def serve(self, child):
        self._exchange(child.stdin.fileno(), child.stdout.fileno(), child.poll)

    def _exchange(self, stdin, stdout, poll=None):
        path, expected, _ = self.route
        os.set_blocking(stdin, False)
        with selectors.DefaultSelector() as selector:
            selector.register(stdout, selectors.EVENT_READ)
            while not self.stop.is_set():
                try:
                    generation, deadline = self.inbox.get(timeout=.2)
                except queue.Empty:
                    if (poll and poll() is not None) or selector.select(0):
                        raise ValueError
                    continue
                if identity(path) != expected or selector.select(0) or time.monotonic() >= deadline:
                    raise ValueError
                with self.lock:
                    if generation != self.generation or self.stop.is_set():
                        self.outbox.put_nowait((generation, None))
                        continue
                    if os.write(stdin, b'1\n') != 2:
                        raise ValueError
                data = bytearray()
                while b'\n' not in data:
                    if self.stop.is_set() or time.monotonic() >= deadline:
                        raise ValueError
                    if selector.select(.1):
                        chunk = os.read(stdout, LIMIT + 1 - len(data))
                        if not chunk or len(data) + len(chunk) > LIMIT:
                            raise ValueError
                        data.extend(chunk)
                self.outbox.put_nowait((generation, parse(bytes(data))))
