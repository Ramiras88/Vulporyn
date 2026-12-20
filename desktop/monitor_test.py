"""Private desktop only: monitor_test Monitor.test_flow. Never execute a remote shell."""
import asyncio
import ctypes as c
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import psutil
import retry_test as base
from ssh_manager_test import capture, g, wc

TOGGLE, LOCK = 50028, 50024
PANEL, VIEW, PAUSE, CLOSE, RATE = range(4400, 4405)


class Sample(base.Shell):
    def exec_requested(self, command):
        self.peer.command_ok = not self.pty and command == self.peer.case.command
        return self.peer.command_ok

    def session_started(self):
        self.buffer = b''
        self.number = 0
        self.peer.samples = self

    def data_received(self, data, datatype):
        self.buffer += data
        while b'\n' in self.buffer:
            request, self.buffer = self.buffer.split(b'\n', 1)
            if request != b'1' or datatype is not None:
                self.peer.case.bad = True
                self.channel.exit(1)
                return
            self.number += 1
            n = self.number
            reply = (f'VP1 {8640000+n*200} {1000+n*100} {200+n*70} 4 '
                     f'8388608 2097152 104857600 60817408 {n*2097152} {n*1048576}\n')
            self.channel.write(reply.encode('ascii') if not self.peer.case.malformed else b'VP1 broken\n')


