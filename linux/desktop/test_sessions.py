"""Offline session contracts. Live disposable GTK/OpenSSH coverage: sessions_smoke.py."""

import unittest
from importlib.util import find_spec


class Sessions(unittest.TestCase):
    def test_bounded_control_process(self):
        import vp_sessions as s
        self.assertTrue(hasattr(s, 'request'), 'bounded one-shot request missing')
        if not hasattr(__import__('os'), 'getuid'):
            self.skipTest('Unix nonblocking pipes')
        import sys
        import threading
        from unittest.mock import patch
        cancel = threading.Event()
        for code in ('import time;time.sleep(3)', 'print("a"*200000)',
                     'print("VP1\\nlab\\n/foo\\nMISSING");exit(255)'):
            with patch.object(s, 'channel', return_value=[sys.executable, '-Ic', code]):
                with self.assertRaisesRegex(ValueError, 'неизвестен'):
                    s.request('/tmp/key', 'list', cancel, timeout=.3)
        cancel.set()
        with patch.object(s.subprocess, 'Popen') as spawn, self.assertRaises(ValueError):
            s.request('/tmp/key', 'list', cancel)
        spawn.assert_not_called()

    def test_bad_launch_or_termination_ack_is_never_success(self):
        import vp_sessions as s
        from threading import Event
        from unittest.mock import patch
        item = s.Session('123', '$2', '1700000000', 2, 'manual', '/')
        for mode, data in (('kill', b''), ('kill', b'STALE\n'), ('kill', b'warning\nDONE\n'),
                           ('create', b'123 $0 10'), ('create', b'123 $0 10\nnoise\n')):
            with patch.object(s, '_exchange', return_value=data), self.assertRaises(ValueError):
                s.request('/tmp/key', mode, Event(), item=item, payload=b'user\nx\n/\ncommand\n')

    def test_control_channel_and_identity(self):
        import vp_sessions as s
        self.assertTrue(hasattr(s, 'channel'), 'SSH mux channel missing')
        item = s.Session('123', '$2', '1700000000', 2, 'evil$(id);', '/foo')
        for mode in ('attach', 'kill'):
            argv = s.channel('/tmp/private/mux', mode, item)
            self.assertIn('ProxyCommand=/bin/false', argv)
            self.assertIn('BatchMode=yes', argv)
            self.assertIn('/tmp/private/mux', argv)
            self.assertNotIn(item.name, argv[-1])
            for field in (item.sid, item.created, item.server, 'if-shell'):
                self.assertIn(field, argv[-1])
            if mode == 'attach':
                self.assertIn('-tt', argv)
                self.assertNotIn(' -d', argv[-1])
                self.assertNotIn('kill-session', argv[-1])
            else:
                self.assertIn('-T', argv)
                self.assertIn('kill-session', argv[-1])
        for bad in (None, '', '/tmp/%C', 'relative'):
            with self.assertRaises(ValueError):
                s.channel(bad, 'list')

    def test_create_nonreplay(self):
        import vp_sessions as s
        self.assertTrue(hasattr(s, 'creation'), 'create request missing')
        snap = s.Snapshot('lab', '/home/lab', (s.Session('1', '$0', '1', 1, 'same', '/'),))
        for name, command in (('same', 'x'), ('-a', ''), ('foo:bar', 'x'), ('', ''),
                              ('x', 'one\ntwo'), ('x', 'bad\x00'), ('x', 'x' * 4097)):
            with self.assertRaises(ValueError):
                s.creation(snap, name, '/', command)
        command = "echo 'hi' \"$(date)\"; printf '%s' '#{pid}';"
        data = s.creation(snap, 'build', '/a b', command)
        self.assertEqual(data.splitlines()[-1], command.encode())
        argv = s.channel('/tmp/private/mux', 'create')
        self.assertNotIn(command, str(argv))
        self.assertNotIn('send-keys', argv[-1])
        self.assertNotIn(' -A', argv[-1])
        self.assertIn('new-session', argv[-1])
        self.assertNotIn('umask 077', argv[-1])
        self.assertIn('mkfifo -m 600', argv[-1])

    def test_list_manual_shared_and_malformed(self):
        self.assertIsNotNone(find_spec('vp_sessions'), 'no on-demand session transport')
        import vp_sessions as s
        head = b'VP1\nlab\n/home/lab\n'
        row = b'123\t$0\t1700000000\t2\tother $name\t/a b\n'
        snap = s.parse(head + row + b'END\n')
        self.assertEqual((snap.user, snap.cwd, snap.missing), ('lab', '/home/lab', False))
        item, = snap.items
        self.assertEqual((item.name, item.clients, item.path), ('other $name', 2, '/a b'))
        self.assertEqual(s.parse(head + b'END\n').items, ())
        self.assertTrue(s.parse(head + b'MISSING\n').missing)
        for bad in (b'', b'MISSING\n', head, head + row, head + row * 2 + b'END\n',
                    *[head + row.replace(b'$0', x) + b'END\n' for x in
                      (b'$1;id', b'\x1b', b'0', b'1', b'$-1', b'$2\n')],
                    *[head + row.replace(b'other', x) + b'END\n' for x in
                      (b'\xff', b'\t', b'\x01', '\u202e'.encode(), b'a' * 100000)]):
            with self.assertRaises(ValueError):
                s.parse(bad)
