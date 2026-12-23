"""Offline: no display, SSH processes, credentials or network."""
import os
import stat
import struct
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'linux' / 'desktop'))
import vp_monitor as monitor
from vp_core import Endpoint, SSHProfile


class ManagedMonitor(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, 'platform', 'darwin'))
        self.spawn = self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('no ssh')))
        self.factory = self.enterContext(patch.object(monitor.socket, 'socket'))
        self.enterContext(patch.object(os, 'getuid', return_value=501, create=True))
        self.path = '/tmp/vulp-lab/master'
        self.info = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o600, st_uid=501, st_dev=1,
                                    st_ino=2, st_ctime_ns=3)
        self.enterContext(patch.object(os, 'lstat', return_value=self.info))
        profile = SSHProfile(Endpoint.parse('lab@127.0.0.1:22101'))
        self.pane = SimpleNamespace(endpoint=profile, catalog_saved=True, established=True,
                                    live=True, ended=False, mux=None, tmux=False, manual=None,
                                    app=SimpleNamespace(portable=False, closed=False), pid=71,
                                    socket=self.path, remote=profile.commands(self.path)[1])

    def peer(self, pid=71, uid=501, extension=b''):
        self.enterContext(patch.object(monitor.socket, 'AF_UNIX', 1, create=True))
        self.enterContext(patch.object(monitor.socket, 'SCM_RIGHTS', 1, create=True))
        peer = self.factory.return_value.__enter__.return_value
        peer.getsockopt.side_effect = lambda level, opt, *args: (
            struct.pack('=II', 0, uid) if opt == 1 else pid)
        peer.sendmsg.return_value = 1
        reply = bytearray(struct.pack('!3I', 8 + len(extension), 1, 4) + extension
                          + struct.pack('!4I', 12, 0x80000006, 0, 3))

        def fragment(size):
            part = reply[:min(3, size)]
            del reply[:len(part)]
            return bytes(part)

        peer.recv.side_effect = fragment
        return peer

    def test_exact_fixed_probe_on_one_verified_socket(self):
        from vp_monitor_probe import PROBE
        peer = self.peer()
        worker = monitor.Collector(monitor.register_darwin(self.pane))
        self.assertTrue(worker.request(0))
        with patch.object(worker, '_exchange', create=True) as exchange:
            worker.run()
            exchange.assert_called_once()
        self.factory.assert_called_once_with(monitor.socket.AF_UNIX)
        peer.connect.assert_called_once_with(self.path)
        self.assertIn(call(0, 2), peer.getsockopt.call_args_list)
        self.assertIn(call(0, 1, 128), peer.getsockopt.call_args_list)
        command = PROBE.encode('ascii')
        packet = struct.pack('!10I', 0x10000002, 0, 0, 0, 0, 0, 0, 0xffffffff, 0, len(command)) + command
        self.assertEqual(peer.sendall.call_args_list, [call(struct.pack('!3I', 8, 1, 4)),
                         call(struct.pack('!I', len(packet)) + packet)])
        self.assertEqual(peer.sendmsg.call_count, 3)
        self.spawn.assert_not_called()

    def test_openssh_info_extension(self):
        info = struct.pack('!I4sI1s', 4, b'info', 1, b'0')
        for extra in (info, info[:-1], info[:8]):
            peer = self.peer(extension=extra)
            peer.reset_mock()
            worker = monitor.Collector(monitor.register_darwin(self.pane))
            worker.request(0)
            with patch.object(worker, '_exchange') as exchange:
                worker.run()
                if extra == info:
                    exchange.assert_called_once()
                else:
                    peer.sendall.assert_not_called()
                    peer.sendmsg.assert_not_called()

    def test_no_raw_route_no_unrequested_channel(self):
        master = monitor.register_darwin(self.pane)
        monitor.Collector(master).run()
        raw = monitor.Collector(master.route)
        raw.request(0)
        raw.run()
        worker = monitor.Collector(master)
        worker.request(0)
        self.info.st_ctime_ns += 1
        worker.run()
        self.factory.assert_not_called()
        self.spawn.assert_not_called()

    def test_unavailable_changed_or_wrong_peer_receives_nothing(self):
        for case in ('unavailable', 'changed', 'pid', 'uid', 'version', 'size', 'cancel'):
            with self.subTest(case=case):
                peer = self.peer(pid=72 if case == 'pid' else 71, uid=502 if case == 'uid' else 501)
                worker = monitor.Collector(monitor.register_darwin(self.pane))
                worker.request(0)
                if case == 'unavailable':
                    peer.getsockopt.side_effect = OSError
                if case == 'changed':
                    peer.connect.side_effect = lambda _: setattr(self.info, 'st_ino', 5)
                if case == 'cancel':
                    peer.connect.side_effect = lambda _: worker.close()
                if case in ('version', 'size'):
                    peer.recv.side_effect = [struct.pack('!I', 257 if case == 'size' else 8),
                                             struct.pack('!II', 1, 5)]
                worker.run()
                self.assertTrue(worker.stop.is_set())
                peer.sendall.assert_not_called()
                peer.sendmsg.assert_not_called()
                peer.connect.side_effect = None
        self.spawn.assert_not_called()

    def test_ui_passes_only_the_original_registration(self):
        gtk = Mock()
        gtk.Gdk.EventMask.POINTER_MOTION_MASK = 1
        gtk.Gdk.EventMask.LEAVE_NOTIFY_MASK = 2
        gtk.Gdk.EventMask.ENTER_NOTIFY_MASK = 4
        gtk.GLib.markup_escape_text.side_effect = str
        with patch.dict(sys.modules, vp_gtk=gtk, vp_files=Mock()):
            import vp_monitor_ui as ui
        p = self.pane
        p.monitor_session = monitor.register_darwin(p)
        route = (*p.monitor_session.route, p.pid, 18, p.endpoint)
        p.content = Mock()
        p.content.get_allocated_width.return_value = 900
        p.content.get_allocated_height.return_value = 520
        with patch.object(monitor.Collector, 'start'):
            panel = ui.Monitor(p, route)
            self.assertIs(panel.worker.master, p.monitor_session)
            p.pid += 1
            refused = ui.Monitor(p, route)
            self.assertIsNone(refused.worker.master)
            refused.worker.run()
        self.factory.assert_not_called()

    def test_registration_is_passive_and_requires_catalog_primary(self):
        p = self.pane
        self.assertIsNone(monitor.darwin_master(p))
        p.monitor_session = monitor.register_darwin(p)
        self.assertIsNotNone(p.monitor_session)
        self.assertEqual(monitor.darwin_master(p), p.monitor_session)
        for name, value in [('catalog_saved', False), ('established', False), ('live', False),
                            ('ended', True), ('mux', ('borrowed',)), ('tmux', True), ('manual', True),
                            ('endpoint', p.endpoint.endpoint), ('endpoint', None),
                            ('remote', ['ssh', 'alias']), ('pid', 0)]:
            with self.subTest(name=name), patch.object(p, name, value):
                self.assertIsNone(monitor.register_darwin(p))
                self.assertIsNone(monitor.darwin_master(p))
        with patch.object(p, 'pid', 72):
            self.assertIsNone(monitor.darwin_master(p))
        with patch.object(self.info, 'st_ino', 4):
            self.assertIsNone(monitor.darwin_master(p))
        for name, value in [('st_uid', 502), ('st_mode', stat.S_IFREG | 0o600),
                            ('st_mode', stat.S_IFSOCK | 0o666)]:
            with patch.object(self.info, name, value):
                self.assertIsNone(monitor.register_darwin(p))
        self.factory.assert_not_called()
        self.spawn.assert_not_called()


if __name__ == '__main__':
    unittest.main()
