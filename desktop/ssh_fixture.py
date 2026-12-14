"""Локальный SSH-стенд для server.py: from ssh_fixture import fixture.
Внутри with fixture() as f подключайтесь к 127.0.0.1:f.port как f.user
по f.password или по файлу f.key. Запросите PTY и shell. Не логируйте секреты.
"""
import asyncio
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
import secrets
import sys
import tempfile

sys.path.insert(0, 'D:/AI/Vulporyn-tools/ssh-fixture-deps')
try:
    import asyncssh
finally:
    sys.path.pop(0)


@dataclass(repr=False)
class _Fixture:
    key: str
    password: str
    host_public_key: bytes
    user: str = 'demo'
    port: int = 0
    events: list[str] = field(default_factory=list)


async def _serve(f, host_key, public_key, started):
    connections = set()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    class Echo(asyncssh.SSHServerSession):
        pty = False
        after_cr = False
        line = ''

        def connection_made(self, channel):
            self.channel = channel

        def pty_requested(self, term_type, term_size, term_modes):
            self.pty = True
            return True

        def shell_requested(self):
            return self.pty

        def exec_requested(self, command):
            return False

        def session_started(self):
            f.events.append('ready')
            self.channel.write('VULPORYN_READY\r\n')

        def data_received(self, data, datatype):
            for char in data:
                skip = self.after_cr and char == '\n'
                self.after_cr = char == '\r'
                if skip:
                    continue
                if char in '\r\n':
                    reply = 'received:' + self.line.replace(f.password, '[redacted]')
                    self.line = ''
                    f.events.append(reply)
                    self.channel.write(reply + '\r\n')
                elif len(self.line) < 8192:
                    self.line += char
                else:
                    self.channel.close()
                    return

    class Server(asyncssh.SSHServer):
        def connection_made(self, conn):
            self.conn = conn
            connections.add(conn)

        def connection_lost(self, exc):
            connections.discard(self.conn)

        def password_auth_supported(self):
            return True

        def validate_password(self, username, password):
            return username == f.user and secrets.compare_digest(password.encode(), f.password.encode())

        def public_key_auth_supported(self):
            return True

        def validate_public_key(self, username, key):
            return username == f.user and key == public_key

        def session_requested(self):
            return Echo()

    async with asyncssh.listen('127.0.0.1', 0, server_factory=Server, config=None,
                               server_host_keys=[host_key], line_editor=False,
                               kbdint_auth=False, allow_scp=False) as listener:
        f.port = listener.get_port()
        started.set_result(lambda: loop.call_soon_threadsafe(stop.set))
        await stop.wait()
    active = tuple(connections)
    for conn in active:
        conn.abort()
    await asyncio.gather(*(conn.wait_closed() for conn in active))


@contextmanager
def fixture():
    """Запускает временный SSH-сервер без доступа к командной оболочке ОС."""
    with tempfile.TemporaryDirectory(dir='D:/AI/Hermes/cache/scratch', prefix='vulporyn-') as tmp:
        host = asyncssh.generate_private_key('ssh-ed25519')
        client = asyncssh.generate_private_key('ssh-ed25519')
        path = Path(tmp) / 'id_ed25519'
        # Restrict only this new empty, disposable key file before writing it.
        import win32security as sec, win32api
        path.touch(exist_ok=False)
        sid=sec.GetTokenInformation(sec.OpenProcessToken(win32api.GetCurrentProcess(),8),sec.TokenUser)[0]
        acl=sec.ACL();acl.AddAccessAllowedAce(sec.ACL_REVISION,0x1F01FF,sid)
        sec.SetNamedSecurityInfo(str(path),sec.SE_FILE_OBJECT,sec.DACL_SECURITY_INFORMATION|sec.PROTECTED_DACL_SECURITY_INFORMATION,None,None,acl,None)
        client.write_private_key(path, 'openssh')
        f = _Fixture(str(path), secrets.token_hex(16), host.export_public_key())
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
                yield f
            finally:
                shutdown()
                worker.result()
