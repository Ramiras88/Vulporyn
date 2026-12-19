"""One-shot tmux operations, exclusively over an already open OpenSSH master."""

import os
import re
import selectors
import shlex
import stat
import subprocess
import time
from dataclasses import dataclass

LIMIT = 128 * 1024
UNKNOWN = 'Статус неизвестен. Проверьте SSH и обновите список перед повтором.'


@dataclass(frozen=True)
class Session:
    server: str
    sid: str
    created: str
    clients: int
    name: str
    path: str

    def __post_init__(self):
        if not (re.fullmatch(r'[1-9][0-9]{0,9}', self.server)
                and re.fullmatch(r'\$(?:0|[1-9][0-9]{0,9})', self.sid)
                and re.fullmatch(r'[1-9][0-9]{0,10}', self.created)
                and 0 <= self.clients <= 999999
                and _text(self.name, 256) and (not self.path or _folder(self.path))):
            raise ValueError(UNKNOWN)


@dataclass(frozen=True)
class Snapshot:
    user: str
    cwd: str
    items: tuple
    missing: bool = False


def _text(value, limit):
    return 0 < len(value) <= limit and value.isprintable()


def _folder(value):
    return value.startswith('/') and _text(value, 4096)


def parse(data):
    if len(data) > LIMIT or not data.endswith(b'\n'):
        raise ValueError(UNKNOWN)
    try:
        version, user, cwd, *rows, end = data[:-1].decode('utf8').split('\n')
        if (version != 'VP1' or not _text(user, 128) or not _folder(cwd) or len(rows) > 256
                or not (end == 'END' or (end == 'MISSING' and not rows))):
            raise ValueError
        items = {}
        for row in rows:
            server, sid, created, clients, name, path = row.split('\t')
            if sid in items or not re.fullmatch('[0-9]{1,6}', clients):
                raise ValueError
            items[sid] = Session(server, sid, created, int(clients), name, path)
        return Snapshot(user, cwd, tuple(items.values()), end == 'MISSING')
    except ValueError:
        raise ValueError(UNKNOWN) from None


# Remote argv contains only fixed scripts and strictly typed tmux IDs. In particular
# the user's command never goes through ssh argv, the VTE, or tmux's command parser.
_FIELDS = '#{pid}\t#{session_id}\t#{session_created}\t#{session_attached}\t#{session_name}\t#{pane_current_path}'
_LIST = r'''set -eu
printf 'VP1\n'
id -un
pwd -P
if ! command -v tmux >/dev/null 2>&1; then echo MISSING; exit; fi
if rows=$(LC_ALL=C.UTF-8 tmux list-sessions -F FORMAT 2>&1); then
  printf '%s\n' "$rows"
else
  case "$rows" in
    'no server running on '*|'error connecting to '*" (No such file or directory)") ;;
    *) exit 1 ;;
  esac
fi
echo END'''.replace('FORMAT', shlex.quote(_FIELDS))

# A private FIFO avoids putting the command into tmux pane_start_command,
# an interactive history, a disk file or the SSH process list. Do not feed even
# one byte until atomic new-session has succeeded. Never attach-or-create (-A).
_TASK = r'''task=$(timeout 8 /bin/sh -c 'IFS= read -r line < "$1" && printf %s "$line"' vp "$1") || exit 1
/bin/sh -c " $task"
rc=$?
unset task
printf '\n[exit %s]  Enter -> shell\n' "$rc"
IFS= read -r line || exit
exec "${SHELL:-/bin/sh}" -i'''
_CREATE = r'''set -eu
IFS= read -r user
IFS= read -r name
IFS= read -r folder
IFS= read -r task
[ "$(id -un)" = "$user" ]
cd -P "$folder"
if [ -z "$task" ]; then
  exec tmux new-session -d -P -F FORMAT -s "$name"
fi
command -v timeout >/dev/null
tmp=$(mktemp -d /tmp/vp-task.XXXXXXXXXX)
trap 'rm -f "$tmp/in"; rmdir "$tmp"' EXIT
mkfifo -m 600 "$tmp/in"
row=$(tmux new-session -d -P -F FORMAT -s "$name" /bin/sh -c WRAPPER vp "$tmp/in")
printf '%s\n' "$task" | timeout 6 /bin/sh -c 'cat > "$1"' vp "$tmp/in"
printf '%s\n' "$row"'''.replace('FORMAT', "'#{pid} #{session_id} #{session_created}'").replace('WRAPPER', shlex.quote(_TASK))


