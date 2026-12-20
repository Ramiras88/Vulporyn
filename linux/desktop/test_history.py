"""Synthetic only. No shell, real home, network, or GI dependency."""
import os
import stat
import struct
import subprocess
import threading
import unittest
from contextlib import ExitStack
from unittest.mock import MagicMock, Mock, patch


class Panel(unittest.TestCase):
    def setUp(self):
        import sys
        from vp_core import Endpoint, SSHProfile
        gtk = Mock(CTRL=4, SHIFT=1, ALT=8)
        gtk.pack.side_effect = lambda box, item, *args: item
        gtk.style.side_effect = lambda widget, *args: widget
        gtk.label.side_effect = lambda *a, **k: Mock()
        gtk.Gdk.keyval_name.side_effect = str
        gtk.Gtk.Button.side_effect = lambda **kwargs: Mock()
        manager = Mock()
        manager.control.side_effect = lambda *args: Mock()
        with patch.dict(sys.modules, vp_gtk=gtk, vp_manager=manager, vp_commands_ui=Mock()):
            sys.modules.pop('vp_history_ui', None)
            import vp_history_ui as ui
        self.p = p = Mock()
        p.app.ws.focus = p
        p.app.closed = False
        p.app.ws.lock_epoch = 1
        p.endpoint = SSHProfile(Endpoint.parse('lab@[::1]'), 'nickname')
        self.route = ('/master', (1, 2, 3), 91, 91, 22, p.endpoint)
        p.monitor_route.return_value = self.route
        reader = patch.object(ui, 'Reader')
        self.reader = reader.start()
        self.addCleanup(reader.stop)
        self.worker = self.reader.return_value
        self.worker.is_alive.return_value = False
        self.panel = p.app.history = ui.BashHistory(p, self.route)
        self.panel.draft.get_text.return_value = ''

    def test_explicit_once_search_insert_and_cleanup(self):
        h = self.panel
        self.reader.assert_not_called()
        self.assertEqual(h.host, 'lab@[::1]:22')
        self.assertEqual(h.state, 'ask')
        h.allow()
        h.allow()
        self.reader.assert_called_once_with(self.route[:3])
        self.worker.start.assert_called_once()
        self.worker.result = ('git status', 'ls -la', 'systemctl status nginx')
        self.assertTrue(h.tick())
        self.assertEqual(h.state, 'ready')
        self.assertEqual(h.hits, ())
        h.draft.get_text.return_value = 'TAT'
        h.refresh()
        self.assertEqual(h.hits, ('git status', 'systemctl status nginx'))
        for key in ('Down', 'Tab', 'Return', 'KP_Enter'):
            self.assertTrue(h.keyboard(h.draft, Mock(keyval=key, state=0)))
        h.draft.set_text.assert_called_once_with('systemctl status nginx')
        h.insert(0)
        h.draft.set_text.assert_called_with('git status')
        self.p.term.feed_child.assert_not_called()
        h.close()
        self.worker.close.assert_called()
        self.assertEqual((h.state, h.items, h.hits), ('off', (), ()))
        h.draft.set_text.assert_called_with('')
        for text in h.labels:
            text.set_text.assert_called_with('')
        self.assertIsNone(self.p.app.history)
        h.allow()
        self.worker.start.assert_called_once()

    def test_lost_before_allow(self):
        self.p.monitor_route.return_value = None
        self.panel.allow()
        self.reader.assert_not_called()
        self.assertIsNone(self.p.app.history)

    def test_late_reply_after_switch_ignored(self):
        self.panel.allow()
        self.worker.result = ('ls /srv',)
        self.p.app.ws.focus = Mock()
        self.assertFalse(self.panel.tick())
        self.assertEqual(self.panel.items, ())
        self.worker.close.assert_called()

    def test_pin_changed_before_click(self):
        h = self.panel
        h.allow()
        self.worker.result = ('pwd',)
        h.draft.get_text.return_value = 'pw'
        h.tick()
        self.assertEqual(h.hits, ('pwd',))
        self.p.monitor_route.return_value = ('/master', (1, 2, 4), *self.route[2:])
        h.insert(0)
        h.draft.set_text.assert_called_once_with('')
        self.assertEqual(h.hits, ())
        self.assertIsNone(self.p.app.history)

    def test_cancel_pending_and_invalidate_timer(self):
        h = self.panel
        h.allow()
        self.worker.is_alive.return_value = True
        h.tick()
        self.assertEqual(h.state, 'loading')
        h.close()
        self.worker.close.assert_called()
        self.worker.result = ('pwd',)
        self.assertFalse(h.tick())
        self.assertEqual(h.items, ())

    def test_unavailable(self):
        self.panel.allow()
        self.worker.result = None
        self.panel.tick()
        self.assertEqual(self.panel.state, 'unavailable')

    def test_no_eligible(self):
        self.panel.allow()
        self.worker.result = ()
        self.panel.tick()
        self.assertEqual(self.panel.state, 'empty')


