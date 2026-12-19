"""python -B edit_abi_test.py: headless MSVC DLL, pinned OpenSSH and disposable loopback SFTP."""
import ctypes as c
from contextlib import contextmanager, ExitStack
import os
import stat
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from unittest.mock import patch

from remote_abi_test import A, B, I, P, W, SCRATCH, args, arr, asyncssh, fixture
import win32event

Cancel = c.CFUNCTYPE(B, P)
Receive = c.CFUNCTYPE(None, P, P, I)
LIMIT = 1 << 20
NAME = 'данные 漢.txt'
PATH = '/target/' + NAME
BASE = b'\xef\xbb\xbfOld\r\n\x00\xff'


@contextmanager
def posix_modes(file):
    """Use actual files and v3 operations; model only POSIX mode bits by file ID on NTFS."""
    server = asyncssh.SFTPServer
    open_file, mkdir, lstat, fstat = server.open, server.mkdir, server.lstat, server.fstat
    modes = {file.stat().st_ino: 0o640}

    def create(s, path, flags, attrs):
        if flags & 2:
            assert flags & (8 | 32) == (8 | 32) and not flags & 16
            assert attrs.permissions == 0o600 and path not in (PATH.encode(), (PATH + '.mine').encode())
        handle = open_file(s, path, flags, attrs)
        if flags & 8:
            modes[os.fstat(handle.fileno()).st_ino] = attrs.permissions
        return handle

    def folder(s, path, attrs):
        assert attrs.permissions == 0o700
        mkdir(s, path, attrs)
        modes[lstat(s, path).st_ino] = attrs.permissions

    def attrs(info):
        a = asyncssh.SFTPAttrs.from_local(info)
        if info.st_ino in modes:
            a.permissions = stat.S_IFMT(info.st_mode) | modes[info.st_ino]
        return a

    def chmod(s, handle, attrs):
        assert attrs.uid is None and attrs.gid is None and attrs.size is None
        assert attrs.permissions == 0o640
        modes[fstat(s, handle).st_ino] = attrs.permissions

    with ExitStack() as stack:
        for name, fn in [('open', create), ('mkdir', folder), ('fsetstat', chmod),
                         ('lstat', lambda s, p: attrs(lstat(s, p))),
                         ('fstat', lambda s, h: attrs(fstat(s, h)))]:
            stack.enter_context(patch.object(server, name, fn))
        yield modes


