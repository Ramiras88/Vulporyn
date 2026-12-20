"""Private Win32 desktop only. After vp_private probe, run one selector per job:
    vp_private retry_test Retry.test_once
    vp_private retry_test Retry.test_cancel
    vp_private retry_test Retry.test_refused
    vp_private retry_test Retry.test_initial_failure
    vp_private retry_test Retry.test_exit
    vp_private retry_test Retry.test_default_off
    vp_private retry_test Retry.test_lock
    vp_private retry_test Retry.test_key_replaced
    vp_private retry_test Retry.test_split_escape
The combined real-time waits exceed private_win32.py's single-job deadline.
"""
import asyncio
import ctypes as c
from ctypes import wintypes as wt
import os
from pathlib import Path
import sys
import tempfile
from time import monotonic
import unittest

import psutil
import win32api
import win32process as wp

from upload_fixture import SCRATCH, _save_key, asyncssh
from upload_test import UploadApp, children, g, wc, windows
from workspaces_test import require_private


CHECK, CANCEL, MANUAL = 211, 4356, 4357
DELAY, QUIET = 10.0, 11.5
USER = 'demo'
get_item = c.windll.user32.GetDlgItem
get_item.restype = wt.HWND


class Shell(asyncssh.SSHServerSession):
    """No OS shell, exec, echo or input transcript. Match a single synthetic probe."""
    def __init__(self, peer):
        self.peer = peer
        self.pty = False
        self.expected = b''
        self.received = self.unexpected = self.escape = 0

    def connection_made(self, channel):
        self.channel = channel

    def pty_requested(self, term_type, term_size, term_modes):
        self.pty = bool(term_type)
        return self.pty

    def shell_requested(self):
        return self.pty and self.peer.authenticated

    def exec_requested(self, command):
        return False

    def session_started(self):
        self.started = monotonic()
        self.peer.shells.append(self)
        self.channel.write(b'VP_READY\r\n')

    def data_received(self, data, datatype):
        for byte in data:
            # Discard ConPTY CSI replies, including those split across callbacks.
            # Never clear the counters at startup: early replay must also fail.
            if self.escape == 1:
                self.escape = 2 if byte == ord('[') else 0
                if not self.escape:
                    self.unexpected += 1
            elif self.escape == 2:
                if 0x40 <= byte <= 0x7e:
                    self.escape = 0
            elif byte == 27:
                self.escape = 1
            elif self.received < len(self.expected) and byte == self.expected[self.received]:
                self.received += 1
            else:
                self.unexpected += 1


class Peer(asyncssh.SSHServer):
    """One entry per transport, even if authentication never reaches a shell."""
    def __init__(self, case):
        self.case = case
        self.shells = []
        self.authenticated = self.rejected = self.closed = False
        self.observed = asyncio.Event()

    def connection_made(self, conn):
        self.conn = conn
        self.arrived = monotonic()
        self.case.peers.append(self)
        self.number = len(self.case.peers)

    def connection_lost(self, exc):
        self.closed = True

    async def begin_auth(self, username):
        # Pin the actual ssh.exe handle even for a very fast key refusal.
        await asyncio.wait_for(self.observed.wait(), 5)
        return True

    def public_key_auth_supported(self):
        return True

    def validate_public_key(self, username, key):
        if username != USER or key != self.case.public:
            return False
        self.rejected = self.number == self.case.deny
        return not self.rejected

    def auth_completed(self):
        self.authenticated = True

    def session_requested(self):
        return Shell(self)