class Transport(unittest.TestCase):
    def test_only_pinned_peer_and_fixed_noninteractive_command(self):
        import vp_monitor as mux
        from vp_history_probe import PROBE
        pin = (1, 2, 3)
        info = Mock(st_dev=1, st_ino=2, st_ctime_ns=3, st_uid=1000, st_mode=stat.S_IFSOCK | 0o600)
        with patch.object(os, 'fstat', return_value=info), patch.object(os, 'getuid', return_value=1000, create=True), \
                patch.object(mux.socket, 'socket') as sock, patch.object(mux.socket, 'AF_UNIX', 1, create=True), \
                patch.object(mux.socket, 'SO_PEERCRED', 17, create=True), \
                patch.object(subprocess, 'Popen') as launch:
            peer = sock.return_value.__enter__.return_value
            for pid, uid in ((13, 1000), (12, 0), (12, 1000)):
                peer.getsockopt.return_value = struct.pack('3i', pid, uid, 0)
                if (pid, uid) != (12, 1000):
                    with self.assertRaises(ValueError):
                        mux.launch(42, pin, 12, threading.Event(), history=True)
                    launch.assert_not_called()
            for mode in (stat.S_IFREG | 0o600, stat.S_IFSOCK | 0o666):
                info.st_mode = mode
                with self.assertRaises(ValueError):
                    mux.launch(42, pin, 12, threading.Event(), history=True)
                launch.assert_not_called()
            info.st_mode = stat.S_IFSOCK | 0o600
            mux.launch(42, pin, 12, threading.Event(), history=True)
            args = launch.call_args.args[0]
            self.assertEqual(args[:5], ['/usr/bin/ssh', '-F', 'none', '-S', f'/proc/{os.getpid()}/fd/42'])
            self.assertEqual(args[-3:], ['--', 'vp-mux.invalid', PROBE])
            for opt in ('ProxyCommand=/bin/false', 'ControlMaster=no', 'BatchMode=yes', '-T',
                        'ClearAllForwardings=yes', 'ForwardAgent=no', 'StrictHostKeyChecking=yes'):
                self.assertIn(opt, args)
            for stream in ('stdin', 'stderr'):
                self.assertEqual(launch.call_args.kwargs[stream], subprocess.DEVNULL)

    def exchange(self, chunks, code=0, *, expire=False, cancel=False, replace=False):
        import vp_history as h
        pin = (1, 2, 3)
        reader = h.Reader(('/private/socket', pin, 12))
        child = MagicMock()
        child.__enter__.return_value = child
        child.wait.return_value = code
        child.stdout.fileno.return_value = 81
        with ExitStack() as stack:
            def mock(obj, name, **opts):
                return stack.enter_context(patch.object(obj, name, create=True, **opts))
            mock(os, 'O_PATH', new=1)
            mock(os, 'O_NOFOLLOW', new=2)
            mock(os, 'open', return_value=42)
            release = mock(os, 'close')
            mock(h, 'identity', side_effect=[pin, (1, 2, 4) if replace else pin])
            launch = mock(h, 'launch', return_value=child)
            mock(h.selectors, 'DefaultSelector').return_value.__enter__.return_value.select.return_value = True
            mock(os, 'read', side_effect=chunks)
            if expire:
                mock(h.time, 'monotonic', return_value=float('inf'))
            if cancel:
                launch.side_effect = lambda *a, **k: reader.close() or child
            reader.start()
            reader.join(2)
            self.assertFalse(reader.is_alive())
            release.assert_called_once_with(42)
            launch.assert_called_once_with(42, pin, 12, reader.stop, history=True)
            child.kill.assert_called()
            result = reader.result
            reader.close()
            self.assertIsNone(reader.result)
            return result

    def test_bounded_fragmented_reply_exit_and_replacement(self):
        self.assertEqual(self.exchange([b'VP', b'H1\npw', b'd\n', b'']), ('pwd',))
        self.assertEqual(self.exchange([b'VPH1\n', b'']), ())
        for chunks in ([b'garbage', b''], [b'VPH1\n' + b'\n' * 65536, b'x', b'']):
            self.assertIsNone(self.exchange(chunks))
        for opts in (dict(code=1), dict(expire=True), dict(cancel=True), dict(replace=True)):
            self.assertIsNone(self.exchange([b'VPH1\npwd\n', b''], **opts))

    def test_cancel_before_start_opens_nothing(self):
        from vp_history import Reader
        reader = Reader(('/socket', (1, 2, 3), 77))
        reader.close()
        with patch.object(os, 'open') as opened:
            reader.run()
            opened.assert_not_called()
        self.assertIsNone(reader.result)


