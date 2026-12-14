"""From desktop: python -B manual_ssh_test.py [path/to/vulporyn.exe]."""
import ctypes
import os
from pathlib import Path
import subprocess
import sys
import time

import psutil
import win32con as wc
import win32gui as g

from ssh_manager_test import wait, windows
from upload_fixture import fixture
from upload_test import START, UPLOAD, UploadApp, click, drop, tree

ALIAS = 'manual-upload.invalid'
SSH = Path(os.environ['SystemRoot']) / 'System32/OpenSSH/ssh.exe'


def command(f, direct):
    config = f.tmp / 'manual ssh.conf'
    config.write_text(f'''Host {ALIAS} 127.0.0.1
    HostName 127.0.0.1
    Port {f.port}
    User {f.user}
    UserKnownHostsFile "{(f.app / 'known_hosts').as_posix()}"
    GlobalKnownHostsFile none
    StrictHostKeyChecking yes
    UpdateHostKeys no
    IdentityFile "{Path(f.key).as_posix()}"
    IdentitiesOnly yes
    IdentityAgent none
    ForwardAgent no
    ProxyCommand none
    ProxyJump none
    BatchMode yes
''', encoding='ascii')
    args = ['-F', str(config.resolve())]
    return args + (['-p', str(f.port), f'{f.user}@127.0.0.1'] if direct else [ALIAS])


def connect(app, f, args):
    # Only the disposable CMD gets this PATH; Git's ssh.exe may otherwise win.
    root = psutil.Process(app.p.pid)
    wait(lambda: any(p.name().lower() == 'cmd.exe' for p in root.children(recursive=True)), 'CMD')
    line = subprocess.list2cmdline(['ssh.exe', *args])
    for char in f'set "PATH={SSH.parent}"\r{line}\r':
        g.PostMessage(app.h, wc.WM_CHAR, ord(char), 0)
    wait(f.ready.is_set, f'no fixture PTY: {line}', 12)
    matches = [p for p in root.children(recursive=True) if p.name().lower() == 'ssh.exe'
               and Path(p.exe()) == SSH and p.cmdline()[1:] == args]
    assert len(matches) == 1, 'cannot uniquely identify fixture ssh.exe'
    print('Connected:', line, flush=True)
    return matches[0]


def text(dialog, control):
    buf = ctypes.create_unicode_buffer(1024)
    g.SendMessage(g.GetDlgItem(dialog, control), wc.WM_GETTEXT, len(buf), ctypes.addressof(buf))
    return buf.value


def review(app, f, path):
    assert not windows(app.p.pid, UPLOAD)
    drop(app.h, [path])
    dialog = wait(lambda: windows(app.p.pid, UPLOAD),
                  'manual SSH PTY connected but WM_DROPFILES did not open VulporynUpload')[0]
    assert not windows(app.p.pid, 'VulporynSSH')
    endpoint = text(dialog, 304)
    assert f'{f.user}@127.0.0.1:{f.port}' in endpoint, endpoint
    assert path.name in text(dialog, 305)
    assert not g.IsWindowEnabled(g.GetDlgItem(dialog, 302))
    return dialog


def destination(dialog):
    assert g.SendMessage(g.GetDlgItem(dialog, 301), wc.WM_SETTEXT, 0, '/target')
    assert g.IsWindowEnabled(g.GetDlgItem(dialog, 302))
    click(dialog, START)


def run(exe, f, direct):
    args = command(f, direct)
    path = f.tmp / 'manual upload.bin'
    path.write_bytes(bytes(range(256)))
    app = UploadApp(exe, f)
    child = None
    try:
        child = connect(app, f, args)
        dialog = review(app, f, path)
        destination(dialog)
        app.finish(dialog)
        assert (f.target / path.name).read_bytes() == path.read_bytes()
        assert child.is_running() and f.ready.is_set()
        print('PASS: direct upload from CMD', args[-1])

        stale = f.tmp / 'must-not-send.bin'
        stale.write_bytes(b'disconnected')
        dialog = review(app, f, stale)
        before = tree(f.root), f.written, f.lookups.copy()
        child.terminate()
        child.wait(5)
        wait(lambda: not f.ready.is_set(), 'fixture PTY still connected')
        destination(dialog)
        wait(lambda: not g.IsWindow(dialog) or windows(app.p.pid, '#32770')
             or not g.IsWindowEnabled(g.GetDlgItem(dialog, 302))
             or any(word in text(dialog, 306).lower() for word in ('ssh', 'подключ', 'соедин', 'отключ')),
             'send was not refused after disconnect')
        for box in windows(app.p.pid, '#32770'):
            g.PostMessage(box, wc.WM_CLOSE, 0, 0)
            wait(lambda: not g.IsWindow(box), 'dismiss refusal')
        if g.IsWindow(dialog):
            g.PostMessage(dialog, wc.WM_CLOSE, 0, 0)
            wait(lambda: not g.IsWindow(dialog), 'dismiss disconnected review')
        drop(app.h, [stale])
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            assert app.p.poll() is None and g.IsWindow(app.h), 'terminal exited'
            assert not windows(app.p.pid, UPLOAD), 'reopened stale SSH connection'
            time.sleep(.05)
        assert (tree(f.root), f.written, f.lookups) == before, 'SFTP accessed after disconnect'
        print('PASS: disconnected review refused; fresh drop has no stale target')
    finally:
        try:
            if child is not None and child.is_running():
                child.terminate()
                child.wait(5)
        finally:
            app.close()


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Run without -O')
    default = Path(__file__).parent / 'target/framefix/release/vulporyn.exe'
    binary = Path(sys.argv[1] if len(sys.argv) > 1 else default).resolve(strict=True)
    for direct in (False, True):
        with fixture() as server:
            run(binary, server, direct)
        assert not server.tmp.exists()
