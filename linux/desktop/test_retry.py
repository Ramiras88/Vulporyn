"""One-shot SSH consent: temporary settings and inert key stand-ins only."""

import json
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from vp_core import Endpoint, SSHBook, SSHProfile


class RetryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "hosts"
        self.key = self.path.with_name("fixture key")
        self.key.write_bytes(b"not a key")
        self.server = Endpoint.parse("dev@build:2222")
        self.profile = SSHProfile(self.server, auth="key", key=str(self.key))
        self.book = SSHBook(self.path)

    def test_only_explicit_saved_opt_in(self):
        self.assertFalse(getattr(self.profile, "retry", True), "missing default-off flag")
        from vp_retry import allowed, consent

        self.book.save(self.profile)
        self.assertNotIn("retry", json.loads(self.book.path.read_bytes())["items"][0])
        self.assertFalse(allowed(self.profile, self.path))
        enabled = consent(self.profile)
        self.assertFalse(allowed(enabled, self.path))
        self.book.save(enabled, self.profile)
        self.assertEqual(SSHBook(self.path).items, [enabled])
        self.assertTrue(allowed(enabled, self.path))
        for auth in ("auto", "agent", "password"):
            with self.assertRaises(ValueError):
                consent(SSHProfile(self.server, auth=auth))
        with self.assertRaises(ValueError):
            replace(enabled, retry=True)
        self.book.remove(enabled)
        self.assertFalse(allowed(enabled, self.path))
        self.book.save(consent(self.profile))
        self.assertFalse(allowed(enabled, self.path), "recreated profile revived an old consent")

    def test_route_and_key_are_pinned_without_reading_key_data(self):
        from vp_retry import allowed, consent

        enabled = consent(self.profile)
        self.book.save(enabled)
        for changed in (replace(enabled, endpoint=Endpoint.parse("other")),
                        replace(enabled, key=str(self.path.with_name("other")))):
            self.book.save(changed, enabled)
            self.assertFalse(allowed(changed, self.path))
            self.book.save(enabled, changed)
        self.key.write_bytes(b"new stand-in")
        self.assertFalse(allowed(enabled, self.path))
        self.key.unlink()
        with self.assertRaises(ValueError):
            consent(self.profile)
        self.book.path.write_bytes(b"bad")
        self.assertFalse(allowed(enabled, self.path))

    def test_batch_is_strict_without_weakening_manual_or_sftp(self):
        profile = self.profile
        normal, files = profile.commands("socket")
        self.assertIn("StrictHostKeyChecking=ask", normal)
        master, attach = profile.commands("socket", batch=True)
        self.assertEqual(attach, files)
        self.assertNotIn(profile.key, attach)
        self.assertEqual(master[-2:], ["--", "dev@build"])
        self.assertNotIn("StrictHostKeyChecking=ask", master)
        for item in ("StrictHostKeyChecking=yes", "BatchMode=yes", "ConnectionAttempts=1",
                     "IdentityAgent=none", "IdentitiesOnly=yes", "PreferredAuthentications=publickey",
                     "KbdInteractiveAuthentication=no", "PasswordAuthentication=no", "-M", "none"):
            self.assertIn(item, master)
        for auth in ("auto", "password", "agent"):
            with self.assertRaises(ValueError):
                SSHProfile(self.server, auth=auth).commands("socket", batch=True)


