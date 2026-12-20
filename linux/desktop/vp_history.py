"""One explicitly authorized snapshot of an SSH account's saved Bash history."""
import os
import re
import selectors
import subprocess
import threading
import time

from vp_monitor import launch
from vp_sessions import identity

HEADER = b'VPH1\n'
LIMIT = len(HEADER) + 65536

# Only recognize a narrow subset of simple diagnostic commands. This is a
# filter, never a source of suggestions; every result is a verbatim file line.
SIMPLE = re.compile(rb'(?:ls|pwd|cd|du|df|free|uptime|date|whoami|id|uname|ps|top|htop|ss|ip|'
                    rb'journalctl|systemctl|nginx|tail|head|cat|less|stat|lsblk|find|which|'
                    rb'git|docker|podman|kubectl|grep|wc|sort|hostname|tree|dmesg)'
                    rb'(?: +[a-zA-Z0-9_./-]+)*')
PRIVATE = re.compile(rb'pass|pwd[./_-]|secret|token|key|auth|bearer|basic|cookie|credential|login|'
                     rb'private|session|shadow|\.env|\.netrc|\.ssh|\.pem|\.p12|\.pfx|\.pgp|\.gpg|'
                     rb'id_rsa|id_ed|id_dsa|id_ecdsa|gh[pousr]_|glpat-|sk-|akia|asia[0-9]|xox.|eyj|'
                     rb' -p| -u\S|[a-z0-9_-]{16}|[0-9a-f]{12}|[\w-]+\.[\w-]+\.[\w-]+', re.I)
COMPOUND = re.compile(rb'\b(?:if|for|select|case|while|until|function|coproc|do|then|else|elif)\b')


def ambiguous(line):
    # Bash can save literal newlines. Never restart inside a possible payload,
    # even at a timestamp-looking line. Inspect raw bytes *before* size/UTF-8
    # rejection: a malformed or very long opener can hide a continuation too.
    if b'-----BEGIN' in line:
        return True
    if line.lstrip(b' \t').startswith(b'#'):
        return False
    if (b'<<' in line or COMPOUND.search(line)
            or re.search(rb'[\\`{}()]|\[\[|(?:\|&?|&&)\s*(?:#.*)?$', line)):
        return True
    quote = None
    for c in line:
        if c == quote:
            quote = None
        elif quote is None:
            if c == ord('#'):
                return b'"' in line or b"'" in line
            if c in b'"\'':
                quote = c
    return quote is not None


def parse(frame, *, ranked=False):
    if len(frame) > LIMIT or not frame.startswith(HEADER):
        raise ValueError
    recent = {}
    for line in frame[len(HEADER):].split(b'\n')[:-1]:
        if ambiguous(line):
            break
        if len(line) <= 512 and SIMPLE.fullmatch(line) and not PRIVATE.search(line):
            text = line.decode('ascii')
            count = recent.pop(text, 0)
            recent[text] = count + 1
    newest = reversed(recent)
    # Stable ties preserve recency. The standalone search remains newest-first.
    if ranked:
        return tuple(sorted(newest, key=recent.__getitem__, reverse=True)[:256])
    return tuple(newest)[:256]


class Reader(threading.Thread):
    """One read, including EOF and successful child exit, within six seconds."""

    def __init__(self, route, *, ranked=False):
        super().__init__(daemon=False)
        self.ranked = ranked
        self.route = route
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.child = self.result = None
        self.deadline = time.monotonic() + 6

    def close(self):
        with self.lock:
            self.stop.set()
            self.result = None
        if self.child is not None:
            self.child.kill()

    def remaining(self):
        seconds = self.deadline - time.monotonic()
        if self.stop.is_set() or seconds <= 0:
            raise ValueError
        return seconds

    def read(self, child):
        buf = bytearray()
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(child.stdout, selectors.EVENT_READ)
                while True:
                    if not selector.select(min(.1, self.remaining())):
                        continue
                    chunk = os.read(child.stdout.fileno(), min(8192, LIMIT + 1 - len(buf)))
                    if not chunk:
                        break
                    if len(buf) + len(chunk) > LIMIT:
                        raise ValueError
                    buf.extend(chunk)
            if child.wait(timeout=self.remaining()) != 0:
                raise ValueError
            return parse(buf, ranked=self.ranked)
        finally:
            buf[:] = b'\0' * len(buf)

    def run(self):
        if self.stop.is_set():
            return
        path, expected, pid = self.route
        try:
            fd = os.open(path, os.O_PATH | os.O_NOFOLLOW)
            try:
                if self.stop.is_set() or identity(path) != expected:
                    return
                self.child = launch(fd, expected, pid, self.stop, history=True)
                with self.child as child:
                    try:
                        items = self.read(child)
                    finally:
                        child.kill()
            finally:
                os.close(fd)
            if identity(path) == expected:
                with self.lock:
                    self.remaining()
                    self.result = items
        except (ValueError, OSError, subprocess.SubprocessError):
            pass  # Only an unavailable state reaches GTK. No stderr or payload.
