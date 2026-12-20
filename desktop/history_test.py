"""Private desktop only. AsyncSSH accepts the exact fixed probe but never runs it."""
import asyncio
import ctypes as c
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import psutil
import retry_test as base
from ssh_manager_test import capture, g, wc

OPEN, LOCK = 50032, 50024
PANEL, ALLOW, CLOSE, DRAFT, ROWS, STATUS = range(4550, 4556)


class Sample(base.Shell):
    def exec_requested(self, command):
        self.peer.command_ok = not self.pty and command == self.peer.case.command
        return self.peer.command_ok

    def session_started(self):
        self.channel.write(self.peer.case.frame)
        self.channel.exit(0)


class History(base.Retry):
    frame = (b'VPH1\npwd\ngit status --short\nexport TOKEN=fixture\n'
             b'systemctl status nginx\n#1700000000\npwd\n')

    async def asyncSetUp(self):
        self.command = (Path(__file__).parents[1] / 'linux/desktop/vp_history_probe.py').read_text('utf8').split('"""')[1]
        hook = patch.object(base.Peer, 'session_requested', lambda peer: base.Shell(peer) if peer.number == 1 else Sample(peer))
        hook.start()
        self.addCleanup(hook.stop)
        await super().asyncSetUp()

    def open(self):
        self.send(self.main, wc.WM_COMMAND, OPEN)
        return self.control(self.main, PANEL)

    async def grant(self, panel, *, compact=False):
        n = len(self.peers) + 1
        self.click(panel, ALLOW)
        await self.until(lambda: len(self.peers) == n, 'no independent transport')
        peer = self.peers[-1]
        argv = next(p.cmdline() for p in psutil.Process(self.ui.p.pid).children()
                    if p.name().lower() == 'ssh.exe' and '-T' in p.cmdline())
        self.assertTrue('StrictHostKeyChecking=yes' in argv and '-tt' not in argv and
                        'PermitLocalCommand=no' in argv and argv[argv.index('-F')+1]=='none' and
                        argv[-2]=='127.0.0.1' and argv[-1] == self.command)
        peer.observed.set()
        await self.until(lambda: peer.closed and self.visible(panel, DRAFT), 'history not loaded')
        self.assertTrue(peer.command_ok)
        if compact:
            self.assertFalse(self.visible(panel, ROWS), 'no automatic picker')
            return self.control(panel, DRAFT)
        return self.control(panel, DRAFT), self.control(panel, ROWS)

    def action(self, number):
        self.send(self.main, wc.WM_COMMAND, number)

    def draft(self, field, text):
        buf = c.create_unicode_buffer(text)
        self.send(field, wc.WM_SETTEXT, 0, c.addressof(buf))
        self.send(field, wc.EM_SETSEL, len(text), len(text))

    async def test_switches(self):
        peer = await self.connect(False)
        self.action(50033)
        self.assertFalse(self.visible(self.main, PANEL), 'global switch defaults off')
        self.action(50026)
        self.action(50033)
        panel = self.control(self.main, PANEL)
        field = self.control(panel, DRAFT)
        self.assertFalse(self.visible(panel, ALLOW), 'dictionary must not require SSH')
        self.draft(field, 'docker co')
        await self.until(lambda: self.visible(panel, 4559), 'dictionary ghost')
        self.assertFalse(self.visible(panel, 4557), 'A is the default')
        g.PostMessage(self.owned(field), wc.WM_KEYDOWN, wc.VK_RIGHT, 1)
        await self.until(lambda: self.text(field) == 'docker compose logs', 'right accepts only visible tail')
        self.click(panel, CLOSE)
        self.action(50036)  # enable the optional count button
        self.action(50040)  # four characters
        self.action(50033)
        panel = self.control(self.main, PANEL)
        field = self.control(panel, DRAFT)
        self.draft(field, 'doc')
        await asyncio.sleep(.2)
        self.assertFalse(self.visible(panel, 4557) or self.visible(panel, 4559))
        self.draft(field, 'dock')
        await self.until(lambda: self.visible(panel, 4557), 'optional count')
        capture(panel, 'hints-count')
        self.click(panel, 4557)
        await self.until(lambda: self.visible(panel, ROWS), 'open list')
        self.assertGreater(self.send(self.control(panel, ROWS), wc.LB_GETCOUNT), 1)
        capture(panel, 'hints-list')
        self.click(panel, 4558)
        await self.until(lambda: self.visible(panel, ROWS), 'open search')
        self.click(panel, CLOSE)
        for switch in (50027, 50041, 50034, 50026):
            self.action(switch)
            self.action(50033)
            self.assertFalse(self.visible(self.main, PANEL), f'disabled by {switch}')
            self.action(switch)
            self.action(50033)
            self.click(self.control(self.main, PANEL), CLOSE)
        self.assertEqual(self.counts(), (1, 1, 1))
        await self.probe(peer, b'freshInput')
        print('VP_SWITCHES_PASS A/B, minimum, list, details, tab/profile/source/global off, no reader')

    async def test_inline_sources(self):
        self.frame = (b'VPH1\ndocker compose logs -f web\ndocker compose logs -f web\n'
                      b'docker compose top\ncat .env\ngit show\n')
        peer = await self.connect(False)
        self.action(50026)
        self.action(50035)
        for expected in ('docker compose logs -f web', 'docker compose logs', 'docker compose logs -f web'):
            self.action(50033)
            panel = self.control(self.main, PANEL)
            self.assertIn(self.address, self.text(self.control(panel, 4556)))
            self.assertFalse(self.visible(panel, DRAFT))
            field = await self.grant(panel, compact=True)
            self.draft(field, 'docker co')
            await self.until(lambda: self.visible(panel, 4559), 'combined ghost')
            g.PostMessage(self.owned(field), wc.WM_KEYDOWN, wc.VK_RIGHT, 1)
            await self.until(lambda: self.text(field) == expected, 'draft priority')
            self.assertFalse(self.visible(panel, ROWS))
            if len(self.peers) == 2:
                self.click(panel, CLOSE)
                self.action(50037)  # prefer built-in commands
            elif len(self.peers) == 3:
                self.click(panel, CLOSE)
                self.action(50034)  # history alone
            else:
                self.action(LOCK)
                await self.until(lambda: not g.IsWindow(panel), 'erase on lock')
                self.action(LOCK)
                self.action(50033)
                panel = self.control(self.main, PANEL)
                self.assertTrue(self.visible(panel, ALLOW), 'new approval required')
                self.click(panel, CLOSE)
        await asyncio.sleep(.3)
        self.assertEqual(len(self.peers), 4, 'one read per explicit grant')
        self.assertEqual((peer.shells[0].received, peer.shells[0].unexpected), (0, 0))
        print('VP_INLINE_PASS frequency, priority, history only, fresh consent, no PTY input')

    async def test_history(self):
        self.send(self.main, wc.WM_COMMAND, OPEN)
        self.assertFalse(self.visible(self.main, PANEL))
        peer = await self.connect(False, beside=True)
        panel = self.open()
        self.assertIn(self.address, self.text(self.control(panel, 4556)))
        capture(panel, 'history-ask')
        self.click(panel, CLOSE)
        await self.until(lambda: not g.IsWindow(panel), 'consent dismiss')
        self.assertEqual(len(self.peers), 1)
        panel = self.open()
        field, rows = await self.grant(panel)
        self.assertEqual(self.send(rows, wc.LB_GETCOUNT), 3)
        query = c.create_unicode_buffer('StAtUs')
        self.send(field, wc.WM_SETTEXT, 0, c.addressof(query))
        self.assertEqual(self.send(rows, wc.LB_GETCOUNT), 2)
        capture(panel, 'history-results')
        g.PostMessage(self.owned(field), wc.WM_KEYDOWN, wc.VK_DOWN, 1)
        g.PostMessage(self.owned(field), wc.WM_KEYDOWN, wc.VK_TAB, 1)
        await self.until(lambda: self.text(field) == 'git status --short', 'draft insertion')
        for _ in range(3):
            g.PostMessage(self.owned(field), wc.WM_KEYDOWN, wc.VK_RETURN, 1)
        await asyncio.sleep(.2)
        self.assertEqual(self.text(field), 'git status --short')
        g.SetWindowPos(self.main, 0, 0, 0, 460, 310, wc.SWP_NOZORDER|wc.SWP_NOMOVE|wc.SWP_NOACTIVATE)
        self.assertEqual(self.text(field), 'git status --short')
        capture(panel, 'history-narrow')
        self.send(rows, wc.LB_SETCURSEL, 0)
        self.send(panel, wc.WM_COMMAND, (wc.LBN_SELCHANGE << 16) | ROWS, rows)
        self.assertEqual(self.text(field), 'systemctl status nginx')
        self.send(self.main, wc.WM_CHAR, wc.VK_RETURN, 1)
        self.send(self.main, wc.WM_COMMAND, LOCK)
        await self.until(lambda: not g.IsWindow(panel), 'erase on lock')
        self.send(self.main, wc.WM_COMMAND, OPEN)
        self.assertFalse(self.visible(self.main, PANEL))
        self.send(self.main, wc.WM_COMMAND, LOCK)
        panel = self.open()
        self.assertFalse(self.visible(panel, DRAFT))
        self.send(self.main, wc.WM_COMMAND, 204)
        await self.until(lambda: not g.IsWindow(panel), 'erase on split switch')
        self.assertEqual(len(self.peers), 2)
        self.assertEqual((peer.shells[0].received, peer.shells[0].unexpected), (0, 0))
        self.send(self.main, wc.WM_COMMAND, 204)
        panel = self.open()
        await self.grant(panel)
        peer.conn.abort()
        await self.until(lambda: not g.IsWindow(panel), 'erase on disconnect')
        print('VP_HISTORY_PASS opt-in, dedicated channel, substring, Tab draft, no PTY, lock, split, disconnect')

    async def test_held_enter(self):
        peer = await self.connect(False)
        panel = self.open()
        field, rows = await self.grant(panel)
        g.PostMessage(self.owned(field), wc.WM_KEYDOWN, wc.VK_RETURN, 1)
        await asyncio.sleep(.1)
        self.assertEqual(peer.shells[0].unexpected, 0, 'Return while draft is open')
        self.click(panel, CLOSE)
        await self.until(lambda: not g.IsWindow(panel), 'close while Enter held')
        await asyncio.sleep(.1)
        self.assertEqual(peer.shells[0].unexpected, 0, 'closing the draft')
        for _ in range(3):
            g.PostMessage(self.owned(self.main), wc.WM_KEYDOWN, wc.VK_RETURN, (1 << 30) | 1)
        g.PostMessage(self.owned(self.main), wc.WM_KEYUP, wc.VK_RETURN, 1)
        await asyncio.sleep(.35)
        self.assertEqual((peer.shells[0].received, peer.shells[0].unexpected), (0, 0))
        peer.shells[0].expected = b'Z'
        self.type_probe(b'Z')
        await self.until(lambda: peer.shells[0].received == 1, 'fresh input after close')
        self.assertFalse(peer.shells[0].unexpected)
        print('PASS held Return through close, fresh input only')

    async def test_changed_pin(self):
        source = await self.connect(False)
        pins = self.app / 'known_hosts'
        other = base.asyncssh.generate_private_key('ssh-ed25519').export_public_key()
        replacement = pins.read_bytes().split(b' ', 1)[0] + b' ' + other
        pins.write_bytes(replacement)
        panel = self.open()
        self.click(panel, ALLOW)
        await self.until(lambda: len(self.peers) == 2 or 'недоступ' in self.text(self.control(panel, STATUS)).lower(), 'no safe refusal')
        if len(self.peers) == 2:
            self.peers[1].observed.set()
            await self.until(lambda: self.peers[1].closed, 'pin rejection')
            self.assertFalse(self.peers[1].authenticated)
        await self.until(lambda: 'недоступ' in self.text(self.control(panel, STATUS)).lower(), 'failure status')
        self.assertEqual(pins.read_bytes(), replacement)
        self.assertFalse(source.closed or source.shells[0].unexpected or self.visible(panel, DRAFT))
        self.click(panel, CLOSE)
        print('PASS changed host key: no auth, no history, no PTY input')


if __name__ == '__main__':
    base.EXE = Path(sys.argv.pop(1)).resolve(strict=True)
    if len(sys.argv) == 1:
        sys.argv.extend(('History.test_history', 'History.test_changed_pin', 'History.test_held_enter',
                         'History.test_switches', 'History.test_inline_sources'))
    unittest.main(verbosity=2)
