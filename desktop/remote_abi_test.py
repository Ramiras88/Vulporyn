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
import upload_fixture
from upload_fixture import fixture, asyncssh

# Keep the DLL, fixture roots and ephemeral keys together on scratch storage.
SCRATCH = upload_fixture.SCRATCH
if 'TMPDIR' in os.environ:
    tmpdir = Path(os.environ['TMPDIR']).resolve()
    if tmpdir.is_relative_to(SCRATCH):
        SCRATCH = upload_fixture.SCRATCH = tmpdir

W, I, U, P, B = c.c_wchar_p, c.c_int, c.c_ulonglong, c.c_void_p, c.c_bool
A = c.POINTER(W)
Progress = c.CFUNCTYPE(B, P, U, U, I, I, W)
Entry = c.CFUNCTYPE(B, P, W, U, I)
Resolve = c.CFUNCTYPE(I, P, W, I, I, U, U, B)


def args(f, alias=None):
    if f is None:
        return []
    pin = f.tmp / 'known hosts'
    pin.write_bytes((f.app / 'known_hosts').read_bytes())
    return [str(Path(os.environ['SystemRoot']) / 'System32/OpenSSH/ssh.exe'), '-F', 'none',
            '-oBatchMode=yes', '-oIdentitiesOnly=yes', '-oIdentityAgent=none',
            f'-oUserKnownHostsFile="{pin.as_posix()}"', '-i', f.key, '-p', str(f.port),
            '-oHostName=127.0.0.1', '--', f.user + '@' + (alias or '127.0.0.1')]


def arr(items):
    return (W * len(items))(*items), len(items)


def run(dll):
    lib = c.CDLL(dll)
    remote = lib.remote_run
    remote.argtypes = [A, I] * 5 + [W, P, Progress, Entry, W, I]
    remote.restype = I
    resolving = lib.remote_resolve
    resolving.argtypes = remote.argtypes + [B, Resolve]
    resolving.restype = I
    checked = lib.remote_checked
    checked.argtypes = resolving.argtypes + [c.POINTER(I)]
    checked.restype = I
    with fixture() as a, fixture() as b:
        def call(dest, paths=(), dst=None, src=a, expect=0, proceed=lambda *_: True, accept=True,
                 resolve=None, same=None, kinds=..., aliases=False):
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

            left = args(src, 'vp-left' if aliases else None)
            right = args(dst, 'vp-right' if aliases else None)
            inputs = (*arr(left), None, 0, *arr(right), None, 0, *arr(paths),
                      str(dest), 123, progress, entry, error, len(error))
            same_endpoint = (src is dst and not aliases) if same is None else same
            if kinds is not ...:
                assert kinds is None or len(kinds) == len(paths)
                vector = None if kinds is None else (I * len(kinds))(*kinds)
                code = checked(*inputs, same_endpoint, Resolve(resolve) if resolve else Resolve(), vector)
            elif resolve is None:
                code = remote(*inputs)
            else:
                code = resolving(*inputs, same_endpoint, Resolve(resolve))
            assert code == expect, (code, error.value, dest, paths, ticks[-1:])
            assert ticks
            return rows, ticks

        name = 'данные 漢.bin'
        payload = os.urandom(2097183)
        (a.target / name).write_bytes(payload)
        assert call('.')[0] == [('/', 0, 3), ('target', 0, 1)]
        assert call('.', kinds=None)[0] == [('/', 0, 3), ('target', 0, 1)]
        assert call('/target')[0] == [('/target', 0, 3), (name, len(payload), 0)]
        assert len(call('/target', accept=False, expect=1)[0]) == 1
        call('/target/../target', expect=2)
        assert call('~')[0] == call('.')[0]
        assert call('~/target')[0] == [('/target', 0, 3), (name, len(payload), 0)]
        for invalid in ('~other', '~/../target', '~//target', '~/./target', r'~\target'):
            call(invalid, expect=2)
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
        upload_conflicts(upload, pc, b)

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

        checked_selection(a, b, call)
        alias_routes(a, b, call)
        conflicts(a, b, call)