def run(dll):
    lib = c.CDLL(dll)
    assert hasattr(lib, 'edit_run'), 'missing edit_run C ABI'
    edit = lib.edit_run
    edit.argtypes = [A, I, A, I, P, W, I, c.c_char_p, I, c.c_char_p, I, P, Cancel, Receive, W, I]
    edit.restype = I
    with fixture() as f:
        file = f.target / NAME
        file.write_bytes(BASE)
        live = win32event.CreateEvent(None, True, False, None)

        def call(mode=0, original=None, draft=None, *, expect=0, data=None, path=PATH,
                 guard=int(live), cancel=lambda: False, length=None):
            outputs, threads = [], []
            err = c.create_unicode_buffer(512)

            @Receive
            def receive(ctx, buf, size):
                threads.append((ctx, threading.get_ident()))
                outputs.append(c.string_at(buf, size))

            @Cancel
            def cancelled(ctx):
                threads.append((ctx, threading.get_ident()))
                return cancel()

            code = edit(*arr(args(f)), None, 0, guard, path, mode, original, len(original or b''),
                        draft, len(draft or b'') if length is None else length,
                        123, cancelled, receive, err, len(err))
            assert code == expect, (code, err.value, path, mode, expect)
            assert all(t == (123, threading.get_ident()) for t in threads)
            assert outputs == ([] if data is None else [data]), [len(x) for x in outputs]
            assert bool(err.value) == (code == 2), (code, err.value)
            return err.value

        call(data=BASE)
        file.write_bytes(b'')
        call(data=b'')
        payload = bytes(range(256)) * (LIMIT // 256)
        file.write_bytes(payload)
        read = asyncssh.SFTPServer.read
        with patch.object(asyncssh.SFTPServer, 'read', lambda s, h, o, n: read(s, h, o, min(n, 8191))):
            call(data=payload)
        file.write_bytes(payload + b'x')
        call(expect=2)
        file.write_bytes(BASE)
        print('PASS: raw, empty, Unicode, 1 MiB short READs, oversized file refused')

        for bad in ('/', '/target', 'relative', '/target/../target/a', PATH + '/', '/target/missing'):
            for mode in range(3):
                call(mode, BASE, b'draft', path=bad, expect=2)
        call(3, expect=2)
        for n in (-1, LIMIT + 1, 1):
            call(1, BASE, None, length=n, expect=2)
        call(1, payload + b'!', b'', expect=2)
        call(guard=None, expect=1)
        dead = win32event.CreateEvent(None, True, True, None)
        call(1, BASE, b'no', guard=int(dead), expect=1)
        call(2, BASE, b'no', cancel=lambda: True, expect=1)
        with fixture() as other:
            pin = f.app / 'known_hosts'
            good = pin.read_bytes()
            try:
                pin.write_bytes(f'[127.0.0.1]:{f.port} '.encode() + other.host_public_key)
                call(expect=2)
            finally:
                pin.write_bytes(good)
        server = asyncssh.SFTPServer
        for op in ('realpath', 'lstat'):
            normal = getattr(server, op)
            for victim in (PATH.encode(), b'/target'):
                def changed(s, p):
                    if p == victim:
                        if op == 'realpath':
                            return b'/alias'
                        return asyncssh.SFTPAttrs(permissions=0o120777, size=1)
                    return normal(s, p)
                with patch.object(server, op, changed):
                    for mode in range(3):
                        call(mode, BASE, b'no', expect=2)
        assert file.read_bytes() == BASE and f.written == 0
        print('PASS: bad arguments, absent/non-file base, guard, cancel, wrong pin, links and aliases')

        # Windows stat() cannot represent POSIX owner/group/mode. Exercise the
        # fail-closed path on that server before adding the permission adapter.
        call(1, BASE, b'should never leave memory', expect=2)
        assert not f.written and file.read_bytes() == BASE
        with posix_modes(file) as modes:
            mine = file.with_name(NAME + '.mine')
            call(1, b'not base', b'draft', expect=3, data=BASE)
            assert not f.written
            call(2, b'stale', b'mine')
            assert mine.read_bytes() == b'mine' and modes[mine.stat().st_ino] == 0o600
            call(2, BASE, b'other', expect=2)
            assert mine.read_bytes() == b'mine' and file.read_bytes() == BASE
            mine.unlink()
            handler = asyncssh.sftp.SFTPServerHandler
            extensions = [e for e in handler._extensions if e[0] != b'posix-rename@openssh.com']
            with patch.object(handler, '_extensions', extensions):
                call(1, BASE, payload)
                assert file.read_bytes() == payload and modes[file.stat().st_ino] == 0o640
                call(1, payload, b'')
                assert file.read_bytes() == b''
                call(1, b'', BASE)
            assert file.read_bytes() == BASE and list(f.target.iterdir()) == [file]
            for mode in (0o444, 0o4644, 0o2640, 0o1640):
                modes[file.stat().st_ino] = mode
                call(1, BASE, b'no', expect=2)
                assert file.read_bytes() == BASE
            modes[file.stat().st_ino] = 0o640
            print('PASS: no-clobber .mine, conflict bytes, private stage, modes, v3-only replacement')

            def clean(expected=BASE):
                assert file.read_bytes() == expected and list(f.target.iterdir()) == [file]

            def refused(*_):
                raise asyncssh.SFTPFailure('fixture refusal')

            for operation in ('write', 'fsetstat', 'rename'):
                with patch.object(server, operation, refused):
                    call(1, BASE, b'draft', expect=2)
                clean()
            call(1, BASE, payload, cancel=lambda: bool(list(f.target.rglob('*.part'))), expect=1)
            clean()
            rename = server.rename
            late = BASE.replace(b'Old', b'New')

            def change(path):
                info = path.stat()
                path.write_bytes(late)
                os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))

            realpath = server.realpath
            for at_rename in (False, True):
                moves = []

                def race(s, old, new):
                    moves.append((old, new))
                    if at_rename and old == PATH.encode():
                        change(file)
                    return rename(s, old, new)

                def lookup(s, p):
                    if not at_rename and p == PATH.encode() and list(f.target.rglob('*.part')):
                        change(file)
                    return realpath(s, p)

                with patch.object(server, 'rename', race), patch.object(server, 'realpath', lookup):
                    call(1, BASE, b'draft', data=late, expect=3)
                assert len(moves) == (2 if at_rename else 0), moves
                clean(late)
                file.write_bytes(BASE)
            print('PASS: failed writes/chmod/move, cancel, same-metadata changes before and at rename')

            def fail_publish(s, old, new):
                if old.endswith(b'.part') and new == PATH.encode():
                    refused()
                return rename(s, old, new)

            with patch.object(server, 'rename', fail_publish):
                call(1, BASE, b'draft', expect=2)
            clean()

            ending = win32event.CreateEvent(None, True, False, None)

            def lost_session(s, old, new):
                result = rename(s, old, new)
                if old == PATH.encode():
                    win32event.SetEvent(ending)
                return result

            with patch.object(server, 'rename', lost_session):
                call(1, BASE, b'draft', expect=1, guard=int(ending))
            clean()

            def occupied(s, old, new):
                if old.endswith(b'.part'):
                    (f.root / new.decode().lstrip('/')).write_bytes(b'racer')
                return rename(s, old, new)

            with patch.object(server, 'rename', occupied):
                call(2, BASE, b'draft', expect=2)
                assert mine.read_bytes() == b'racer'
                mine.unlink()
                err = call(1, BASE, b'draft', expect=2)
            backup, = (p for p in f.target.iterdir() if p != file)
            assert file.read_bytes() == b'racer' and backup.read_bytes() == BASE and backup.name in err
            file.unlink()
            backup.rename(file)
            print('PASS: rollback on failure/session exit, no-clobber publish/restore, backup recovery name')

            def alter_backup(s, old, new):
                result = rename(s, old, new)
                if new == PATH.encode():
                    backup, = f.target.glob('*.bak')
                    change(backup)
                return result

            with patch.object(server, 'rename', alter_backup):
                err = call(1, BASE, b'draft', expect=2)
            backup, = f.target.glob('*.bak')
            assert backup.read_bytes() == late and backup.name in err and file.read_bytes() == b'draft'
            backup.unlink()
            file.write_bytes(BASE)
            # A change in the final absence probe must not replace the copy.
            previous_stat = server.lstat
            touched = []
            def replace_during_check(s, path):
                if path == (PATH + '.mine').encode() and not touched:
                    parts = list(f.target.rglob('*.part'))
                    if parts:
                        parts[0].write_bytes(b'other')
                        touched.append(parts[0])
                return previous_stat(s, path)
            with patch.object(server, 'lstat', replace_during_check):
                call(2, BASE, b'draft', expect=2)
            assert touched and not mine.exists() and touched[0].read_bytes()==b'other'
            touched[0].unlink()
            touched[0].parent.rmdir()
            print('PASS: last absence probe cannot substitute a copy stage')
            write = server.write

            def substituted(s, h, offset, data):
                return write(s, h, offset, b'X' * len(data))

            with patch.object(server, 'write', substituted):
                call(1, BASE, b'draft', expect=2)
            stage, = f.target.rglob('*.part')
            assert stage.read_bytes() == b'XXXXX' and file.read_bytes() == BASE
            print('PASS: unverified changed backup and substituted stage not deleted')