class Monitor(base.Retry):
    bad = malformed = False

    async def asyncSetUp(self):
        self.command = (Path(__file__).parents[1] / 'linux/desktop/vp_monitor_probe.py').read_text('utf-8').split('"""')[1]
        hook = patch.object(base.Peer, 'session_requested', lambda peer: base.Shell(peer) if peer.number == 1 else Sample(peer))
        hook.start()
        self.addCleanup(hook.stop)
        await super().asyncSetUp()

    def rect(self, h):
        l, t, r, b = g.GetWindowRect(self.owned(h))
        return (*g.ScreenToClient(self.main, (l, t)), *g.ScreenToClient(self.main, (r, b)))

    def bounds(self, panel, details, right):
        _, _, w, h = g.GetClientRect(self.main)
        l, t, r, b = self.rect(panel)
        unit = c.windll.user32.GetDpiForWindow(self.main)/96
        self.assertAlmostEqual(r, w, delta=2)
        self.assertAlmostEqual(b, h, delta=2)
        if right:
            self.assertAlmostEqual(t/unit, 30, delta=1)
            self.assertAlmostEqual((r-l)/unit, 278, delta=1)
        elif not details:
            self.assertLessEqual((b-t)/unit, 62)
        else:
            self.assertGreater((b-t)/unit, 86)
            self.assertGreater(t/unit, 90)
        rects = []
        for number in [VIEW, PAUSE, CLOSE] + ([RATE] if details else []):
            x, y, x1, y1 = self.rect(self.control(panel, number))
            self.assertTrue(l <= x < x1 <= r and t <= y < y1 <= b, (number, x, y, x1, y1, l, t, r, b))
            for a, d, a1, d1 in rects:
                self.assertTrue(x >= a1 or a >= x1 or y >= d1 or d >= y1)
            rects.append((x, y, x1, y1))
        self.assertEqual(self.text(self.control(panel, VIEW)), 'В строку' if details else 'Подробнее')
        print('layout', 'B' if details else 'A', (w,h), (l,t,r,b))

    async def enable(self):
        n = len(self.peers)+1
        self.send(self.main, wc.WM_COMMAND, TOGGLE)
        panel = self.control(self.main, PANEL)
        self.bounds(panel, False, False)
        await self.until(lambda: len(self.peers) == n, 'no collector connection')
        peer = self.peers[-1]
        clients = [p for p in psutil.Process(self.ui.p.pid).children() if p.name().lower() == 'ssh.exe']
        self.assertEqual(len(clients), 2)
        argv = next(p.cmdline() for p in clients if '-T' in p.cmdline())
        self.assertTrue('StrictHostKeyChecking=yes' in argv and '-tt' not in argv and
                        'PermitLocalCommand=no' in argv and argv[argv.index('-F')+1]=='none' and
                        argv[-2]=='127.0.0.1' and argv[-1] == self.command)
        peer.observed.set()
        await self.until(lambda: getattr(peer,'samples',None) and peer.samples.number, 'no request')
        self.assertTrue(peer.command_ok and not self.bad)
        return panel, peer

    async def test_flow(self):
        self.send(self.main, wc.WM_COMMAND, TOGGLE)  # CMD is not an SSH connection
        self.assertFalse(self.visible(self.main, PANEL))
        source = await self.connect(False)
        await asyncio.sleep(.5)
        self.assertEqual(len(self.peers), 1)
        self.assertFalse(self.visible(self.main, PANEL))
        panel, peer = await self.enable()
        await self.until(lambda: '75%' in self.text(panel), 'first memory sample')
        self.click(panel, VIEW)
        self.bounds(panel, True, True)
        self.assertIn('5', self.text(self.control(panel, RATE)))
        self.click(panel, RATE)
        self.assertIn('10', self.text(self.control(panel, RATE)))
        self.click(panel, RATE)
        self.assertIn('2', self.text(self.control(panel, RATE)))
        await self.until(lambda: '30%' in self.text(panel), 'CPU delta', 8)
        self.assertIn('58%', self.text(panel))
        self.assertIn('1,0 МБ/с', self.text(panel))
        await self.until(lambda: peer.samples.number >= 3, 'graph samples')
        capture(panel, 'monitor-b')
        self.click(panel, PAUSE)
        self.assertEqual(self.text(self.control(panel, PAUSE)), 'Продолжить')
        before = peer.samples.number
        await asyncio.sleep(2.4)
        self.assertEqual(peer.samples.number, before)
        for width, height in [(500,450), (1024,650)]:
            g.SetWindowPos(self.main, 0, 0, 0, width, height, wc.SWP_NOZORDER|wc.SWP_NOMOVE|wc.SWP_NOACTIVATE)
            self.bounds(panel, True, width>700)
        self.click(panel, VIEW)
        self.bounds(panel, False, False)
        capture(panel, 'monitor-a')
        g.SetWindowPos(self.main, 0, 0, 0, 360, 460, wc.SWP_NOZORDER|wc.SWP_NOMOVE|wc.SWP_NOACTIVATE)
        self.bounds(panel, False, False)
        capture(panel, 'monitor-narrow')
        g.SetWindowPos(self.main, 0, 0, 0, 1024, 650, wc.SWP_NOZORDER|wc.SWP_NOMOVE|wc.SWP_NOACTIVATE)
        self.click(panel, PAUSE)
        await self.until(lambda: peer.samples.number > before, 'resume')
        self.assertEqual(len(self.peers), 2, 'switch or pause created a connection')
        self.click(panel, CLOSE)
        await self.until(lambda: not g.IsWindow(panel) and peer.closed, 'stop')
        self.assertFalse(source.closed)
        panel, peer = await self.enable()
        self.send(self.main, wc.WM_COMMAND, LOCK)
        await self.until(lambda: not g.IsWindow(panel) and peer.closed, 'lock')
        self.send(self.main, wc.WM_COMMAND, TOGGLE)
        self.assertFalse(self.visible(self.main, PANEL))
        self.send(self.main, wc.WM_COMMAND, LOCK)
        panel, peer = await self.enable()
        self.assertFalse(source.shells[0].unexpected or self.bad)
        source.conn.abort()
        await self.until(lambda: not g.IsWindow(panel) and peer.closed, 'disconnect')
        self.assertEqual(len(self.peers),4)
        print('PASS off A B narrow rate pause resume close lock disconnect; no PTY input')

    async def test_pin_changed(self):
        source = await self.connect(False)
        pins = self.app / 'known_hosts'
        different = base.asyncssh.generate_private_key('ssh-ed25519').export_public_key()
        replacement = pins.read_bytes().split(b' ', 1)[0] + b' ' + different
        pins.write_bytes(replacement)
        self.send(self.main, wc.WM_COMMAND, TOGGLE)
        panel = self.control(self.main, PANEL)
        await self.until(lambda: len(self.peers) == 2, 'missing pinned launch')
        peer = self.peers[1]
        peer.observed.set()
        await self.until(lambda: peer.closed and 'недоступ' in self.text(panel).lower(), 'no safe refusal')
        self.assertFalse(peer.authenticated or getattr(peer, 'samples', None))
        self.assertEqual(pins.read_bytes(), replacement)
        self.assertFalse(source.closed or source.shells[0].unexpected)
        self.assertEqual(len(self.peers), 2)
        self.click(panel, CLOSE)
        print('PASS wrong host key: no auth, no retries, pin unchanged')

    async def test_bad_frame(self):
        self.malformed = True
        source = await self.connect(False, beside=True)
        panel, peer = await self.enable()
        await self.until(lambda: peer.closed and 'недоступ' in self.text(panel).lower(), 'no safe failure')
        self.assertFalse(source.closed or source.shells[0].unexpected)
        self.assertEqual(len(self.peers), 2)
        self.click(panel, CLOSE)
        await self.until(lambda: not g.IsWindow(panel), 'error dismiss')


if __name__ == '__main__':
    base.EXE = Path(sys.argv.pop(1)).resolve(strict=True)
    if len(sys.argv) == 1:
        sys.argv.extend(('Monitor.test_flow', 'Monitor.test_bad_frame', 'Monitor.test_pin_changed'))
    unittest.main(verbosity=2)
