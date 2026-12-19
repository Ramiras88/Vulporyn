"""Local completion events: no terminal text or desktop required."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import vp_manual


class CommandTests(unittest.TestCase):
    def test_exact_threshold_and_single_pair(self):
        events = vp_manual.CommandEvents()
        self.assertEqual(events.feed(b'E 20.000000 0\nS 30.000001\nE 40.000000 1\n'), [])
        self.assertEqual(events.feed(b'S 41.000123\nE 51.'), [])
        self.assertEqual(events.feed(b'000123 0\nE 52.000123 0\n'), [(51000123, 0)])
        self.assertEqual(events.feed(b'S 100,500000\nE 111,000000 23\n'), [(111000000, 23)])

    def test_loss_invalid_data_ssh_and_restart(self):
        for line in (b'X', b'E 45.000000 255', b'E 45.000000 256', b'E 45.000000',
                     b'S 42.000000', b'E 10.000000 0', b'?' * 8000):
            events = vp_manual.CommandEvents()
            self.assertFalse(events.feed(b'S 20.000000\n' + line))
            self.assertFalse(events.feed(b'\nE 50.000000 0\n'))

    def test_shell_scope(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, VULPORYN_MANUAL_SSH='0'):
            self.assertEqual(vp_manual.shell_args('/bin/sh', home), ['/bin/sh'])
            self.assertEqual(vp_manual.shell_args('/bin/bash', home), ['/bin/bash'])
            args = vp_manual.shell_args('/bin/bash', home, events=True)
            rc = Path(args[2]).read_text('utf8')
            self.assertNotIn('function ssh', rc)
            self.assertIn('PROMPT_COMMAND', rc)
            self.assertNotIn('BASH_COMMAND', rc)
            self.assertNotIn('history', rc)

    @unittest.skipUnless(sys.platform == 'linux', 'Linux Bash only')
    def test_prompt_status_and_order_private_fifo(self):
        for previous in ('unset PROMPT_COMMAND', 'PROMPT_COMMAND=first', 'PROMPT_COMMAND=(first second)'):
            with tempfile.TemporaryDirectory() as home:
                root = Path(home)
                rc = root / '.bashrc'
                rc.write_text("PS0='before:'\nPS1='prompt=$?>'\nfirst(){ echo first=$? pipes=${PIPESTATUS[*]}; }\n"
                              "second(){ echo second; }\n" + previous + '\n')
                original = rc.read_bytes()
                fifo = root / 'events'
                os.mkfifo(fifo, 0o600)
                fd = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
                try:
                    args = vp_manual.shell_args('/bin/bash', root, events=True)
                    commands = b'false\necho status=$?\nfalse | true\necho pipe=${PIPESTATUS[*]}\nexit\n'
                    def session(argv):
                        return subprocess.run([*argv, '-i'], input=commands, capture_output=True,
                                              timeout=5, cwd=home, env=dict(HOME=home,
                                              PATH='/usr/bin:/bin', HISTFILE='/dev/null'))

                    baseline = session(['/bin/bash', '--rcfile', str(rc)])
                    result = session(args)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    if 'first' in previous:
                        self.assertIn(b'first=1 ', result.stdout)
                    self.assertIn(b'status=1', result.stdout)
                    self.assertIn(b'prompt=1>', result.stderr)
                    self.assertEqual(result.stderr.count(b'before:'), 5, result.stderr)
                    self.assertEqual(result.stdout, baseline.stdout)
                    if previous == 'unset PROMPT_COMMAND':
                        self.assertIn(b'pipe=1 0', result.stdout)
                    self.assertEqual(original, rc.read_bytes())
                    data = os.read(fd, 4096)
                    self.assertRegex(data, rb'S [0-9.]+\nE [0-9.]+ 1\nS [0-9.]+\nE [0-9.]+ 0\n')
                    self.assertNotIn(b'false', data)
                finally:
                    os.close(fd)


class NoticeTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import Mock
        from vp_core import Workspace

        adapter = Mock(CTRL=4, ALT=8, SHIFT=1)
        modules = patch.dict(sys.modules, vp_gtk=adapter)
        modules.start()
        self.addCleanup(modules.stop)
        for name in ('vulporyn', 'vp_files'):
            sys.modules.pop(name, None)
        import vulporyn

        self.ui = vulporyn
        app = self.app = vulporyn.Desktop.__new__(vulporyn.Desktop)
        app.ws, app.closed = Workspace(), False
        app.stack, app.overlay, app.restyle = Mock(), Mock(), Mock()
        app.editor = app.manager = app.spaces = app.sessions = app.search = None
        self.a, self.b, self.c = [Mock(live=True, ended=False, endpoint=None, panel=None,
                                      manual=None, pid=1) for _ in range(3)]
        self.page = app.ws.add(self.a)
        self.page.panes.append(self.b)
        self.page.locked = True
        self.other = app.ws.add(self.c)
        app.boxes = app.buttons = {self.page: Mock(), self.other: Mock()}
        adapter.GLib.timeout_add.side_effect = range(40, 100).__iter__()
        adapter.Gtk.Box.side_effect = lambda **kwargs: Mock()

    def test_inactive_split_reorder_visit_and_lock(self):
        app = self.app
        app.command_done(self.b, 50, 0)
        self.assertIs(app.ws.focus, self.c)
        self.assertIs(app.toast.pane, self.b)
        self.assertEqual(self.page.result, (self.b, 0))
        app.ws.reorder(self.page, self.other)
        app.visit_command(app.toast)
        self.assertIs(app.ws.focus, self.b)
        self.assertTrue(self.page.locked)
        self.b.term.set_input_enabled.assert_not_called()
        self.assertIsNone(self.page.result)
        self.assertIsNone(app.toast)

    def test_stale_timeout_dismiss_and_target(self):
        app = self.app
        app.command_done(self.a, 50, 0)
        old = app.toast
        callback, *args = self.ui.GLib.timeout_add.call_args.args[1:]
        app.command_done(self.b, 52, 1)
        self.ui.GLib.source_remove.assert_called_once_with(40)
        callback(*args)
        app.visit_command(old)
        self.assertIs(app.toast.pane, self.b)
        self.assertIs(app.ws.focus, self.c)
        app.hide_command(app.toast)
        self.assertIsNone(app.toast)
        self.assertEqual(self.page.result, (self.b, 1))
        app.command_done(self.a, 53, 0)
        app.ws.remove(self.a)
        app.visit_command(app.toast)
        self.assertIs(app.ws.focus, self.c)
        self.assertIsNone(app.toast)

    def test_ignore_active_visited_remote_exited_and_closed(self):
        app = self.app
        app.command_done(self.c, 30, 0)
        self.page.inactive_since = 50
        app.command_done(self.a, 49, 0)
        self.a.ended = True
        self.b.endpoint = object()
        app.command_done(self.a, 51, 0)
        app.command_done(self.b, 51, 0)
        self.b.endpoint, app.closed = None, True
        app.command_done(self.b, 52, 1)
        self.assertIsNone(app.toast)
        self.ui.GLib.timeout_add.assert_not_called()

    def test_pipe_read_and_shutdown(self):
        from unittest.mock import Mock

        p = self.ui.Pane.__new__(self.ui.Pane)
        p.app, p.live, p.ended = Mock(closed=False), True, False
        p.events = vp_manual.CommandEvents()
        p.event_fd, p.event_watch, p.ssh_check = 43, 45, None
        p.control_dir = Path('mock')
        # A wall-clock jump or a stalled loop (no chance to exclude direct SSH)
        # must not turn a single batch into a confirmed ten-second command.
        with patch.object(os, 'read', side_effect=[b'S 30.000000\nE 40.000000 2\n',
                                                 b'S 50.000000\n', b'E 60.000000 2\n']):
            self.assertTrue(p.read_events(43, 1))
            p.app.command_done.assert_not_called()
            self.ui.GLib.get_monotonic_time.return_value = 10_000_000
            self.assertTrue(p.read_events(43, 1))
            self.ui.GLib.get_monotonic_time.return_value = 20_000_000
            self.assertTrue(p.read_events(43, 1))
            p.app.command_done.assert_called_once_with(p, 60000000, 2)
            self.ui.GLib.source_remove.assert_called_once_with(40)
            self.ui.GLib.source_remove.reset_mock()
        with patch.object(os, 'close') as close, patch.object(os, 'unlink'):
            p.stop_events()
            p.stop_events()
            close.assert_called_once_with(43)
            self.ui.GLib.source_remove.assert_called_once_with(45)

    def test_exit_detaches_reader_before_idle_drop(self):
        from unittest.mock import Mock

        p = self.ui.Pane.__new__(self.ui.Pane)
        p.app, p.live, p.ended, p.event_watch = Mock(), True, False, 12
        p.exited(None, 0)
        self.assertIsNone(p.event_watch)
        self.ui.GLib.source_remove.assert_called_once_with(12)
