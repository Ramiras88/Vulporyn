"""python -B remote_abi_test.py: disposable MSVC ABI + two pinned local SFTP servers."""
import ctypes as c
import asyncio
import threading
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import _winapi
import stat
import time
from unittest.mock import patch
from upload_fixture import SCRATCH, fixture, asyncssh

W, I, U, P, B = c.c_wchar_p, c.c_int, c.c_ulonglong, c.c_void_p, c.c_bool
A = c.POINTER(W)
Progress = c.CFUNCTYPE(B, P, U, U, I, I, W)
Entry = c.CFUNCTYPE(B, P, W, U, I)


def args(f):
    if f is None:
        return []
    pin = f.tmp / 'known hosts'
    pin.write_bytes((f.app / 'known_hosts').read_bytes())
    return [str(Path(os.environ['SystemRoot']) / 'System32/OpenSSH/ssh.exe'), '-F', 'none',
            '-oBatchMode=yes', '-oIdentitiesOnly=yes', '-oIdentityAgent=none',
            f'-oUserKnownHostsFile="{pin.as_posix()}"', '-i', f.key, '-p', str(f.port),
            '--', f.user + '@127.0.0.1']


def arr(items):
    return (W * len(items))(*items), len(items)


def run(dll):
    lib = c.CDLL(dll)
    remote = lib.remote_run
    remote.argtypes = [A, I] * 5 + [W, P, Progress, Entry, W, I]
    remote.restype = I
    with fixture() as a, fixture() as b:
        def call(dest, paths=(), dst=None, src=a, expect=0, proceed=lambda *_: True, accept=True):
            rows, ticks = [], []
            error = c.create_unicode_buffer(512)

            @Progress
            def progress(_, *data):
                ticks.append(data)
                return proceed(*data)

            @Entry
            def entry(_, *data):
                rows.append(data)
                return accept

            code = remote(*arr(args(src)), None, 0, *arr(args(dst)), None, 0, *arr(paths),
                          str(dest), None, progress, entry, error, len(error))
            assert code == expect, (code, error.value, dest, paths, ticks[-1:])
            assert ticks
            return rows, ticks

        name = 'данные 漢.bin'
        payload = os.urandom(2097183)
        (a.target / name).write_bytes(payload)
        assert call('.')[0] == [('/', 0, 3), ('target', 0, 1)]
        assert call('/target')[0] == [('/target', 0, 3), (name, len(payload), 0)]
        assert len(call('/target', accept=False, expect=1)[0]) == 1
        call('/target/../target', expect=2)
        print('PASS: pinned home, absolute listing, Unicode size, entry cancel, traversal')

        pin = a.app / 'known_hosts'
        original = pin.read_bytes()
        try:
            pin.write_bytes(f'[127.0.0.1]:{a.port} '.encode() + b.host_public_key)
            assert not call('.', expect=2)[0]
        finally:
            pin.write_bytes(original)
        print('PASS: wrong host pin refused')

        tree = a.target / 'папка'
        (tree / 'empty').mkdir(parents=True)
        (tree / 'deep' / 'nested').mkdir(parents=True)
        (tree / 'deep' / 'nested' / 'data').write_bytes(b'\x00\xff')
        (tree / 'zero').touch()
        (tree / name).write_bytes(payload)
        (tree / 'keep').write_bytes(b'new')
        selected = ['/target/' + tree.name]
        pc = a.tmp / 'pc'
        out = pc / tree.name
        out.mkdir(parents=True)
        (out / 'keep').write_bytes(b'old')
        def verify(folder):
            assert (folder / 'keep').read_bytes() == b'old'
            assert (folder / name).read_bytes() == payload
            assert (folder / 'empty').is_dir() and (folder / 'zero').read_bytes() == b''
            assert (folder / 'deep/nested/data').read_bytes() == b'\x00\xff'
            assert not list(folder.rglob('*.part'))

        read = asyncssh.SFTPServer.read
        def short(server, file, offset, size):
            return read(server, file, offset, min(size, 8191))
        with patch.object(asyncssh.SFTPServer, 'read', short):
            ticks = call(pc, selected, expect=3)[1]
        verify(out)
        assert ticks[-1][0] == len(payload) + 2
        call(pc, ['/target/' + name])
        assert (pc / name).read_bytes() == payload
        conflict = a.tmp / 'conflict'
        conflict.mkdir()
        (conflict / tree.name).write_bytes(b'old')
        call(conflict, selected + ['/target/' + name], expect=3)
        assert (conflict / tree.name).read_bytes() == b'old' and (conflict / name).read_bytes() == payload
        assert len(list(conflict.iterdir())) == 2
        call(pc, ['/target/../target/' + name], expect=2)
        trap = a.tmp / 'trap'
        trap.mkdir()
        _winapi.CreateJunction(str(trap), str(pc / 'alias'))
        try:
            call(pc / 'alias', selected, expect=2)
            assert not list(trap.iterdir())
        finally:
            (pc / 'alias').rmdir()
        print('PASS: PC short reads, merge/skip, bytes, empty dir, empty file, junction')

        other = b.target / tree.name
        other.mkdir()
        (other / 'keep').write_bytes(b'old')
        ticks = call('/target', selected, b, expect=3)[1]
        verify(other)
        assert b.written == ticks[-1][0] == len(payload) + 2
        (a.root / 'back').mkdir()
        with patch.object(asyncssh.SFTPServer, 'read', short):
            call('/back', selected, a, b)
        verify(a.root / 'back' / tree.name)
        b.slow = True
        ticks = call('/target', ['/target/' + name], b, expect=1, proceed=lambda done, *_: not done)[1]
        b.slow = False
        assert ticks[-1][0] and not (b.target / name).exists() and not list(b.target.glob('*.part'))
        print('PASS: A -> B -> A byte equality, skip, short reads, in-flight relay cancellation and cleanup')

        upload = lib.upload_run
        upload.argtypes = [A, I] * 3 + [W, P, Progress, P, W, I]
        upload.restype = I
        error = c.create_unicode_buffer(512)
        assert upload(*arr(args(b)), None, 0, *arr([str(pc / name)]), '/target', None,
                      Progress(lambda *_: True), None, error, len(error)) == 0, error.value
        assert (b.target / name).read_bytes() == payload
        print('PASS: upload_run regression')

        # Malformed READDIR replies cannot be created as real NTFS names.
        (a.root / 'bad').mkdir()
        for unsafe in (b'../outside', b'..\\outside', b'c:evil', b'stream:ads', b'NUL.txt',
                       b'COM1 .txt', b'conout$', b'folder.', b'bad\x00name', b'\xff'):
            async def forged(server, path):
                yield asyncssh.SFTPName(unsafe, longname=b'fake', attrs=asyncssh.SFTPAttrs(
                    permissions=stat.S_IFREG | 0o600, size=1))
            with patch.object(asyncssh.SFTPServer, 'scandir', forged):
                call(pc, ['/bad'], expect=2)
            assert not (pc / 'outside').exists() and not (pc / 'bad').exists(), unsafe
        print('PASS: forged READDIR traversal, ADS, devices, trailing dot, NUL, malformed UTF-8')

        linked = a.root / 'linked'
        linked.mkdir()
        (linked / 'safe').write_bytes(b'ok')
        try:
            (linked / 'alias').symlink_to(tree, target_is_directory=True)
        except OSError as exc:
            if exc.winerror != 1314:
                raise
            print('No Windows symlink privilege; exercising SFTP link attributes instead')
        scan, lstat = asyncssh.SFTPServer.scandir, asyncssh.SFTPServer.lstat
        def linkattrs():
            return asyncssh.SFTPAttrs(permissions=stat.S_IFLNK | 0o777, size=10)
        async def links(server, path):
            async for row in scan(server, path):
                yield row
            if path == b'/linked' and not (linked / 'alias').is_symlink():
                yield asyncssh.SFTPName(b'alias', longname=b'link', attrs=linkattrs())
        def linkstat(server, path):
            if path == b'/linked/alias' and not (linked / 'alias').is_symlink():
                return linkattrs()
            if path == b'/target/alias':
                return linkattrs()
            return lstat(server, path)
        with patch.object(asyncssh.SFTPServer, 'scandir', links), patch.object(asyncssh.SFTPServer, 'lstat', linkstat):
            assert ('alias', 0, 2) in call('/linked')[0]
            call(pc, ['/linked'], expect=3)
            call('/target', ['/linked'], b, expect=3)
            call(pc, ['/linked/alias'], expect=3)
            call(pc, ['/linked/alias/keep'], expect=2)
            call('/target/alias', selected, b, expect=2)
            assert not a.lookups[b'/linked/alias/keep']
            for folder in (pc, b.target):
                assert (folder / 'linked/safe').read_bytes() == b'ok'
                assert not (folder / 'linked/alias').exists()
        print('PASS: SFTP symlink kind, nested skip, parent refusal, destination refusal')

        # Cancel after READ is outstanding, not during startup or after EOF.
        stalled = threading.Event()
        async def hang(server, file, offset, size):
            stalled.set()
            await asyncio.sleep(10)
            return read(server, file, offset, size)
        for dest, peer, root in ((trap, None, trap), ('/', b, b.root)):
            stalled.clear()
            calls = []
            def cancel(*_):
                if stalled.is_set():
                    calls.append(time.monotonic())
                return len(calls) < 3
            with patch.object(asyncssh.SFTPServer, 'read', hang):
                call(dest, ['/target/' + name], peer, expect=1, proceed=cancel)
            assert len(calls) == 3 and time.monotonic() - calls[0] < 4
            assert not (root / name).exists() and not list(root.glob('*.part')), root
        print('PASS: stalled READ watchdog, cancellation and staging cleanup on PC and relay')

        def truncated(server, file, offset, size):
            return b'' if offset else read(server, file, offset, size)
        with patch.object(asyncssh.SFTPServer, 'read', truncated):
            call(trap, ['/target/' + name], expect=2)
            call('/', ['/target/' + name], b, expect=2)
        def failed_write(server, file, offset, data):
            raise asyncssh.SFTPFailure('fixture write refusal')
        with patch.object(asyncssh.SFTPServer, 'write', failed_write):
            call('/', ['/target/' + name], b, expect=2)
        assert not list(trap.iterdir()) and not (b.root / name).exists() and not list(b.root.glob('*.part'))
        print('PASS: premature EOF and failed WRITE never publish incomplete files')


def build(driver=__file__):
    vc = Path(os.environ['ProgramFiles']) / 'Microsoft Visual Studio/2022/Community/VC/Auxiliary/Build/vcvars64.bat'
    src = Path(__file__).resolve().with_name('upload.cpp')
    with tempfile.TemporaryDirectory(dir=SCRATCH, prefix='remote-abi-') as tmp:
        env = dict(os.environ, TEMP=tmp, TMP=tmp, TMPDIR=tmp)
        env['PATH'] = str(Path(os.environ['ProgramFiles(x86)']) / 'Microsoft Visual Studio/Installer') + ';' + env['PATH']
        cmd = f'call "{vc}" >nul && cl /nologo /std:c++17 /EHsc /utf-8 /O2 /LD "{src}" advapi32.lib /link /OUT:test.dll /EXPORT:upload_run /EXPORT:remote_run'
        subprocess.run(cmd, cwd=tmp, env=env, shell=True, check=True)
        subprocess.run([sys.executable, '-B', str(Path(driver).resolve()), str(Path(tmp) / 'test.dll')],
                       cwd=tmp, env=env, check=True, timeout=180)


if __name__ == '__main__':
    build() if len(sys.argv) == 1 else run(sys.argv[1])