class LossTest(unittest.TestCase):
    # Local OpenSSH events from an authenticated Mint loopback through a cut TCP relay.
    socket = '/tmp/vulp-fixture/abcdef'
    start = (b'debug1: clientloop.c:client_loop():1459 (pid=123): Entering interactive session.\r\n'
             b'debug1: clientloop.c:client_loop():1464 (pid=123): pledge: id\r\n'
             b'debug2: clientloop.c:client_status_confirm():839 (pid=123): PTY allocation request accepted on channel 1\r\n'
             b'debug2: clientloop.c:client_status_confirm():839 (pid=123): shell request accepted on channel 1\r\n')
    master = b'debug1: channels.c:channel_free():721 (pid=123): channel 0: free: /tmp/vulp-fixture/abcdef, nchannels 2\r\n'
    shell = b'debug1: channels.c:channel_free():721 (pid=123): channel 1: free: client-session, nchannels 1\r\n'
    end = (b'clientloop.c:client_loop():1705 (pid=123): Transferred: sent 3740, received 3500 bytes, in 1.2 seconds\r\n'
           b'clientloop.c:client_loop():1708 (pid=123): Bytes per second: sent 3044.0, received 2848.7\r\n'
           b'debug1: clientloop.c:client_loop():1711 (pid=123): Exit status -1\r\n')

    def test_only_complete_local_sequence_for_same_child(self):
        from vp_retry import LossProof

        good = self.start + self.master + self.shell + self.end
        for n in (1, 23, len(good)):
            proof = LossProof(self.socket)
            for i in range(0, len(good), n):
                self.assertEqual(proof.feed(good[i:i+n]), b'')
            self.assertTrue(proof.confirmed(123))
            self.assertFalse(proof.confirmed(124))
        for data in (good[:-1], good + good, good.replace(b'abcdef', b'other'),
                     good.replace(b'123', b'124', 1), good.replace(b'-1', b'255'),
                     self.start + self.shell + self.master + self.end,
                     self.start + self.end, self.end, b'Exit status -1\r\n'):
            proof = LossProof(self.socket)
            proof.feed(data)
            self.assertFalse(proof.confirmed(123))

    def test_escape_signal_or_ambiguous_evidence_is_manual(self):
        from vp_retry import LossProof

        for extra in (b'debug2: channels.c:channel_handle_rfd():2140 (pid=123): channel 1: filter stops',
                      b'clientloop.c:client_loop():1677 (pid=123): Killed by signal 15.',
                      b'debug1: clientloop.c:client_input_channel_req():2001 (pid=123): channel 1 rtype exit-status reply 0',
                      b'unknown client', b'x' * 32768):
            proof = LossProof(self.socket)
            proof.feed(self.start + extra + b'\r\n' + self.master + self.shell + self.end)
            self.assertFalse(proof.confirmed(123))
        proof = LossProof(self.socket)
        warning = b'WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!\r\n'
        self.assertEqual(proof.feed(warning), warning)
        self.assertFalse(proof.confirmed(123))

    def test_client_errors_survive_a_rejected_proof_without_debug_noise(self):
        from vp_retry import LossProof

        proof = LossProof(self.socket)
        for reason in (b'Killed by signal 15.', b'PTY allocation request failed on channel 1',
                       b'shell request failed on channel 1'):
            line = b'clientloop.c:client_loop():1677 (pid=123): ' + reason + b'\r\n'
            self.assertEqual(proof.feed(line + self.end), reason + b'\r\n')
            self.assertFalse(proof.confirmed(123))


@unittest.skipUnless(sys.platform.startswith('linux'), 'Linux event FIFO')
class WatchTest(unittest.TestCase):
    def setUp(self):
        from vp_retry import LossWatch

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        glib = Mock(IO_IN=1, IO_ERR=8, IO_HUP=16, Error=OSError)
        self.w = LossWatch(str(self.root / 'socket'), Mock(), glib)
        self.addCleanup(self.w.close)

    def test_late_open_cannot_recreate_log_during_cleanup(self):
        original, unlink = self.w.path, os.unlink
        attempts = []

        def late_open(path):
            unlink(path)
            try:
                fd = os.open(original, os.O_CREAT | os.O_WRONLY | os.O_NONBLOCK, 0o600)
            except FileNotFoundError:
                attempts.append('absent')
            else:
                os.close(fd)
                attempts.append('created')

        with patch('vp_retry.os.unlink', late_open):
            self.w.close()
            self.w.close()
        self.assertEqual(attempts, ['absent'])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_transient_read_failure_keeps_draining_without_retry(self):
        w = self.w
        writer = os.open(w.path, os.O_WRONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, writer)
        with patch('vp_retry.os.read', side_effect=OSError('transient')):
            self.assertTrue(w._read(w.fd, 1))
        self.assertEqual(w.proof.step, -1)
        for _ in range(512):
            try:
                os.write(writer, b'x' * 4096)
            except BlockingIOError:
                break
        else:
            self.fail('expected a bounded FIFO')
        self.assertTrue(w._read(w.fd, 1))
        self.assertEqual(os.write(writer, b'x' * 4096), 4096)
        self.assertFalse(w.finish(123))

    def test_permanent_read_failure_releases_writer(self):
        w = self.w
        writer = os.open(w.path, os.O_WRONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, writer)
        with patch('vp_retry.os.read', side_effect=OSError('unreadable')):
            for _ in range(3):
                if not w._read(w.fd, 1):
                    break
        self.assertIsNone(w.fd)
        with self.assertRaises(BrokenPipeError):
            os.write(writer, b'x')
        self.assertFalse(w.finish(123))