class Filtering(unittest.TestCase):
    def test_only_simple_entries_and_no_likely_credentials(self):
        from vp_history import parse
        for line in (b' ls /srv', b'pwd ', b'ls\t/srv', b'ls \xff', b'ls foo\r', b'ls \0',
                     b'ls \x1b[2J', 'ls foo\u202e'.encode(), 'ls a\u200d'.encode(), b'# pwd',
                     b'foo=value', b'export API_KEY=demo', b'curl https://a:b@example.test',
                     b'git -c http.extraHeader=Authorization', b'docker login -pX', b'echo password',
                     b'git status --password abc', b'ls /srv/secrets', b'ls /root/.ssh/id_ed25519',
                     b'ls /etc/shadow', b'ls .env', b'ls /cert.pem', b'ls --token demo', b'ls -pfoo',
                     b'ls Bearer abc', b'ls api-key', b'ls COOKIE', b'ls ghp_mock', b'ls sk-test',
                     b'ls ABCdef123qwertyUi', b'ls 1234567890123456789012345', b'ls abcd.abcd.abcdef',
                     b'ls -----BEGIN PRIVATE KEY-----', b'ls /tmp;pwd', b'ls && pwd', b'ls | cat',
                     b'ls `pwd`', b'ls $(pwd)', b'ls >file', b'pwd # comment', b'rm -rf /'):
            with self.subTest(line=line):
                self.assertEqual(parse(b'VPH1\n' + line + b'\n'), ())
        self.assertEqual(parse(b'VPH1\nnginx -t\nls -lh /srv/backup\ndu -sh /srv/backup\n'),
                         ('du -sh /srv/backup', 'ls -lh /srv/backup', 'nginx -t'))

    def test_no_multiline_payload_or_resync_on_fake_timestamp(self):
        from vp_history import parse
        for opener in (b'echo "', b"echo 'abc", b'cat <<-EOF', b'pwd \\', b'ls |', b'ls && ',
                       b'if true; then', b'  while :; do', b'case abc in', b'cmd() {', b'[[',
                       b'echo "' + b'x' * 513, b'-----BEGIN PRIVATE KEY-----', b'ls; for i in a',
                       b'foo=$(', b'cat <<\xff', b'ls | # comment', b'cat `', b'echo x#y "',
                       b'ls |&', b'echo "abc" | # more', b'ls && # comment', b'#-----BEGIN PRIVATE KEY-----'):
            with self.subTest(opener=opener):
                self.assertEqual(parse(b'VPH1\npwd\n' + opener + b'\n#1234567890\nls /srv\nEOF\n'), ('pwd',))

    def test_frame_and_recent_complete_commands(self):
        from vp_history import parse
        self.assertEqual(parse(b'VPH1\n'), ())
        for data in (b'', b'VPH2\npwd\n', b'VPH1\r\npwd\n', b'hello\nVPH1\n', b'VPH1\n' + b'\n' * 65537):
            with self.assertRaises(ValueError):
                parse(data)
        self.assertEqual(parse(b'VPH1\n' + b'\n' * 65532 + b'pwd\n'), ('pwd',))
        rows = ['git status --short', 'systemctl status nginx', 'docker ps', 'ls -la /srv',
                'journalctl -u nginx', 'pwd']
        frame = b'VPH1\npwd\n#1734573456\n\n' + '\n'.join(rows).encode() + b'\nls -a'
        self.assertEqual(parse(frame), tuple(reversed(rows)))
        many = [f'ls /srv/{i}' for i in range(300)]
        self.assertEqual(parse(b'VPH1\n' + '\n'.join(many * 2).encode() + b'\n'), tuple(many[:-257:-1]))
        line = b'ls' + b' /dir' * 102
        self.assertEqual(parse(b'VPH1\n' + line + b'\n' + line + b'x\n'), (line.decode(),))
