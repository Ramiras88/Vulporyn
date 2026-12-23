"""Desktop dispatch without reading a login, starting a PTY or opening a display."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'linux/desktop'))


class Desktop(unittest.TestCase):
    def setUp(self):
        fake = Mock(CTRL=4, ALT=8, SHIFT=1)
        modules = patch.dict(sys.modules, vp_gtk=fake)
        modules.start()
        self.addCleanup(modules.stop)
        import vulporyn
        self.ui = vulporyn

    def test_graphical_entry(self):
        ui = self.ui
        with patch.object(sys, 'platform', 'darwin'), patch.object(sys, 'argv', ['Vulporyn']), \
                patch.object(ui, 'Desktop') as app, patch.object(ui, 'run_desktop') as run:
            ui.main()
            run.assert_called_once_with(app.return_value)

    def test_startup_defers_network_on_mac(self):
        ui = self.ui
        import tempfile
        with tempfile.TemporaryDirectory() as work, patch.object(sys, 'platform', 'darwin'), \
                patch.object(ui, 'profile_file', return_value=Path(work)/'hosts'), \
                patch.object(ui.Desktop, 'new'), patch.object(ui.Desktop, 'activate'), \
                patch.object(ui.Desktop, 'open_updates') as panel, \
                patch.object(ui.Desktop, 'schedule_updates') as schedule:
            app = ui.Desktop()
            schedule.assert_called_once_with(True)
            self.assertFalse(app.deferred_updates())
            panel.assert_not_called()

    def test_local_zsh_launch(self):
        import tempfile
        ui = self.ui
        pane = Mock(live=True, ended=False, endpoint=None, mux=None, automatic=False,
                    program='/bin/zsh', event_fd=None, start='/')
        with tempfile.TemporaryDirectory() as work, patch.object(sys, 'platform', 'darwin'), \
                patch('vp_manual.zsh_settings', return_value=['ZDOTDIR=/fixture']) as setup:
            pane.app.runtime.return_value = work
            ui.Pane.spawn(pane)
            setup.assert_called_once_with(pane)
            self.assertIn('ZDOTDIR=/fixture', pane.term.spawn_async.call_args.args[3])

    def test_monitor_requires_original_login_and_live_tty(self):
        import vp_monitor
        ui = self.ui
        pane = Mock(live=True, ended=False, established=False, catalog_saved=True, manual=None,
                    mux=None, tmux=False, automatic=False, socket='control', pid=70)
        pane.app.closed = False
        pane.app.ws.owner.return_value.locked = False
        pane.app.ws.pages = []
        pane.foreground.return_value = ('control', pane.endpoint)
        pane.term.get_pty.return_value.get_fd.return_value = 41
        master = vp_monitor._DarwinMaster(('control', (1, 2, 3), 70), pane.endpoint)
        pane.monitor_interactive = ui.Pane.monitor_interactive
        tty = Mock(ICANON=1, ECHO=2, ISIG=4, error=OSError)
        tty.tcgetattr.return_value = [0]*4
        with patch.object(sys, 'platform', 'darwin'), patch.dict(sys.modules, termios=tty), \
                patch('os.tcgetpgrp', create=True, return_value=70), \
                patch('vp_sessions.identity', return_value=(1, 2, 3)), \
                patch('vp_monitor.register_darwin', return_value=master) as register:
            self.assertIsNone(ui.Pane.monitor_route(pane))
            ui.Pane.observe_master(pane)
            self.assertIs(pane.monitor_session, master)
            self.assertEqual(ui.Pane.monitor_route(pane), (*master.route, 70, 41, pane.endpoint))
            tty.tcgetattr.return_value[-1] = tty.ECHO
            self.assertIsNone(ui.Pane.monitor_route(pane))
            tty.tcgetattr.return_value[-1] = 0
            register.return_value = None
            self.assertIsNone(ui.Pane.monitor_route(pane))

    def test_hints_menu_matches_platform(self):
        ui = self.ui
        app = ui.Desktop.__new__(ui.Desktop)
        app.ws, app.keys, app.suggestions = Mock(page=None), Mock(), False
        for platform, label in [('darwin', 'Zsh:'), ('linux', 'Bash:')]:
            with patch.object(sys, 'platform', platform), patch.object(ui.Gtk, 'CheckMenuItem') as items:
                app.hints_menu(lambda fn: fn)
                self.assertTrue(app.keys.hint.call_args.args[0].startswith(label))
                options = [call.args[0] for call in items.new_with_label.call_args_list]
                self.assertEqual('История сервера' in options, platform == 'linux')

    def test_shell(self):
        with patch.dict(os.environ, {'SHELL': 'relative'}), patch('os.path.isabs', side_effect=lambda s: s.startswith('/')), \
                patch('os.path.isfile', return_value=True), patch('os.access', return_value=True):
            with patch.object(sys, 'platform', 'darwin'):
                self.assertEqual(self.ui.shell(), '/bin/zsh')
            with patch.object(sys, 'platform', 'linux'):
                self.assertEqual(self.ui.shell(), '/bin/bash')

    def test_mac_shortcuts(self):
        import vp_darwin
        for key, command in [('t', 'new'), ('ц', 'close_tab'), ('C', 'copy'), ('v', 'paste'), ('d', 'horizontal')]:
            self.assertEqual(vp_darwin.shortcut(key, False), command)
        self.assertEqual(vp_darwin.shortcut('D', True), 'vertical')
        self.assertIsNone(vp_darwin.shortcut('q', False))


if __name__ == '__main__':
    unittest.main()