def build():
    vc = Path(os.environ['ProgramFiles']) / 'Microsoft Visual Studio/2022/Community/VC/Auxiliary/Build/vcvars64.bat'
    src = Path(__file__).resolve().with_name('upload.cpp')
    with tempfile.TemporaryDirectory(dir=SCRATCH, prefix='edit-abi-') as tmp:
        env = dict(os.environ, TEMP=tmp, TMP=tmp, TMPDIR=tmp, PYTHONUTF8='1', HOME=tmp,
                   USERPROFILE=tmp, APPDATA=tmp, LOCALAPPDATA=tmp, PYTHONNOUSERSITE='1',
                   VSCMD_SKIP_SENDTELEMETRY='1')
        env['PATH'] = str(Path(os.environ['ProgramFiles(x86)']) / 'Microsoft Visual Studio/Installer') + ';' + env['PATH']
        cmd = (f'call "{vc}" >nul && cl /nologo /std:c++17 /EHsc /utf-8 /O2 /LD "{src}" advapi32.lib '
               '/link /OUT:test.dll /EXPORT:edit_run')
        for command in (cmd, [sys.executable, '-B', '-u', str(Path(__file__).resolve()), str(Path(tmp) / 'test.dll')]):
            child = subprocess.run(command, cwd=tmp, env=env, shell=isinstance(command, str), timeout=180,
                                   creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            print(child.stdout.decode('oem' if isinstance(command, str) else 'utf-8', errors='replace'), end='')
            child.check_returncode()


if __name__ == '__main__':
    build() if len(sys.argv) == 1 else run(sys.argv[1])