def creation(snapshot, name, cwd, command):
    if snapshot.missing or not _text(snapshot.user, 128):
        raise ValueError(UNKNOWN)
    if not re.fullmatch('[a-zA-Z0-9_][a-zA-Z0-9_-]{0,31}', name):
        raise ValueError('Имя: до 32 латинских букв, цифр, _ или дефисов. Не начинайте с дефиса.')
    if any(item.name == name for item in snapshot.items):
        raise ValueError('Имя занято. Выберите другое.')
    if not _folder(cwd):
        raise ValueError('Укажите полный путь на сервере, начиная с /.')
    if command and (not _text(command, 4096) or not command.strip()):
        raise ValueError('Нужна одна строка до 4096 символов или пустое поле.')
    return '\n'.join((snapshot.user, name, cwd, command, '')).encode('utf8')


def _target(item, kill):
    # Test on the same tmux server and queue the action there, not a second
    # connection by name after a shell-side has-session check. IDs can restart
    # at $0 when the server exits. Keep the ID literal through both parsers.
    if not isinstance(item, Session):
        raise ValueError(UNKNOWN)
    condition = ('#{==:#{pid}/#{session_id}/#{session_created},'
                 + f'{item.server}/{item.sid}/{item.created}' + '}')
    action = (f"kill-session -t '{item.sid}' ; display-message -p DONE" if kill
              else f"attach-session -t '{item.sid}'")
    return shlex.join(['tmux', 'if-shell', '-F', '-t', item.sid, condition,
                       action, 'display-message -p STALE' if kill else 'invalid-vp-target'])


def channel(socket, mode, item=None):
    if not socket or not re.fullmatch('/[a-zA-Z0-9_./-]+', socket):
        raise ValueError(UNKNOWN)
    argv = ['/usr/bin/ssh', '-F', 'none', '-S', socket, '-o', 'ControlMaster=no',
            '-o', 'ProxyCommand=/bin/false', '-o', 'BatchMode=yes', '-o', 'ForwardAgent=no',
            '-o', 'ForwardX11=no', '-o', 'ClearAllForwardings=yes', '-o', 'UpdateHostKeys=no',
            '-o', 'StrictHostKeyChecking=yes', '-e', 'none',
            '-tt' if mode in ('attach', 'plain') else '-T', '--', 'vp-mux.invalid']
    if mode == 'plain':
        return argv
    if mode in ('attach', 'kill'):
        script = 'exec ' + _target(item, mode == 'kill')
    elif mode in ('list', 'create'):
        script = _LIST if mode == 'list' else _CREATE
    else:
        raise ValueError(UNKNOWN)
    return argv + ['exec /bin/sh -c ' + shlex.quote('unset TMUX TMUX_PANE\n' + script)]


def identity(socket):
    info = os.lstat(socket)
    getuid = getattr(os, 'getuid', None)
    if not getuid or not stat.S_ISSOCK(info.st_mode) or info.st_uid != getuid():
        raise ValueError(UNKNOWN)
    return info.st_dev, info.st_ino, info.st_ctime_ns


def _exchange(argv, payload, cancel, timeout):
    # Never block the GTK thread or trust remote stdout/stderr to be finite.
    deadline = time.monotonic() + timeout
    output = bytearray()
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, bufsize=0) as child:
        assert child.stdin is not None and child.stdout is not None
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(child.stdout, selectors.EVENT_READ)
                if payload:
                    os.set_blocking(child.stdin.fileno(), False)
                    selector.register(child.stdin, selectors.EVENT_WRITE)
                else:
                    child.stdin.close()
                while selector.get_map() or child.poll() is None:
                    if cancel.is_set() or time.monotonic() >= deadline:
                        raise ValueError(UNKNOWN)
                    for key, _ in selector.select(.05):
                        if key.fileobj is child.stdin:
                            payload = payload[os.write(key.fd, payload):]
                            if not payload:
                                selector.unregister(child.stdin)
                                child.stdin.close()
                        else:
                            chunk = os.read(key.fd, 8192)
                            if not chunk:
                                selector.unregister(child.stdout)
                            output.extend(chunk)
                            if len(output) > LIMIT:
                                raise ValueError(UNKNOWN)
            if child.returncode or cancel.is_set():
                raise ValueError(UNKNOWN)
            return bytes(output)
        finally:
            if child.poll() is None:
                child.kill()


def request(socket, mode, cancel, *, item=None, payload=b'', expected=None, timeout=12):
    if cancel.is_set() or mode not in ('list', 'kill', 'create'):
        raise ValueError(UNKNOWN)
    try:
        if expected is not None and identity(socket) != expected:
            raise ValueError(UNKNOWN)
        result = _exchange(channel(socket, mode, item), payload, cancel, timeout)
        if mode == 'list':
            return parse(result)
        if mode == 'kill' and result == b'DONE\n':
            return None
        if mode == 'create' and result.endswith(b'\n'):
            server, sid, created = result[:-1].decode('ascii').split(' ')
            _, name, cwd, _, _ = payload.decode('utf8').split('\n')
            return Session(server, sid, created, 0, name, cwd)
    except (OSError, ValueError):
        pass
    raise ValueError(UNKNOWN)