class GuardTest(unittest.TestCase):
    def setUp(self):
        gtk = Mock(CTRL=4, ALT=8, SHIFT=1)
        modules = patch.dict(sys.modules, vp_gtk=gtk)
        modules.start()
        self.addCleanup(modules.stop)
        for name in ("vulporyn", "vp_files"):
            sys.modules.pop(name, None)
        import vulporyn

        self.gtk = gtk
        gtk.Gtk.grab_get_current.return_value = None
        p = self.p = vulporyn.Pane.__new__(vulporyn.Pane)
        app = p.app = Mock()
        p.term = Mock()
        p.live = p.ended = p.established = True
        p.retry_bar = Mock()
        p.tmux = False
        p.cancellable = p.pid = p.manual = p.mux = None
        p.retry_epoch = app.ws.lock_epoch = 1
        app.ws.page = app.ws.owner.return_value
        app.ws.page.locked = app.closed = False
        app.transfers.paused = []
        app.jobs = app.file_editor = app.editor = app.manager = app.sessions = app.session_workers = None
        app.search = app.commands = app.spaces = app.compact = app.quick = app.drag = app.diff = None
        self.assertTrue(p.retry_safe())

    def test_reconnect_tooltip_mentions_profile_opt_in(self):
        import vulporyn

        app = self.p.app
        app.ws.page = app.ws.focus = None
        switch = Mock()
        self.gtk.Gtk.CheckMenuItem.new_with_label.side_effect = (
            lambda text: switch if text == "Ручное переподключение SSH" else Mock())
        with patch.object(vulporyn, "menu_for"):
            vulporyn.Desktop.menu(app)
        tooltip = switch.set_tooltip_text.call_args.args[0].lower()
        self.assertIn("автоповтор", tooltip)
        self.assertIn("профил", tooltip)
        self.assertNotIn("автоматических подключений нет", tooltip)

    def test_deadline_rechecks_guard_before_spawn(self):
        p, app = self.p, self.p.app
        p.retry_until = self.gtk.GLib.get_monotonic_time.return_value = 100
        p.retry_valid = Mock(return_value=True)  # Simulate an unchanged disk grant.
        for obj, attr, value in ((p, 'live', False), (p, 'pid', 1), (p, 'ended', False), (p, 'automatic', True),
                                 (p, 'established', False), (p, 'retry_bar', None),
                                 (p, 'mux', True), (p, 'tmux', True), (p, 'manual', True), (app, 'closed', True),
                                 (app, 'file_editor', True), (app, 'diff', True),
                                 (app, 'jobs', [1]), (app.transfers, 'paused', [1]),
                                 (app, 'manager', True), (app.ws.page, 'locked', True), (app.ws, 'lock_epoch', 2),
                                 (app.ws, 'page', None), (app.reconnect_policy.enabled, 'return_value', False)):
            with self.subTest(attr=attr), patch.object(obj, attr, value):
                p.retry_card = Mock()
                p.retry_epoch = 1
                self.assertFalse(p.tick_retry())
                self.assertIsNone(p.retry_card)
                app.replace_ssh.assert_not_called()

    def test_ambiguous_exit_never_arms_timer(self):
        p = self.p
        p.stop_events = Mock()
        for established, status in ((False, 255 << 8), (True, 0), (True, 1 << 8),
                                    (True, 255 << 8), (True, 15), (True, 9)):
            with self.subTest(established=established, status=status):
                p.ended, p.established, p.retry_epoch = False, established, None
                p.exited(p.term, status)
                self.assertIsNone(p.retry_epoch)

    def test_loss_proof_requires_matching_exit_and_prior_login(self):
        p = self.p
        p.stop_events = Mock()
        for established, status, expected in ((True, 255 << 8, 1), (False, 255 << 8, None),
                                              (True, 15, None), (True, 0, None)):
            p.ended, p.established, p.pid = False, established, 123
            watch = p.loss_watch = Mock()
            watch.finish.return_value = True
            p.exited(p.term, status)
            watch.finish.assert_called_once_with(123)
            self.assertIsNone(p.loss_watch)
            self.assertEqual(p.retry_epoch, expected)