class Retry(unittest.IsolatedAsyncioTestCase):
    deny = None

    async def asyncSetUp(self):
        require_private()
        scratch = Path(os.environ['ST']).resolve(strict=True)
        assert scratch == Path.cwd() and scratch.drive.upper() == 'D:' and scratch.is_relative_to(SCRATCH.resolve())
        exe = EXE
        assert exe.name.lower() == 'vulporyn.exe' and exe.drive.upper() in ('D:', 'F:')
        tmp = tempfile.TemporaryDirectory(prefix='retry-', dir=scratch)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.app = root / 'state'  # UploadApp's disposable profile and known_hosts directory
        self.app.mkdir()
        host = asyncssh.generate_private_key('ssh-ed25519')
        key = asyncssh.generate_private_key('ssh-ed25519')
        self.key = str(root / 'id_ed25519')
        _save_key(Path(self.key), key)
        self.public = key.convert_to_public()
        self.peers = []
        self.listener = await asyncssh.listen(
            '127.0.0.1', 0, server_factory=lambda: Peer(self), config=None,
            server_host_keys=[host], encoding=None, line_editor=False,
            password_auth=False, kbdint_auth=False, allow_scp=False)
        self.addAsyncCleanup(self.stop_server)
        port = self.listener.get_port()
        self.address = f'{USER}@127.0.0.1:{port}'
        (self.app / 'known_hosts').write_bytes(f'[127.0.0.1]:{port} '.encode() + host.export_public_key())
        self.ui = UploadApp(exe, self)
        self.addAsyncCleanup(self.close_app)
        self.main = self.owned(self.ui.h)
        self.assertEqual(g.GetClassName(self.main), 'VulporynWindow')

    async def stop_server(self):
        self.listener.close()
        await self.listener.wait_closed()
        for p in self.peers:
            if not p.closed:
                p.conn.abort()
        await asyncio.wait_for(asyncio.gather(*(p.conn.wait_closed() for p in self.peers)), 5)

    async def close_app(self):
        proc = self.ui.p
        if proc.poll() is not None:
            self.fail(f'premature Vulporyn exit: {proc.returncode}')
        clients = psutil.Process(proc.pid).children(recursive=True)
        try:
            g.PostMessage(self.owned(self.ui.h), wc.WM_CLOSE, 0, 0)
            end = monotonic() + 6
            while proc.poll() is None and monotonic() < end:
                for box in windows(proc.pid, '#32770'):
                    if (g.GetWindow(box, wc.GW_OWNER) == self.ui.h and
                            any(g.GetClassName(h) == 'Static' and
                                ('Закрыть все вкладки' in self.text(h) or self.text(h) == 'Закрыть обе области вкладки?')
                                for h in children(box))):
                        g.PostMessage(self.owned(box), wc.WM_COMMAND, wc.IDYES, 0)
                await asyncio.sleep(.05)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(5)
            _, alive = psutil.wait_procs(clients, timeout=5)
            self.assertFalse(alive, 'fixture descendants still running')
        await self.until(lambda: all(p.closed for p in self.peers), 'SSH teardown', check_app=False)

    def owned(self, h):
        assert self.ui.p.poll() is None and h and wp.GetWindowThreadProcessId(h)[1] == self.ui.p.pid, 'foreign/stale HWND'
        return h

    def send(self, h, msg, w=0, l=0):
        result = c.c_ssize_t()
        # BM_CLICK may destroy its own control as the catalog rebuilds.
        assert c.windll.user32.SendMessageTimeoutW(wt.HWND(self.owned(h)), msg, wt.WPARAM(w), wt.LPARAM(l),
                                                  0x02, 3000, c.byref(result)), ('message timeout', msg)
        return result.value

    def text(self, h):
        buf = c.create_unicode_buffer(2048)
        self.send(h, wc.WM_GETTEXT, len(buf), c.addressof(buf))
        return buf.value

    def visible(self, parent, number):
        h = get_item(wt.HWND(self.owned(parent)), number)
        if h and g.IsWindowVisible(h):
            self.assertEqual(g.GetParent(self.owned(h)), parent)
            return h

    def control(self, parent, number):
        h = self.visible(parent, number)
        self.assertTrue(h and g.IsWindowEnabled(h), f'control {number} missing/disabled')
        return h

    def click(self, parent, number):
        h = self.control(parent, number)
        self.assertEqual(g.GetClassName(h).lower(), 'button')
        self.send(h, wc.BM_CLICK)

    async def until(self, condition, why, timeout=6, *, check_app=True):
        end = monotonic() + timeout
        while monotonic() < end:
            if check_app:
                self.owned(self.main)
            value = condition()
            if value:
                return value
            await asyncio.sleep(.04)
        self.fail(f'{why}; transports/auth/shells={self.counts()}')

    def counts(self):
        return (len(self.peers), sum(p.authenticated for p in self.peers), sum(len(p.shells) for p in self.peers))

    def verify(self, attempts, shells):
        self.assertEqual(self.counts(), (attempts, shells, shells))
        for peer in self.peers:
            self.assertEqual(len(peer.shells), int(peer.authenticated))
            for shell in peer.shells:
                self.assertEqual((shell.received, shell.unexpected), (len(shell.expected), 0),
                                 f'probe mismatch or replay on transport {peer.number}')

    async def connect(self, enabled=True, *, beside=False, guarded=False):
        m = self.ui.manager(2)  # catalog, WM_COMMAND 303
        self.assertEqual(g.GetWindow(self.owned(m), wc.GW_OWNER), self.main)
        self.click(m, 102)
        auth = self.control(m, 204)
        self.assertEqual(self.send(auth, wc.CB_SETCURSEL, 2), 2)
        self.send(m, wc.WM_COMMAND, (wc.CBN_SELCHANGE << 16) | 204, auth)
        fields = {201: 'Retry fixture', 202: self.address, 203: 'Local', 205: self.key}
        for number, value in fields.items():
            buf = c.create_unicode_buffer(value)
            self.assertTrue(self.send(self.control(m, number), wc.WM_SETTEXT, 0, c.addressof(buf)))
        self.assertEqual(self.send(self.control(m, CHECK), wc.BM_GETCHECK), 0, 'not opt-in')
        if guarded:
            environment = self.control(m, 213)
            self.assertEqual(self.send(environment, wc.CB_SETCURSEL, 1), 1)
            self.send(m, wc.WM_COMMAND, (wc.CBN_SELCHANGE << 16) | 213, environment)
            self.click(m, 215)
            self.assertEqual(self.send(self.control(m, 215), wc.BM_GETCHECK), 1)
        if enabled:
            self.click(m, CHECK)
        self.assertEqual(self.send(self.control(m, CHECK), wc.BM_GETCHECK), int(enabled))
        self.click(m, 208)
        await self.until(lambda: self.visible(m, 106), 'profile not saved')
        self.assertTrue((self.app / 'ssh-profiles.v1').is_file())
        self.click(m, 103)
        await self.until(lambda: not g.IsWindow(m), 'close catalog')
        # Reload from disk, not just another layout of the same editor.
        if beside:
            self.send(self.main, wc.WM_COMMAND, 209)  # Beside: keep CMD on the left
            m = (await self.until(lambda: windows(self.ui.p.pid, 'VulporynSSH'), 'split manager'))[0]
            self.click(m, 112)  # catalog
        else:
            m = self.ui.manager(2)
        self.assertEqual(g.GetWindow(self.owned(m), wc.GW_OWNER), self.main)
        self.assertEqual(self.send(self.control(m, 104), wc.LB_GETCOUNT), 1)
        self.click(m, 106)
        self.assertEqual(self.send(self.control(m, CHECK), wc.BM_GETCHECK), int(enabled), 'saved retry flag')
        self.assertEqual(self.send(self.control(m, 204), wc.CB_GETCURSEL), 2)
        for number, value in fields.items():
            self.assertTrue(self.text(self.control(m, number)) == value, f'profile field {number}')
        self.click(m, 209)
        self.verify(0, 0)
        self.launched = monotonic()
        g.PostMessage(self.control(m, 105), wc.BM_CLICK, 0, 0)
        await self.until(lambda: not g.IsWindow(m), 'manager did not connect')
        return await self.transport(1)

    async def transport(self, number, dropped=None):
        await self.until(lambda: len(self.peers) >= number, f'missing transport {number}', 16 if dropped else 8)
        self.assertEqual(len(self.peers), number)
        peer = self.peers[-1]
        if dropped is not None:
            elapsed = peer.arrived - dropped
            print(f'auto transport {number} after {elapsed:.3f}s')
            self.assertGreaterEqual(elapsed, DELAY, 'retry started early')
            self.assertLess(elapsed, DELAY + 5, 'retry started late')
        clients = [p for p in psutil.Process(self.ui.p.pid).children(recursive=True) if p.name().lower() == 'ssh.exe']
        self.assertEqual(len(clients), 1, 'expected one fixture ssh.exe')
        if dropped is not None:
            # Inspect only the fixture child, never include its command line in a failure.
            args = clients[0].cmdline()
            self.assertTrue(args and args[-1] == '127.0.0.1', 'unexpected retry destination or command')
            for rule in ('BatchMode=yes', 'StrictHostKeyChecking=yes', 'ConnectionAttempts=1',
                         'PreferredAuthentications=publickey', 'IdentitiesOnly=yes', 'IdentityAgent=none',
                         'PasswordAuthentication=no', 'KbdInteractiveAuthentication=no', 'PermitLocalCommand=no'):
                self.assertTrue(rule in args, f'missing retry restriction: {rule}')
            self.assertFalse('StrictHostKeyChecking=ask' in args, 'interactive retry')
        peer.handle = win32api.OpenProcess(0x1000, False, clients[0].pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        self.addCleanup(peer.handle.Close)
        peer.observed.set()
        if self.deny == number:
            await self.exited(peer, 255)
            self.assertTrue(peer.rejected and not peer.authenticated and not peer.shells, 'expected key refusal')
        else:
            await self.until(lambda: peer.shells, 'no authenticated PTY shell')
            await self.until(lambda: not self.visible(self.main, CANCEL) and not self.visible(self.main, MANUAL),
                             'stale retry controls')
            self.assertTrue(peer.authenticated and not peer.closed)
        return peer

    async def exited(self, peer, status):
        await self.until(lambda: peer.closed and wp.GetExitCodeProcess(peer.handle) != 259, 'ssh.exe did not exit')
        actual = wp.GetExitCodeProcess(peer.handle)
        print(f'transport {peer.number}: ssh.exe exit={actual}; transports/auth/shells={self.counts()}')
        self.assertEqual(actual, status, 'unexpected Windows OpenSSH termination signal')

    def type_probe(self, marker):
        for byte in marker:  # targeted WM_CHAR only; no Enter, command or clipboard
            self.send(self.main, wc.WM_CHAR, byte, 1)

    async def probe(self, peer, marker):
        shell = peer.shells[0]
        await asyncio.sleep(.4)
        self.assertFalse(peer.closed)
        self.assertEqual((shell.received, shell.unexpected), (0, 0), 'input before fresh probe')
        shell.expected = marker
        self.type_probe(marker)
        await self.until(lambda: shell.received == len(marker) or shell.unexpected, 'probe not delivered')
        await asyncio.sleep(.25)
        self.verify(peer.number, peer.number - int(self.deny is not None and self.deny <= peer.number))
        print(f'transport {peer.number}: probe bytes={shell.received}, unexpected={shell.unexpected}')

    async def finish(self, peer, *, normal=False):
        await self.probe(peer, b'vpOriginal' if peer.number == 1 else b'vpFresh')
        shell = peer.shells[0]
        self.assertFalse(peer.closed)
        self.verify(peer.number, peer.number)
        self.assertFalse(self.visible(self.main, CANCEL))
        now = monotonic()

        print(f'transport {peer.number}: authenticated shell age={now - shell.started:.3f}s')
        if normal:
            shell.channel.exit(0)
        else:
            peer.conn.abort()  # lose the transport, never fake a remote exit-status of 255
        await self.exited(peer, 0 if normal else -1)
        return now

    async def countdown(self):
        dropped = await self.finish(await self.connect())
        await self.until(lambda: self.visible(self.main, CANCEL), 'no retry countdown', 4)
        self.assertEqual(self.text(self.control(self.main, CANCEL)), 'Отменить')
        self.verify(1, 1)
        self.assertLess(monotonic() - dropped, DELAY)
        return dropped

    async def quiet(self, attempts, shells):
        start = monotonic()
        while True:
            self.verify(attempts, shells)
            self.assertFalse(self.visible(self.main, CANCEL), 'unexpected countdown')
            if monotonic() - start >= QUIET:
                break
            await asyncio.sleep(.08)
        self.send(self.main, wc.WM_NULL)  # a hung window is not a successful negative case
        self.assertTrue(all(p.closed for p in self.peers))
        print(f'no retry for {monotonic() - start:.2f}s; transports/auth/shells={self.counts()}')

    async def test_catalog_open(self):
        peer = await self.connect(enabled=True)
        m = self.ui.manager(2)
        self.click(m, 106)
        tags = c.create_unicode_buffer('nginx, фронт')
        self.send(self.control(m, 212), wc.WM_SETTEXT, 0, c.addressof(tags))
        self.click(m, 208)
        self.click(m, 106)
        self.assertEqual(self.send(self.control(m, CHECK), wc.BM_GETCHECK), 1)
        self.click(m, 209)
        # Same destination, different saved profile: it must not appear open.
        self.click(m, 102)
        for number, value in ((201, 'Different'), (202, self.address)):
            buf = c.create_unicode_buffer(value)
            self.send(self.control(m, number), wc.WM_SETTEXT, 0, c.addressof(buf))
        self.click(m, 208)
        rows = self.control(m, 104)
        self.assertEqual(self.send(rows, wc.LB_GETCOUNT), 2)
        self.click(m, 118)
        self.assertEqual(self.send(rows, wc.LB_GETCOUNT), 1)
        query = c.create_unicode_buffer('#фронт')
        self.send(self.control(m, 101), wc.WM_SETTEXT, 0, c.addressof(query))
        self.assertEqual(self.send(rows, wc.LB_GETCOUNT), 1)
        peer.shells[0].channel.exit(0)
        await self.exited(peer, 0)
        await self.until(lambda: self.send(rows, wc.LB_GETCOUNT) == 0, 'stale open profile')
        self.click(m, 118)
        self.assertEqual(self.send(rows, wc.LB_GETCOUNT), 1)
        self.click(m, 103)
        self.verify(1, 1)
        print('PASS catalog: exact live profile, retry preserved, removed on exit, no extra SSH or input')

    async def test_prod_unfiltered_address(self):
        # The named examples only exercise selection. Enter is sent solely to
        # the disposable loopback endpoint, using a fresh key and host pin.
        def field(value):
            return chr(len(value.encode('utf-16le')) // 2) + value

        def row(name, address, guard):
            fields = ''.join(map(field, (name, address, 'Lab', self.key, '')))
            return ('\2\0' + chr(not guard) + fields + '\1' + field('')
                    + field(name) + chr(guard) + field('0'))

        padded = self.address.replace(':', ':0')
        book = ('VSH4\2' + row('Protected', 'ops@node.example', True)
                + row('Other port', 'ops@node.example:2222', False)
                + row('Explicit', 'ops@other.example:022', True)
                + row('IPv6', 'ops@[2001:db8::1]', True)
                + row('Writable favorite', padded, False)
                + row('Protected loopback', self.address, True))
        (self.app / 'ssh-profiles.v1').write_bytes(book.encode('utf-16le'))
        m = self.ui.manager(2)
        search = self.control(m, 101)
        rows = self.control(m, 104)

        def query(value, note):
            buf = c.create_unicode_buffer(value)
            self.assertTrue(self.send(search, wc.WM_SETTEXT, 0, c.addressof(buf)))
            self.assertEqual(self.send(rows, wc.LB_GETCURSEL), 0)
            self.assertEqual(bool(self.visible(m, 106)), bool(note), 'quick vs saved profile')
            if note:
                self.assertEqual(self.text(self.control(m, 133)), note)

        try:
            query('ops@NODE.example:22', 'Protected')
            query('ops@node.example:0022', 'Protected')
            query('ops@OTHER.example', 'Explicit')
            query('ops@node.example:02222', 'Other port')
            query('ops@[2001:DB8::1]:022', 'IPv6')
            query('ops@[2001:db8:0:0:0:0:0:1]', 'IPv6')
            query('OPS@node.example', None)
            query('ops@node.example:222', None)
            query(padded, 'Protected loopback')
            self.assertEqual(self.send(rows, wc.LB_GETCOUNT), 2)
            self.verify(0, 0)
            print('PASS unfiltered saved route, case-sensitive user, host, IPv6, numeric port and guarded duplicate')
            g.PostMessage(search, wc.WM_KEYDOWN, wc.VK_RETURN, 1)
            await self.until(lambda: not g.IsWindow(m), 'Enter did not open the saved profile')
        finally:
            if g.IsWindow(m):
                self.click(m, 103)
        peer = await self.transport(1)
        self.type_probe(b'blocked')
        await asyncio.sleep(.5)
        self.verify(1, 1)
        self.send(self.main, wc.WM_COMMAND, 50024)
        await self.finish(peer, normal=True)
        print('PASS equivalent address Enter: no input before unlock, fresh input only after unlock')

    async def test_prod_guard(self):
        peer = await self.connect(enabled=False, guarded=True)
        self.type_probe(b'blocked')
        await asyncio.sleep(.5)
        self.assertEqual((peer.shells[0].received, peer.shells[0].unexpected), (0, 0))
        self.send(self.main, wc.WM_COMMAND, 50024)
        await self.finish(peer, normal=True)
        await self.until(lambda: self.visible(self.main, MANUAL), 'session exit not seen')
        self.recent_count(1)
        print('PASS PROD: blocked until unlock; clean exit in recent profiles')

    async def test_prod_guard_split(self):
        peer = await self.connect(enabled=False, beside=True, guarded=True)
        self.type_probe(b'blocked')
        self.send(self.main, wc.WM_COMMAND, 204)
        self.type_probe(b'echo locked>split-guard.txt')
        self.send(self.main, wc.WM_CHAR, wc.VK_RETURN, 1)
        await asyncio.sleep(.45)
        marker = self.app / 'split-guard.txt'
        self.assertFalse(marker.exists())
        self.assertEqual((peer.shells[0].received, peer.shells[0].unexpected), (0, 0))
        self.send(self.main, wc.WM_COMMAND, 50024)
        self.type_probe(b'echo unlocked>split-guard.txt')
        self.send(self.main, wc.WM_CHAR, wc.VK_RETURN, 1)
        await self.until(lambda: marker.exists() and marker.stat().st_size, 'left CMD did not unlock')
        self.assertEqual(marker.read_bytes().strip(), b'unlocked')
        self.send(self.main, wc.WM_COMMAND, 204)
        await self.finish(peer, normal=True)
        print('PASS PROD: both CMD and SSH locked, fresh input after unlock')

    def recent_count(self, wanted):
        m = self.ui.manager(2)
        rows = self.control(m, 104)
        self.assertEqual(self.send(rows, wc.LB_GETCOUNT), 1)
        self.click(m, 130)
        # Empty results hide the list behind the empty-state label.
        self.assertEqual(get_item(wt.HWND(self.owned(m)), 104), rows)
        self.assertEqual(self.send(rows, wc.LB_GETCOUNT), wanted)
        self.assertEqual(bool(g.IsWindowVisible(rows)), bool(wanted))
        self.click(m, 130)
        self.assertEqual(self.send(self.control(m, 104), wc.LB_GETCOUNT), 1)
        self.click(m, 103)

    async def test_refused_not_recent(self):
        self.deny = 1
        await self.connect(enabled=False)
        await self.until(lambda: self.visible(self.main, MANUAL), 'missing manual fallback')
        self.recent_count(0)
        self.verify(1, 0)
        print('PASS failed login not recorded')

    async def test_once(self):
        dropped = await self.countdown()
        self.type_probe(b'vpWhileDisconnected')
        second = await self.transport(2, dropped)
        await self.finish(second)
        await self.quiet(2, 2)

    async def test_cancel(self):
        dropped = await self.countdown()
        self.click(self.main, CANCEL)
        self.assertLess(monotonic() - dropped, DELAY)
        await self.until(lambda: not self.visible(self.main, CANCEL), 'cancel did not dismiss countdown', 2)
        self.click(self.main, MANUAL)
        self.click(self.main, 4358)  # Нет
        self.assertTrue(self.visible(self.main, MANUAL))
        await self.quiet(1, 1)

    async def test_resume_live(self):
        peer = await self.connect()
        self.send(self.main, 0x0218, 4)   # WM_POWERBROADCAST, PBT_APMSUSPEND
        self.send(self.main, 0x0218, 18)  # PBT_APMRESUMEAUTOMATIC
        await asyncio.sleep(QUIET)
        self.assertFalse(self.visible(self.main, CANCEL))
        await self.probe(peer, b'vpSameSession')
        self.verify(1, 1)

    async def test_refused(self):
        self.deny = 2
        dropped = await self.countdown()
        await self.transport(2, dropped)
        await self.until(lambda: self.visible(self.main, MANUAL), 'missing manual fallback', 4)
        await self.quiet(2, 1)
        self.click(self.main, MANUAL)
        await self.until(lambda: self.visible(self.main, 4359), 'manual confirmation missing')
        self.verify(2, 1)
        self.click(self.main, 4359)
        third = await self.transport(3)
        await self.probe(third, b'vpManual')
        self.verify(3, 2)

    async def test_key_replaced(self):
        await self.countdown()
        # Same path and valid bytes, new file identity. Consent must go stale.
        original = Path(self.key)
        other = original.with_suffix('.new')
        other.write_bytes(original.read_bytes())
        os.replace(other, original)
        await self.until(lambda: self.visible(self.main, MANUAL), 'key change not caught', 14)
        await self.quiet(1, 1)

    async def test_lock(self):
        await self.countdown()
        for _ in range(2):
            self.send(self.main, wc.WM_COMMAND, 50024)
        await self.until(lambda: self.visible(self.main, MANUAL), 'manual fallback after lock')
        await self.quiet(1, 1)

    async def test_initial_failure(self):
        self.deny = 1
        await self.connect()
        self.assertLess(monotonic() - self.launched, 15, 'initial refusal was not quick')
        await self.quiet(1, 0)

    async def test_split_escape(self):
        self.deny = 1
        await self.connect(enabled=False, beside=True)
        await self.until(lambda: self.visible(self.main, MANUAL), 'missing SSH card')
        self.send(self.main, wc.WM_COMMAND, 204)  # CMD
        self.type_probe(b'echo stale')  # pending line; Esc should erase it
        await asyncio.sleep(.4)  # drain the CMD echo: a later PTY wake can also refresh the card
        self.send(self.main, wc.WM_COMMAND, 204)  # stopped SSH
        self.click(self.main, MANUAL)
        self.control(self.main, 4359)  # confirmation belongs to the right pane only

        async def right_click(quarter):
            _, _, width, height = g.GetClientRect(self.owned(self.main))
            pos = ((height // 2) << 16) | (width * quarter // 4)
            g.PostMessage(self.main, wc.WM_RBUTTONUP, 0, pos)  # no selection
            await self.until(lambda: windows(self.ui.p.pid, '#32768'), 'pane menu')
            g.PostMessage(self.owned(self.main), wc.WM_CANCELMODE, 0, 0)
            await self.until(lambda: not windows(self.ui.p.pid, '#32768'), 'close pane menu')

        await right_click(1)
        stale = self.visible(self.main, 4359)
        g.PostMessage(self.owned(self.main), wc.WM_KEYDOWN, wc.VK_ESCAPE, 1)
        await asyncio.sleep(.2)  # allow TranslateMessage to deliver WM_CHAR before typing
        self.type_probe(b'echo clean>pane.txt')
        self.send(self.main, wc.WM_CHAR, wc.VK_RETURN, 1)
        result = self.app / 'pane.txt'
        await self.until(lambda: result.exists() and result.stat().st_size, 'CMD output')
        self.assertEqual(result.read_bytes().strip(), b'clean', 'SSH card swallowed CMD Escape')
        self.assertFalse(stale, 'SSH confirmation left on CMD')
        await right_click(3)
        self.control(self.main, MANUAL)  # no stale approval on return
        g.PostMessage(self.owned(self.main), wc.WM_KEYDOWN, wc.VK_ESCAPE, 1)
        await self.until(lambda: not self.visible(self.main, MANUAL), 'Escape did not dismiss SSH card')
        self.verify(1, 0)

    async def test_exit(self):
        await self.finish(await self.connect(), normal=True)
        await self.quiet(1, 1)

    async def test_default_off(self):
        await self.finish(await self.connect(enabled=False))
        await self.quiet(1, 1)


if __name__ == '__main__':
    EXE = Path(sys.argv.pop(1)).resolve(strict=True)
    unittest.main(verbosity=2)