def alias_routes(a, b, call):
    # Distinct OpenSSH destination tokens, forced to 127.0.0.1 with the
    # fixture's real pin and port. The caller cannot identify the endpoint.
    left, right = a.root / 'aliases', b.root / 'aliases'
    left.mkdir()
    right.mkdir()
    source, target = left / 'busy', right / 'busy'
    source.write_bytes(b'new')
    target.write_bytes(b'old')
    stamp = source.stat().st_mtime_ns
    os.utime(target, ns=(stamp, stamp))
    paths = ['/aliases/busy']
    prompts = []
    call('/aliases', paths, b, kinds=[0], aliases=True, resolve=lambda *args: prompts.append(args) or 4)
    assert prompts and prompts[0][-1] and target.read_bytes() == b'new'
    assert not list(right.glob('*.part'))
    print('PASS: independent roots, identical absolute paths, sizes and times allow replacement')

    identity = source.stat().st_ino
    before = a.written
    for kinds in ([0], ...):
        prompts.clear()
        call('/aliases', paths, a, kinds=kinds, aliases=True, expect=2,
             resolve=lambda *args: prompts.append(args) or 4)
        assert prompts and not prompts[0][-1] and source.stat().st_ino == identity
        assert source.read_bytes() == b'new' and a.written == before and not list(left.glob('*.part'))
    call('/aliases', paths, a, aliases=True, resolve=lambda *_: 2)
    assert (left / 'busy (1)').read_bytes() == b'new' and source.stat().st_ino == identity
    print('PASS: two aliases of one root forbid self-replacement but allow a distinct sibling')

    tree = left / 'tree'
    (tree / 'inner').mkdir(parents=True)
    (tree / 'tree').mkdir()
    (tree / 'tree/leaf').write_bytes(b'nested')
    (a.root / 'elsewhere/tree').mkdir(parents=True)
    (a.root / 'elsewhere/tree/foreign').write_bytes(b'other')
    before = a.written
    branch = ['/aliases/tree']
    for folder in ('/aliases/tree/inner', '/aliases/tree', '/aliases'):
        call(folder, branch, a, aliases=True, kinds=[1], expect=2, resolve=lambda *_: 3)
    call('/aliases/tree/inner', branch, a, aliases=True, expect=2)  # legacy remote_run
    call('/aliases', ['/aliases/tree/tree'], a, aliases=True, expect=2, resolve=lambda *_: 3)
    call('/aliases', ['/elsewhere/tree', '/aliases/tree/tree/leaf'], a, aliases=True,
         kinds=[1, 0], expect=2, resolve=lambda *_: 3)
    assert not list((tree / 'inner').iterdir()) and not (tree / 'leaf').exists()
    assert not (tree / 'foreign').exists() and not (left / 'leaf').exists()
    assert a.written == before and not list(left.rglob('*.part'))
    # A descendant on a distinct server may exist on just one side.
    (right / 'tree/other').mkdir(parents=True)
    for sub in ('inner', 'other'):
        (right / 'tree' / sub).mkdir(exist_ok=True)
        call('/aliases/tree/' + sub, branch, b, aliases=True, kinds=[1])
        assert (right / 'tree' / sub / 'tree/tree/leaf').read_bytes() == b'nested'
    assert not list(right.rglob('*.part'))
    print('PASS: alias guard covers subtree, upward merge and other selected branches without crossing roots')

    # The source or destination base itself may have a different canonical
    # spelling even if the destination leaf passes its own REALPATH check.
    (a.root / 'elsewhere/busy').write_bytes(b'different')
    realpath = asyncssh.SFTPServer.realpath
    for alias, actual in ((b'/elsewhere/busy', b'/aliases/busy'), (b'/aliases', b'/elsewhere')):
        def remapped(server, path):
            return actual if path == alias else realpath(server, path)
        with patch.object(asyncssh.SFTPServer, 'realpath', remapped):
            call('/aliases', ['/elsewhere/busy'], a, aliases=True, kinds=[0], expect=2, resolve=lambda *_: 4)
        assert source.stat().st_ino == identity and source.read_bytes() == b'new'
    print('PASS: conflicting canonical source or receiver base refused even for unknown endpoint')

    # The first LSTAT of each random marker is on the receiver. Distinguish
    # sessions by their SFTPServer instances even on the same loopback port.
    lstat = asyncssh.SFTPServer.lstat
    for fault in ('denied', 'substituted', 'hidden-once'):
        owners, probes, prompts = {}, [], []
        def visibility(server, path):
            if path.endswith(b'.part'):
                if owners.setdefault(path, server) is not server:
                    probes.append(path)
                    if fault == 'denied':
                        raise asyncssh.SFTPPermissionDenied('cannot tell if shared')
                    if fault == 'hidden-once' and len(probes) == 1:
                        raise asyncssh.SFTPNoSuchFile('initial probe missed shared storage')
                elif fault == 'substituted' and probes:
                    return asyncssh.SFTPAttrs(permissions=stat.S_IFLNK | 0o777, size=0)
            return lstat(server, path)
        with patch.object(asyncssh.SFTPServer, 'lstat', visibility):
            call('/aliases', paths, a, aliases=True, kinds=[0], expect=2,
                 resolve=lambda *args: prompts.append(args) or 4)
        assert probes and source.stat().st_ino == identity and source.read_bytes() == b'new'
        if fault == 'substituted':
            remaining, = left.glob('*.part')
            assert remaining.stat().st_size == 0
            remaining.unlink()
        if fault == 'hidden-once':
            assert prompts and len(set(probes)) == 2  # the real stage was checked too
        else:
            assert not prompts
        assert not list(left.glob('*.part'))
    print('PASS: ambiguous alias probe fails closed, substituted link retained, real stage rechecked')

    for fault in ('missing-time', 'vanished'):
        observed = []
        def altered_marker(server, path):
            if path.endswith(b'.part'):
                observed.append(path)
                if fault == 'missing-time':
                    return asyncssh.SFTPAttrs(permissions=stat.S_IFREG | 0o600, size=0)
                if len(observed) == 1:
                    marker = left / path.rsplit(b'/', 1)[1].decode()
                    marker.unlink()
                    marker.touch()  # a different file appeared after the negative lookup
                    raise asyncssh.SFTPNoSuchFile('marker disappeared')
            return lstat(server, path)
        with patch.object(asyncssh.SFTPServer, 'lstat', altered_marker):
            call('/aliases', paths, a, aliases=True, kinds=[0], expect=2, resolve=lambda *_: 4)
        assert observed and source.stat().st_ino == identity
        if fault == 'vanished':
            remaining, = left.glob('*.part')
            remaining.unlink()
        assert not list(left.glob('*.part'))
    print('PASS: clean ordinary failed probe but never unlink a name known to have disappeared')

    # Cross the metadata batch boundary. A stale last kind must veto even
    # the temporary probe; a valid selection needs just one for the base.
    many = ['/aliases/item-' + str(i) for i in range(17)]
    for path in many:
        (left / Path(path).name).touch()
    opened = []
    original_open = asyncssh.SFTPServer.open
    def track_open(server, path, flags, attrs):
        opened.append(path)
        return original_open(server, path, flags, attrs)
    kinds = [0] * len(many)
    with patch.object(asyncssh.SFTPServer, 'open', track_open):
        call('/aliases', many, a, aliases=True, kinds=kinds[:-1] + [1], expect=2)
        assert not opened
        call('/aliases', many, a, aliases=True, kinds=kinds, expect=3, resolve=lambda *_: 1)
        assert len(opened) == 1 and opened[0].endswith(b'.part') and not list(left.glob('*.part'))
    print('PASS: one probe per overlapping selection; no probe on stale last kind')


