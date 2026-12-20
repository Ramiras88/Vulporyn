"""One opt-in per saved key profile. No key contents, shell input or commands."""

import hashlib
import os
import re
import stat
from dataclasses import replace

from vp_core import SSHBook, SSHProfile


def _token(profile, nonce):
    info = os.stat(profile.key)
    if not stat.S_ISREG(info.st_mode) or not os.access(profile.key, os.R_OK):
        raise ValueError
    # No key read or fingerprint. A new consent after deletion gets a new nonce.
    fields = (nonce, profile.label, profile.key, info.st_dev, info.st_ino,
              info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return nonce + hashlib.sha256(repr(fields).encode()).hexdigest()


def current(profile):
    try:
        return bool(isinstance(profile, SSHProfile) and profile.retry
                    and profile.retry == _token(profile, profile.retry[:32]))
    except (OSError, ValueError):
        return False


def consent(profile):
    if profile.auth != "key":
        raise ValueError("Автоповтор доступен только для входа по ключу.")
    try:
        return replace(profile, retry=_token(profile, os.urandom(16).hex()))
    except (OSError, ValueError) as err:
        raise ValueError("Для автоповтора нужен доступный файл ключа.") from err


def allowed(profile, path):
    if not current(profile):
        return False
    try:
        return any(p.endpoint == profile.endpoint and p.for_session() == profile.for_session()
                   for p in SSHBook(path).items)
    except (OSError, ValueError):
        return False


# Only OpenSSH's local event stream (-E), never stderr, PTY text or keystrokes.
# ~. and a broken connection can BOTH end with Exit status -1. Require the
# master to shut down before the still-open interactive channel. Extra events
# (local filter stop, remote exit request, mux stop, etc.) invalidate the proof.
_EVENTS = ('clientloop.c:client_loop', 'clientloop.c:client_status_confirm',
           'channels.c:channel_free', 'channels.c:channel_handle_rfd',
           'clientloop.c:client_input_channel_req', 'mux.c:mux_master_process_terminate',
           'channels.c:channel_input_oclose', 'channels.c:channel_input_ieof')
_VERBOSE = 'LogVerbose=' + ','.join(name + '():*' for name in _EVENTS)
_LOCAL = re.compile(rb'(?:debug[123]: )?([a-z]+\.c:\w+)\(\):[0-9]+ \(pid=([0-9]+)\): (.*)')


class LossProof:
    """Complete, ordered local OpenSSH shutdown. Unknown format = manual."""

    def __init__(self, socket):
        self.pending = b''
        self.pid = None
        self.step = 0
        loop, confirm, free = (name.encode() for name in _EVENTS[:3])
        self.events = (
            (loop, rb'Entering interactive session\.'),
            (loop, rb'pledge: id'),
            (confirm, rb'PTY allocation request accepted on channel 1'),
            (confirm, rb'shell request accepted on channel 1'),
            (free, b'channel 0: free: ' + re.escape(os.fsencode(socket)) + b', nchannels 2'),
            (free, rb'channel 1: free: client-session, nchannels 1'),
            (loop, rb'Transferred: sent \d+, received \d+ bytes, in [0-9.,]+ seconds'),
            (loop, rb'Bytes per second: sent [0-9.,]+, received [0-9.,]+'),
            (loop, rb'Exit status -1'),
        )

    def feed(self, chunk):
        lines = (self.pending + chunk).split(b'\n')
        self.pending = lines.pop()
        visible = bytearray()
        for line in lines:
            event = _LOCAL.fullmatch(line.removesuffix(b'\r'))
            if not event:
                self.step = -1
                visible.extend(line + b'\n')  # Keep ordinary client warnings visible.
                continue
            source, pid, text = event.groups()
            # LogVerbose also prefixes real errors. Show their message even
            # after an earlier event has already ruled out an automatic retry.
            if not line.startswith(b'debug') and not text.startswith((b'Transferred: ', b'Bytes per second: ')):
                visible.extend(text + b'\r\n')
            if self.pid is None:
                self.pid = pid
            if self.pid != pid or not 0 <= self.step < len(self.events):
                self.step = -1
                continue
            expected, pattern = self.events[self.step]
            if source != expected or not re.fullmatch(pattern, text):
                self.step = -1
            else:
                self.step += 1
        if len(self.pending) > 4096:
            self.step = -1
            visible.extend(self.pending)
            self.pending = b''
        return bytes(visible)

    def confirmed(self, pid):
        return not self.pending and self.step == len(self.events) and self.pid == str(pid).encode()


class LossWatch:
    """Bounded per-child FIFO in the private runtime directory. No log file."""

    def __init__(self, socket, term, glib):
        # -E opens with O_CREAT. Remove the parent at teardown too, so a
        # late-starting child cannot recreate the FIFO as a regular log.
        self.directory = socket + '.watch'
        self.path = os.path.join(self.directory, 'events')
        self.term, self.glib = term, glib
        self.proof = LossProof(socket)
        self.fd = self.watch = None
        self.read_failed = False
        self.closed = False
        os.mkdir(self.directory, 0o700)
        try:
            os.mkfifo(self.path, 0o600)
            self.fd = os.open(self.path, os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW)
            self.watch = glib.io_add_watch(self.fd, glib.PRIORITY_DEFAULT,
                                           glib.IO_IN | glib.IO_ERR | glib.IO_HUP, self._read)
        except (OSError, glib.Error):
            self.close()
            raise

    def options(self):
        return ['-E', self.path, '-o', 'IgnoreUnknown=LogVerbose', '-o', _VERBOSE]

    def _read(self, fd, condition):
        if self.closed or self.fd != fd:
            return False
        if condition & (self.glib.IO_ERR | self.glib.IO_HUP):
            return self._stop_reading()
        try:
            self._chunk()
            self.read_failed = False
        except BlockingIOError:
            pass
        except OSError:
            self.proof.step = -1
            if self.read_failed:
                return self._stop_reading()
            self.read_failed = True  # Keep draining after a transient fault.
        return True

    def _stop_reading(self):
        self.proof.step = -1
        self.watch = None  # Returning False removes this GLib source.
        self.close()  # Never leave an unserviced reader blocking the writer.
        return False

    def _chunk(self):
        chunk = os.read(self.fd, 8192)
        if not chunk:
            raise OSError('Closed SSH event pipe')
        visible = self.proof.feed(chunk)
        if visible:
            self.term.feed(visible)

    def finish(self, pid):
        # VTE's child-exited can run before the last GLib IO callback.
        if self.closed:
            return False
        try:
            for _ in range(16):
                self._chunk()
        except BlockingIOError:
            return self.proof.confirmed(pid)
        except OSError:
            pass
        finally:
            self.close()
        return False

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.watch:
            self.glib.source_remove(self.watch)
            self.watch = None
        # Retire the entire name atomically, before unlinking the FIFO. If
        # rename fails, leave the FIFO in place for runtime directory cleanup;
        # never expose an empty original directory to a delayed -E O_CREAT.
        retired = self.directory + '.closed'
        try:
            os.rename(self.directory, retired)
        except OSError:
            return
        finally:
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None
        try:
            os.unlink(os.path.join(retired, 'events'))
        except OSError:
            pass
        try:
            os.rmdir(retired)
        except OSError:
            pass
