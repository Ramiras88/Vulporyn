"""Disposable loopback SSH/SFTP. Run directly for a no-GUI smoke test."""
import asyncio
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
import os
from pathlib import Path
import stat
import tempfile
import threading

import win32api
import win32security as sec
from ssh_fixture import asyncssh  # same local dependency path; no password fixture

SCRATCH = Path('D:/AI/Hermes/cache/scratch')


@dataclass(repr=False)
class Fixture:
    tmp: Path
    key: str
    host_public_key: bytes
    user: str = 'demo'
    port: int = 0
    ready: threading.Event = field(default_factory=threading.Event)
    slow: bool = False
    password: str = field(default_factory=lambda: os.urandom(16).hex(),repr=False)
    typed: threading.Event = field(default_factory=threading.Event)
    written: int = 0
    lookups: Counter = field(default_factory=Counter)

    @property
    def root(self):
        return self.tmp / 'remote'

    @property
    def target(self):
        return self.root / 'target'

    @property
    def app(self):
        return self.tmp / 'app'


def _save_key(path, client):
    path.touch(exist_ok=False)
    token = sec.OpenProcessToken(win32api.GetCurrentProcess(), 8)
    sid = sec.GetTokenInformation(token, sec.TokenUser)[0]
    acl = sec.ACL()
    acl.AddAccessAllowedAce(sec.ACL_REVISION, 0x1F01FF, sid)
    flags = sec.DACL_SECURITY_INFORMATION | sec.PROTECTED_DACL_SECURITY_INFORMATION
    sec.SetNamedSecurityInfo(str(path), sec.SE_FILE_OBJECT, flags, None, None, acl, None)
    sd = sec.GetNamedSecurityInfo(str(path), sec.SE_FILE_OBJECT, sec.DACL_SECURITY_INFORMATION)
    actual = sd.GetSecurityDescriptorDacl()
    if actual.GetAceCount() != 1 or actual.GetAce(0)[2] != sid:
        raise PermissionError('client key ACL not restricted')
    client.write_private_key(path, 'openssh')


async def _serve(f, host, public, started):
    connections = set()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    class Server(asyncssh.SSHServer):
        def connection_made(self, conn):
            self.conn = conn
            connections.add(conn)

        def connection_lost(self, exc):
            connections.discard(self.conn)

        def public_key_auth_supported(self):
            return True

        def password_auth_supported(self):
            return True

        def validate_password(self,username,password):
            return username==f.user and password==f.password

        def validate_public_key(self, username, key):
            return username == f.user and key == public

    async def terminal(process):
        if process.command is not None and hasattr(f, 'mux_request'):
            await f.mux_request(process)
            return
        if process.command is not None or not process.get_terminal_type():
            process.exit(126)
            return
        process.stdout.write('VULPORYN_READY\r\n')
        if hasattr(f,'key_probe'):
            f.key_probe(process)
        f.ready.set()
        recent=''
        try:
            while True:
                try:
                    data=await process.stdin.read(4096)
                    if not data:
                        break  # discard input; never start an OS process
                    recent=(recent+data)[-64:]
                    if hasattr(f,'key_input'):f.key_input(data)
                    if 'test-input' in recent:f.typed.set()
                except asyncssh.TerminalSizeChanged:
                    continue
        finally:
            f.ready.clear()

    class Files(asyncssh.SFTPServer):
        def __init__(self, chan):
            super().__init__(chan, chroot=str(f.root))

        def map_path(self, path):
            # No device names, ADS, Win32 aliases, or alternate separators.
            for name in path.decode('utf8').split('/'):
                if name in ('', '.', '..'):
                    continue
                if (any(c in name for c in ':\\\0') or name.endswith(('.', ' '))
                        or (os.path.isreserved(name) if hasattr(os.path, 'isreserved')
                            else Path(name).is_reserved())):
                    raise asyncssh.SFTPPermissionDenied('invalid name')
            mapped = super().map_path(path)
            f.lookups[self.reverse_map_path(mapped)] += 1
            return mapped

        def symlink(self, *args):
            raise asyncssh.SFTPPermissionDenied('links disabled')

        link = readlink = symlink

        def lstat(self, path):
            # Avoid a trailing separator on the Windows chroot itself.
            if path in (b'', b'.', b'/'):
                return f.root.lstat()
            return super().lstat(path)

        def read(self, file_obj, offset, size):
            if getattr(f, 'interrupt_read', None) and f.interrupt_read(self.channel, offset, size):
                raise asyncssh.SFTPFailure('fixture disconnect')
            return super().read(file_obj, offset, size)

        async def write(self, file_obj, offset, data):
            if f.slow:
                await asyncio.sleep(.035)
            if getattr(f, 'interrupt', None) and f.interrupt(self.channel, offset, data):
                raise asyncssh.SFTPFailure('fixture disconnect')
            count = super().write(file_obj, offset, data)
            f.written += count
            return count

    async with asyncssh.listen('127.0.0.1', 0, server_factory=Server, config=None,
                               server_host_keys=[host], process_factory=terminal,
                               sftp_factory=Files, line_editor=False, allow_scp=False,
                               password_auth=True, kbdint_auth=False) as listener:
        f.port = listener.get_port()
        started.set_result(lambda: loop.call_soon_threadsafe(stop.set))
        await stop.wait()
    active = tuple(connections)
    for conn in active:
        conn.abort()
    await asyncio.gather(*(conn.wait_closed() for conn in active))