def checked_selection(a, b, call):
    source = a.root / 'selection'
    source.mkdir()
    (source / 'first').write_bytes(b'one')
    (source / 'folder').touch()
    (source / 'file').mkdir()
    snapshot = {name: kind for name, _, kind in call('/selection', kinds=None)[0]}
    (source / 'folder').unlink()
    (source / 'folder').mkdir()
    (source / 'folder/child').write_bytes(b'nested')
    (source / 'file').rmdir()
    (source / 'file').write_bytes(b'changed')
    paths = ['/selection/first', '/selection/folder']
    for dest, peer, root in ((a.tmp / 'checked', None, a.tmp / 'checked'),
                             ('/checked', b, b.root / 'checked')):
        root.mkdir()
        for invalid in (None, [0, -1], [2, 1]):
            call(dest, paths, peer, kinds=invalid, expect=2)
            assert not list(root.iterdir())
        for stale in ('folder', 'file'):
            prompts = []
            call(dest, [paths[0], '/selection/' + stale], peer, kinds=[snapshot['first'], snapshot[stale]],
                 expect=2, resolve=lambda *args: prompts.append(args) or 3)
            assert not list(root.iterdir()) and not prompts
        lstat = asyncssh.SFTPServer.lstat
        def link(server, path):
            if path == b'/selection/folder':
                return asyncssh.SFTPAttrs(permissions=stat.S_IFLNK | 0o777, size=1)
            return lstat(server, path)
        with patch.object(asyncssh.SFTPServer, 'lstat', link):
            call(dest, paths, peer, kinds=[0, 1], expect=2)
        assert not list(root.iterdir())
        call(dest, paths, peer, kinds=[0, 1])
        assert (root / 'first').read_bytes() == b'one' and (root / 'folder/child').read_bytes() == b'nested'
        (root / 'first').write_bytes(b'old')
        call(dest, paths[:1], peer, kinds=[0], resolve=lambda *_: 4)
        assert (root / 'first').read_bytes() == b'one'
    print('PASS: remote_checked ABI listing, required kind vector, download, relay and resolver')
    print('PASS: last selected file became a folder, folder became a file or link; no earlier writes')


