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
import threading
import time
from collections import deque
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


class Collector(threading.Thread):
    """One worker, one child, at most one outstanding exchange. No GTK calls."""

    def __init__(self, route):
        super().__init__(daemon=False)
        self.route = route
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
        path, expected, pid = self.route
        try:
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

    def serve(self, child):
        path, expected, _ = self.route
        os.set_blocking(child.stdin.fileno(), False)
        with selectors.DefaultSelector() as selector:
            selector.register(child.stdout, selectors.EVENT_READ)
            while not self.stop.is_set():
                try:
                    generation, deadline = self.inbox.get(timeout=.2)
                except queue.Empty:
                    if child.poll() is not None or selector.select(0):
                        raise ValueError
                    continue
                if identity(path) != expected or selector.select(0) or time.monotonic() >= deadline:
                    raise ValueError
                with self.lock:
                    if generation != self.generation or self.stop.is_set():
                        self.outbox.put_nowait((generation, None))
                        continue
                    if os.write(child.stdin.fileno(), b'1\n') != 2:
                        raise ValueError
                data = bytearray()
                while b'\n' not in data:
                    if self.stop.is_set() or time.monotonic() >= deadline:
                        raise ValueError
                    if selector.select(.1):
                        chunk = os.read(child.stdout.fileno(), LIMIT + 1 - len(data))
                        if not chunk or len(data) + len(chunk) > LIMIT:
                            raise ValueError
                        data.extend(chunk)
                self.outbox.put_nowait((generation, parse(bytes(data))))