@contextmanager
def fixture():
    with tempfile.TemporaryDirectory(dir=SCRATCH, prefix='vulp-upload-') as tmp:
        host = asyncssh.generate_private_key('ssh-ed25519')
        client = asyncssh.generate_private_key('ssh-ed25519')
        key = Path(tmp) / 'id_ed25519'
        _save_key(key, client)
        f = Fixture(Path(tmp), str(key), host.export_public_key())
        f.target.mkdir(parents=True)
        f.app.mkdir()
        started = Future()

        def run():
            try:
                asyncio.run(_serve(f, host, client.convert_to_public(), started))
            except BaseException as exc:
                if not started.done():
                    started.set_exception(exc)
                raise

        with ThreadPoolExecutor(max_workers=1) as pool:
            worker = pool.submit(run)
            shutdown = started.result()
            try:
                (f.app / 'known_hosts').write_bytes(f'[127.0.0.1]:{f.port} '.encode() + f.host_public_key)
                yield f
            finally:
                shutdown()
                worker.result()


async def smoke(f):
    async with asyncssh.connect('127.0.0.1', f.port, username=f.user, config=None,
                                client_keys=[f.key], agent_path=None,
                                known_hosts=str(f.app / 'known_hosts')) as conn:
        assert (await conn.run('not-a-shell')).exit_status == 126
        async with conn.create_process(term_type='xterm') as p:
            assert (await p.stdout.readline()).strip() == 'VULPORYN_READY' and f.ready.is_set()
            async with conn.start_sftp_client() as s:
                assert await s.realpath('.') == '/'
                for name in ('/', '/target'):
                    assert stat.S_ISDIR((await s.lstat(name)).permissions)
                assert set(await s.listdir('/../../')) == {'.', '..', 'target'}
                try:
                    await s.symlink('/target', '/alias')
                except asyncssh.SFTPPermissionDenied:
                    pass
                else:
                    raise AssertionError('symlink accepted')
                await s.mkdir('/target/sub')
                name = '/target/sub/тест 漢.bin'
                payload = bytes(range(256)) * 4096
                async with s.open(name + '.part', 'wb') as out:
                    await out.write(payload)
                (f.target / 'sub' / Path(name).name).write_bytes(b'old')
                await s.posix_rename(name + '.part', name)
                assert (f.target / 'sub' / Path(name).name).read_bytes() == payload
                assert not await s.exists(name + '.part') and f.written == len(payload)
                await s.remove(name)
                await s.rmdir('/target/sub')
            p.close()


if __name__ == '__main__':
    with fixture() as server:
        asyncio.run(asyncio.wait_for(smoke(server), 20))
    assert not server.tmp.exists()
    print('PASS: key ACL, pinned SSH, PTY, exec refusal, chroot, lstat, link refusal, Unicode bytes, POSIX replacement, cleanup')