def upload_conflicts(upload, pc, peer):
    source = pc / 'upload.bin'
    source.write_bytes(b'new contents')
    target = peer.target / source.name
    target.write_bytes(b'old')

    def send(expect, approve=lambda: 2, proceed=lambda *_: True):
        prompts, ticks = [], []
        error = c.create_unicode_buffer(512)

        @c.CFUNCTYPE(I, P, W)
        def conflict(_, path):
            prompts.append(path)
            return approve()

        @Progress
        def progress(_, *data):
            ticks.append(data)
            return proceed(*data)

        exists = target.exists()
        code = upload(*arr(args(peer)), None, 0, *arr([str(source)]), '/target', None,
                      progress, conflict, error, len(error))
        assert prompts == (['/target/upload.bin'] if exists else [])
        assert code == expect, (code, error.value, ticks[-1:], target.exists() and target.read_bytes())
        assert ticks[-1][2] == (0 if expect else 1)

    def short_write(server, file, offset, data):
        return len(data)  # acknowledge the whole block without storing it

    with patch.object(asyncssh.SFTPServer, 'write', short_write):
        send(2)
        assert target.read_bytes() == b'old' and not list(peer.target.glob('*.part'))
        target.unlink()
        send(2)
        assert not target.exists() and not list(peer.target.glob('*.part'))
    send(0)
    assert target.read_bytes() == source.read_bytes()
    source.write_bytes(b'')
    send(0)
    assert target.read_bytes() == b'' and not list(peer.target.glob('*.part'))
    print('PASS: upload_run rejects acknowledged short WRITE for new and existing names; zero-size replacement')

    source.write_bytes(b'new contents')
    lstat = asyncssh.SFTPServer.lstat
    for edited, delta in ((b'usr', -60), (b'longer', 0)):
        target.write_bytes(b'old')
        stamp = target.stat().st_mtime + delta
        stages = []

        def late_edit(server, path):
            if path.endswith(b'.part') and not stages:
                stages.append(path)
                target.write_bytes(edited)
                os.utime(target, (stamp, stamp))
            return lstat(server, path)

        with patch.object(asyncssh.SFTPServer, 'lstat', late_edit):
            send(2)
        assert stages and target.read_bytes() == edited and not list(peer.target.glob('*.part'))

    def change_during_prompt():
        target.write_bytes(b'intervening edit')
        return 2

    before = peer.written
    send(2, change_during_prompt)
    assert peer.written == before and target.read_bytes() == b'intervening edit'

    def missing_time(server, path):
        if path == b'/target/upload.bin':
            return asyncssh.SFTPAttrs(permissions=stat.S_IFREG | 0o600, size=target.stat().st_size)
        return lstat(server, path)

    with patch.object(asyncssh.SFTPServer, 'lstat', missing_time):
        send(2)
    assert peer.written == before and target.read_bytes() == b'intervening edit'
    assert not list(peer.target.glob('*.part'))
    print('PASS: upload_run rechecks the approved size and mtime after confirmation and after CLOSE')

    def substituted(server, path):
        if path.endswith(b'.part'):
            return asyncssh.SFTPAttrs(permissions=stat.S_IFLNK | 0o777, size=source.stat().st_size)
        return lstat(server, path)

    with patch.object(asyncssh.SFTPServer, 'lstat', substituted):
        send(2)
    remaining, = peer.target.glob('*.part')
    remaining.unlink()
    send(1, proceed=lambda done, *_: not done)
    assert target.read_bytes() == b'intervening edit' and not list(peer.target.glob('*.part'))
    print('PASS: upload_run keeps substituted stage and cancels before replacement')


def conflicts(a, b, call):
    # A late cancellation must precede even a free earlier sibling.
    cases = a.target / 'cases'
    cases.mkdir()
    (cases / 'free').write_bytes(b'free')
    (cases / 'busy').write_bytes(b'new')
    choices = ['/target/cases/free', '/target/cases/busy']
    routes = ((a.tmp / 'local', None, a.tmp / 'local'), ('/cases', b, b.root / 'cases'),
              ('/cases', a, a.root / 'cases'))
    for dest, peer, root in routes:
        root.mkdir()
        (root / 'busy').write_bytes(b'original')
        prompts = []
        call(dest, choices, peer, expect=1, resolve=lambda *args: prompts.append(args) or 0)
        display = str(root / 'busy') if not peer else '/cases/busy'
        assert prompts == [(123, display, 0, 0, 3, 8, True)], prompts
        assert not (root / 'free').exists() and (root / 'busy').read_bytes() == b'original'
        _, ticks = call(dest, choices, peer, expect=3, resolve=lambda *args: prompts.append(args) or 1)
        assert len(prompts) == 2 and prompts[0] == prompts[1]  # fresh job
        assert ticks[-1][:4] == (4, 4, 1, 1) and (root / 'free').read_bytes() == b'free'
        assert (root / 'busy').read_bytes() == b'original'
    print('PASS: resolver ABI, target and sizes; late cancellation before any writes')

    folder = cases / 'досье.v1'
    (folder / 'deep').mkdir(parents=True)
    (folder / 'deep' / 'a.txt').write_bytes(b'new')
    (folder / 'deep' / 'a (1).txt').write_bytes(b'second')
    (folder / 'fresh').touch()
    for dest, peer, root in routes:
        deep = root / folder.name / 'deep'
        deep.mkdir(parents=True)
        (deep / 'sentinel').write_bytes(b'untouched')
        (deep / 'a.txt').write_bytes(b'old')
        (deep / 'a (2).txt').write_bytes(b'separate')
        paths = ['/target/cases/' + folder.name]
        prompts = []
        def merge_or_both(_, target, source_kind, dest_kind, src_size, dst_size, allowed):
            prompts.append((Path(target).name, source_kind, dest_kind, allowed))
            return 3 if source_kind else 2
        call(dest, paths, peer, resolve=merge_or_both)
        assert prompts == [(folder.name, 1, 1, False), ('deep', 1, 1, False), ('a.txt', 0, 0, True)], prompts
        assert (deep / 'a.txt').read_bytes() == b'old'
        assert (deep / 'a (1).txt').read_bytes() == b'second'
        assert (deep / 'a (2).txt').read_bytes() == b'separate'
        assert (deep / 'a (3).txt').read_bytes() == b'new'
        assert (deep / 'sentinel').read_bytes() == b'untouched'
        assert (deep.parent / 'fresh').is_file()
        call(dest, paths, peer, resolve=lambda *_: 2)
        twin = root / (folder.name + ' (1)')
        assert (twin / 'deep/a.txt').read_bytes() == b'new'
        assert not (twin / 'deep/sentinel').exists() and (twin / 'fresh').is_file()
    print('PASS: skip totals, nested merge, reserved siblings and whole-folder keep both on all routes')

    # No merge or replacement may reach this selection through another root,
    # a lexical alias or an upward merge. Keeping a distinct sibling is safe.
    src = '/target/cases'
    self_path = src + '/busy'
    prompts = []
    call(src, [self_path], a, expect=2, resolve=lambda *args: prompts.append(args) or 4)
    assert prompts and not prompts[0][-1] and (cases / 'busy').read_bytes() == b'new'
    call(src, [self_path], a, resolve=lambda *_: 2)
    assert (cases / 'busy (1)').read_bytes() == b'new'
    call(src.upper(), [self_path], a, expect=2, resolve=lambda *_: 4)
    call('/target', [src], a, expect=2, resolve=lambda *_: 3)
    call(src + '/' + folder.name, [src], a, expect=2, resolve=lambda *_: 3)
    call('/cases', [self_path, src], b, expect=2, resolve=lambda *_: 1)
    (cases / 'cases').mkdir()
    (cases / 'cases' / 'early').touch()
    call('/target', [src + '/cases'], a, expect=2, resolve=lambda *_: 3)
    assert not (cases / 'early').exists()
    call('/target', [src + '/cases/early', '/cases', self_path], a, expect=2, resolve=lambda *_: 3)
    assert not (a.target / 'early').exists()
    # "cases-old" is not nested inside "cases".
    (a.target / 'cases-old').mkdir()
    call('/target/cases-old', [self_path], a, resolve=lambda *_: 0)
    assert (a.target / 'cases-old/busy').read_bytes() == b'new'
    print('PASS: self-copy guard, overlapping source and destination roots, keep both beside source')

    # Positive replacement and a concurrent edit after EXCL creation. A
    # same-length edit with a different mtime must not be overwritten either.
    read = asyncssh.SFTPServer.read
    for dest, peer, root in routes:
        target = root / 'busy'
        call(dest, [self_path], peer, resolve=lambda *_: 4)
        assert target.read_bytes() == b'new' and not list(root.glob('*.part'))
        target.write_bytes(b'old')
        stamp = target.stat().st_mtime - 60
        seen = []
        def edit(server, file, offset, size):
            # A cancelled channel can still drain old, outstanding READs.
            if os.path.samefile(file.name, cases / 'busy'):
                seen.extend(root.glob('*.part'))
                target.write_bytes(b'usr')
                os.utime(target, (stamp, stamp))
            return read(server, file, offset, size)
        with patch.object(asyncssh.SFTPServer, 'read', edit):
            call(dest, [self_path], peer, expect=2, resolve=lambda *_: 4)
        assert seen and target.read_bytes() == b'usr' and not list(root.glob('*.part'))
        target.unlink()
        with patch.object(asyncssh.SFTPServer, 'read', edit):
            call(dest, [self_path], peer, expect=2, resolve=lambda *_: 4)
        assert target.read_bytes() == b'usr' and not list(root.glob('*.part'))
    print('PASS: staged file replacement; concurrent same-size edit and late newcomer never overwritten')

    # The file here and its replacement have identical visible
    # size/timestamp. Only handle identity distinguishes the new object.
    pc = routes[0][2]
    local = pc / 'busy'
    other = pc / 'other'
    other.write_bytes(b'zzz')
    ns = local.stat().st_mtime_ns
    os.utime(other, ns=(ns, ns))
    def swap(*_):
        os.replace(other, local)
        return 4
    call(pc, [self_path], expect=2, resolve=swap)
    assert local.read_bytes() == b'zzz' and not list(pc.glob('*.part'))
    os.link(local, other)
    prompts = []
    call(pc, [self_path], expect=2, resolve=lambda *args: prompts.append(args) or 4)
    assert not prompts[-1][-1] and local.samefile(other) and local.read_bytes() == b'zzz'
    other.unlink()
    print('PASS: identical size/time but changed local file ID; local hard link refused')

    # Substitution while the user is deciding must fail before the *first*
    # write, even if a different, non-conflicting file precedes this one.
    (cases / 'first').write_bytes(b'first')
    first_then_busy = [src + '/first', self_path]
    for dest, peer, root in routes:
        target = root / 'busy'
        def change_target(*_):
            target.write_bytes(b'changed after approval')
            return 4
        call(dest, first_then_busy, peer, expect=2, resolve=change_target)
        assert not (root / 'first').exists() and target.read_bytes() == b'changed after approval'
        def change_source(*_):
            path = cases / 'busy'
            stamp = path.stat().st_mtime - 60
            os.utime(path, (stamp, stamp))
            return 4
        call(dest, first_then_busy, peer, expect=2, resolve=change_source)
        assert not (root / 'first').exists() and target.read_bytes() == b'changed after approval'
        assert not list(root.glob('*.part'))
    print('PASS: preflight rechecks source and destination after prompts before any write')

    # The final small block can fit entirely between two watchdog ticks.
    # A progress cancellation at this boundary must still veto publication.
    for dest, peer, root in routes:
        target = root / 'busy'
        prior = target.read_bytes()
        _, ticks = call(dest, [self_path], peer, expect=1, resolve=lambda *_: 4,
                        proceed=lambda transferred, *_: not transferred)
        assert ticks[-1][0] and target.read_bytes() == prior and not list(root.glob('*.part'))
    print('PASS: last block cancellation before local and SFTP replacement')

    relay = b.root / 'cases'
    prior = (relay / 'busy').read_bytes()
    handler = asyncssh.sftp.SFTPServerHandler
    extension = b'posix-rename@openssh.com'
    normal = [pair for pair in handler._extensions if pair[0] != extension]
    for versions in ([], [b'2'], [b'1', b'2']):
        prompts = []
        with patch.object(handler, '_extensions', normal + [(extension, v) for v in versions]):
            call('/cases', [self_path], b, expect=2, resolve=lambda *args: prompts.append(args) or 4)
        assert prompts and not prompts[-1][-1] and (relay / 'busy').read_bytes() == prior
    lstat = asyncssh.SFTPServer.lstat
    for attrs in (asyncssh.SFTPAttrs(permissions=stat.S_IFLNK | 0o777, size=1),
                  asyncssh.SFTPAttrs(permissions=stat.S_IFREG | 0o600, size=len(prior))):
        def unsafe(server, path):
            return attrs if path == b'/cases/busy' else lstat(server, path)
        prompts = []
        with patch.object(asyncssh.SFTPServer, 'lstat', unsafe):
            call('/cases', [self_path], b, expect=2, resolve=lambda *args: prompts.append(args) or 4)
        assert prompts and not prompts[-1][-1] and (relay / 'busy').read_bytes() == prior
    print('PASS: POSIX rename absent/wrong/ambiguous, remote link, missing timestamp')

    # The server may accept a different spelling of the same name. Neither
    # Win32 aliases nor a conflicting REALPATH are authorization to replace.
    prompts = []
    before = local.read_bytes()
    call(pc, [src + '/BUSY'], expect=2, resolve=lambda *args: prompts.append(args) or 4)
    assert prompts and not prompts[-1][-1] and local.read_bytes() == before
    realpath = asyncssh.SFTPServer.realpath
    def alias(server, path):
        return b'/target/cases/busy' if path == b'/cases/busy' else realpath(server, path)
    prompts = []
    with patch.object(asyncssh.SFTPServer, 'realpath', alias):
        call('/cases', [self_path], b, expect=2, resolve=lambda *args: prompts.append(args) or 4)
    assert prompts and not prompts[-1][-1] and (relay / 'busy').read_bytes() == prior
    print('PASS: Win32 name alias and SFTP canonical alias refused')

    def refused(*_):
        raise asyncssh.SFTPFailure('fixture operation refused')
    def short_write(server, file, offset, data):
        return len(data)  # acknowledge without storing it
    for operation, fault in (('write', refused), ('write', short_write), ('posix_rename', refused)):
        with patch.object(asyncssh.SFTPServer, operation, fault):
            call('/cases', [self_path], b, expect=2, resolve=lambda *_: 4)
        assert (relay / 'busy').read_bytes() == prior and not list(relay.glob('*.part'))
    def stage_link(server, path):
        if path.endswith(b'.part'):
            return asyncssh.SFTPAttrs(permissions=stat.S_IFLNK | 0o777, size=3)
        return lstat(server, path)
    with patch.object(asyncssh.SFTPServer, 'lstat', stage_link):
        call('/cases', [self_path], b, expect=2, resolve=lambda *_: 4)
    remaining, = relay.glob('*.part')  # the client must not remove a substituted link
    assert (relay / 'busy').read_bytes() == prior
    remaining.unlink()
    print('PASS: failed/short WRITE, POSIX rename failure, substituted stage retained')

    def edit_after_lookup(server, path):
        if path == b'/cases/busy' and list(relay.glob('*.part')):
            (relay / 'busy').write_bytes(b'changed during REALPATH')
        return realpath(server, path)
    with patch.object(asyncssh.SFTPServer, 'realpath', edit_after_lookup):
        call('/cases', [self_path], b, expect=2, resolve=lambda *_: 4)
    assert (relay / 'busy').read_bytes() == b'changed during REALPATH' and not list(relay.glob('*.part'))
    print('PASS: detect edits during the final canonical-path check')

    # A mixed pair must never cause recursive merge or replacement. The
    # callback is job-owned: even adjacent file conflicts get separate calls.
    (cases / 'mixed').mkdir()
    (cases / 'mixed' / 'nested').write_bytes(b'child')
    (pc / 'mixed').write_bytes(b'original')
    (pc / 'first').mkdir()
    mixed = [src + '/mixed', src + '/first']
    call(pc, mixed, expect=2, resolve=lambda *_: 3)
    call(pc, mixed[::-1], expect=2, resolve=lambda *_: 4)
    prompts = []
    call(pc, mixed, resolve=lambda *args: prompts.append(args) or 2)
    assert [row[2:] for row in prompts] == [(1, 0, 0, 8, False), (0, 1, 5, 0, False)]
    assert (pc / 'mixed').read_bytes() == b'original' and (pc / 'first').is_dir()
    assert (pc / 'mixed (1)/nested').read_bytes() == b'child' and (pc / 'first (1)').read_bytes() == b'first'
    prompts = []
    call(pc, choices, expect=3, resolve=lambda *args: prompts.append(args) or 1)
    assert len(prompts) == 2
    print('PASS: mixed types never merge/replace, independent conflict callbacks')

    # A different ordinary directory can replace a merged folder while the
    # prompt is open; do not copy any children into this unreviewed tree.
    (pc / 'cases').mkdir()
    def move_merged(*_):
        (pc / 'cases').rename(pc / 'displaced')
        (pc / 'cases').mkdir()
        return 3
    call(pc, [src + '/cases'], expect=2, resolve=move_merged)
    assert not list((pc / 'cases').iterdir()) and not list((pc / 'displaced').iterdir())
    print('PASS: changed Win32 folder identity while waiting for merge')


def build(driver=__file__):
    vc = Path(os.environ['ProgramFiles']) / 'Microsoft Visual Studio/2022/Community/VC/Auxiliary/Build/vcvars64.bat'
    src = Path(__file__).resolve().with_name('upload.cpp')
    with tempfile.TemporaryDirectory(dir=SCRATCH, prefix='remote-abi-') as tmp:
        env = dict(os.environ, TEMP=tmp, TMP=tmp, TMPDIR=tmp)
        env['PATH'] = str(Path(os.environ['ProgramFiles(x86)']) / 'Microsoft Visual Studio/Installer') + ';' + env['PATH']
        cmd = (f'call "{vc}" >nul && cl /nologo /std:c++17 /EHsc /utf-8 /O2 /LD "{src}" advapi32.lib '
               '/link /OUT:test.dll /EXPORT:upload_run /EXPORT:remote_run /EXPORT:remote_resolve /EXPORT:remote_checked')
        for command in (cmd, [sys.executable, '-B', '-u', str(Path(driver).resolve()), str(Path(tmp) / 'test.dll')]):
            child = subprocess.run(command, cwd=tmp, env=env, shell=isinstance(command, str), timeout=180,
                                   creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            output = child.stdout.decode('oem' if isinstance(command, str) else 'utf-8', errors='replace')
            print(output.replace('\r\n', '\n'), end='')
            child.check_returncode()


if __name__ == '__main__':
    build() if len(sys.argv) == 1 else run(sys.argv[1])
