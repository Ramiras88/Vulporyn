"""Exercise the shipping menu, dialog guard and GTK callbacks without a display."""
import importlib.util
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from vp_core import Endpoint, Workspace
from vp_diff import compare


class DiffTests(unittest.TestCase):
    def setUp(self):
        gtk = Mock(CTRL=4, ALT=8, SHIFT=1)
        gtk.pack.side_effect = lambda box, child, *args: child
        gtk.style.side_effect = lambda child, *args: child
        gtk.Gtk.DrawingArea.return_value.get_allocated_width.return_value = 800
        gtk.Gtk.DrawingArea.return_value.get_allocated_height.return_value = 300
        gtk.Gdk.EventMask = SimpleNamespace(BUTTON_PRESS_MASK=1, SCROLL_MASK=2, SMOOTH_SCROLL_MASK=4)
        gtk.Gtk.Label.side_effect = lambda **kwargs: Mock()
        gtk.Gtk.Adjustment.return_value.get_value.return_value = 0
        modules = patch.dict(sys.modules, vp_gtk=gtk)
        modules.start()
        self.addCleanup(modules.stop)
        for name in ('vulporyn', 'vp_files', 'vp_diff_ui'):
            sys.modules.pop(name, None)
        import vp_files
        import vulporyn
        self.files, self.gtk = vp_files, gtk
        self.app = app = vulporyn.Desktop.__new__(vulporyn.Desktop)
        app.ws, app.window, app.restyle, app.lower = Workspace(), Mock(), Mock(), Mock()
        app.closed = False
        app.manager = app.editor = app.search = app.sessions = app.spaces = None
        app.compact = app.quick = app.note = app.file_editor = app.tab_gesture = None
        app.jobs = []
        app._transfers = Mock(pending=app.jobs)
        app.overlay = Mock()
        app.overlay.get_allocated_height.return_value = 580
        self.pins = {'/mux1': (1, 2, 3), '/mux2': (1, 3, 5)}
        self.other, self.source = [self.pane(vulporyn.Pane, n) for n in (2, 1)]
        self.panel = panel = vp_files.FilePanel.__new__(vp_files.FilePanel)
        panel.app, panel.pane, self.source.panel = app, self.source, panel
        panel.path, panel.loading, panel.rows = '/app', False, [('app.ini', False, 32)]
        panel.address = Mock()
        panel.address.get_text.return_value = panel.path
        panel.listed_pin = '/mux1', self.pins['/mux1']
        panel.cursor = Mock()
        panel.follow_timer = panel.cancel = None
        panel.box = Mock()
        identity = patch('vp_sessions.identity', side_effect=self.pins.__getitem__)
        identity.start()
        self.addCleanup(identity.stop)

    def pane(self, cls, n):
        pane = cls.__new__(cls)
        pane.app, pane.live, pane.pid, pane.ended = self.app, True, 20+n, False
        pane.term, pane.mux, pane.manual = Mock(), None, None
        pane.endpoint = Endpoint.parse('lab' + str(n))
        pane.socket = '/mux' + str(n)
        pane.remote = pane.endpoint.commands(pane.socket)[1]
        pane.ready = lambda: True
        self.app.ws.add(pane)
        return pane

    def popup(self):
        tree = Mock()
        tree.get_path_at_pos.return_value = (Mock(),)
        tree.get_path_at_pos.return_value[0].get_indices.return_value = [0]
        event = Mock(button=3, x=1, y=1, type=self.gtk.Gdk.EventType.BUTTON_PRESS)
        self.assertTrue(self.panel.edit_popup(tree, event))
        item = self.gtk.Gtk.MenuItem.new_with_label
        item.assert_called_with('Сравнить с…')
        return item.return_value.connect.call_args.args[1]

    def test_f7_on_sftp_file_uses_same_guarded_picker(self):
        self.panel.index = lambda: 0
        with patch('vp_diff_ui.choose') as choose:
            self.assertFalse(self.panel.key('F7', False, True, False))
            choose.assert_not_called()
            self.assertTrue(self.panel.key('F7', False, False, False))
            choose.assert_called_once_with(self.panel, 0, self.panel.edit_target(0), self.app.ws.lock_epoch)

    def test_portable_primary_f7_and_replacement_during_picker(self):
        from vp_core import SSHProfile
        from vp_portable import ssh_commands
        import vp_diff_ui as ui

        self.app.portable = object()
        pane = self.source
        pane.endpoint = SSHProfile(Endpoint.parse('lab@host:2222'))
        pane.remote = ssh_commands(pane.endpoint, pane.socket)[1]
        route = ui.capture(pane)
        self.assertIsNotNone(route)
        self.assertEqual(route.argv, tuple(pane.remote))
        for option in ('IdentityAgent=none', 'UserKnownHostsFile=/known_hosts',
                       'StrictHostKeyChecking=yes', 'ProxyCommand=/bin/false'):
            self.assertIn(option, route.argv)
        self.panel.index = lambda: 0
        with patch.object(ui, 'ask', return_value=(None, '/local')) as ask, \
             patch.object(ui, 'worker') as worker:
            self.assertTrue(self.panel.key('F7', False, False, False))
            ask.assert_called_once_with(self.app, route, '/app/app.ini')
            worker.assert_called_once()
            assert self.app.diff is not None
            self.app.diff.close(False)
        pane.panel = self.panel

        def replace_socket(*_):
            self.pins[pane.socket] = (1, 2, 4)
            return None, '/local'
        with patch.object(ui, 'ask', side_effect=replace_socket) as ask, \
             patch.object(ui, 'worker') as worker, patch.object(ui, 'notice') as notice:
            self.assertTrue(self.panel.key('F7', False, False, False))
            ask.assert_called_once()
            worker.assert_not_called()
            notice.assert_called_once()

    def test_portable_isolation_mismatch_and_pinned_secondary(self):
        from vp_portable import ssh_commands
        import vp_diff_ui as ui

        self.app.portable = object()
        pane = self.source
        self.assertIsNone(ui.capture(pane))  # ordinary argv on a portable primary
        pane.remote = ssh_commands(Endpoint.parse('wrong'), pane.socket)[1]
        self.assertIsNone(ui.capture(pane))
        pane.remote = pane.endpoint.commands(pane.socket)[1]
        pane.mux = self.panel.listed_pin
        self.assertEqual(ui.capture(pane).argv, tuple(pane.remote))
        self.app.ws.owner(self.other).locked = True
        self.other.foreground = lambda: (pane.socket, pane.endpoint)
        self.assertIsNone(ui.capture(pane))
        self.app.ws.owner(self.other).locked = False
        self.pins[pane.socket] = (1, 2, 4)
        self.assertIsNone(ui.capture(pane))

    def test_menu_rechecks_both_pins_after_dialog_and_lock(self):
        activate = self.popup()
        import vp_diff_ui as ui
        with patch.object(ui, 'ask') as ask, patch.object(ui, 'DiffPanel') as start, patch.object(ui, 'notice'):
            def changed(*_):
                route = ui.capture(self.other)
                self.pins['/mux2'] = (1, 3, 6)
                return route, '/new'
            ask.side_effect = changed
            activate(None)
            ask.assert_called_once()
            start.assert_not_called()
            self.app.set_locked(self.app.ws.page, True)
            self.app.set_locked(self.app.ws.page, False)
            activate(None)
            ask.assert_called_once()
            start.assert_not_called()

    def test_routes_include_live_manual_and_exclude_closed_borrowed_or_locked(self):
        self.assertIsNotNone(importlib.util.find_spec('vp_diff_ui'))
        import vp_diff_ui as ui
        manual = self.other
        endpoint = manual.endpoint
        manual.remote = manual.endpoint = manual.socket = None
        manual.foreground = lambda: ('/mux2', endpoint)
        route = ui.capture(manual)
        self.assertIn('ProxyCommand=/bin/false', route.argv)
        self.assertIsNone(manual.socket)
        self.assertEqual(route.pin, ('/mux2', self.pins['/mux2']))
        self.source.mux = ('/mux1', (9, 9, 9))
        self.assertIsNone(ui.capture(self.source))
        self.source.mux = None
        manual.foreground = lambda: ('/mux1', endpoint)
        self.app.ws.owner(manual).locked = True
        self.assertIsNone(ui.capture(self.source))
        manual.ended = True
        self.assertIsNone(ui.capture(manual))

    def test_async_panel_navigation_cancel_and_late_reply(self):
        activate = self.popup()
        import vp_diff_ui as ui
        with patch.object(ui, 'ask', return_value=(ui.capture(self.other), '/new')), \
             patch.object(ui, 'worker') as worker:
            activate(None)
        self.assertIsNone(self.source.panel)
        diff = self.app.diff
        self.assertIsNotNone(diff)
        run, finish = worker.call_args.args
        with patch.object(ui, 'read_pair') as read:
            run()
            a, b, cancel = read.call_args.args
            self.assertEqual((a.socket, a.name, b.socket, b.name), ('/mux1', '/app/app.ini', '/mux2', '/new'))
            self.assertIs(cancel, diff.cancel)
        result = compare(b'a\nx\nb\n', b'c\nx\nd\n')
        finish(result, '')
        self.assertFalse(diff.view.split)
        def key(name, mask=0):
            self.gtk.shortcut_key.return_value = name
            self.assertTrue(self.app.key(self.app.window, SimpleNamespace(state=mask)))
        key('F7')
        self.assertEqual(diff.view.current, 1)
        diff.switch(True)
        self.assertEqual(diff.view.current, 1)
        key('F7', 1)
        self.assertEqual(diff.view.current, 0)
        key('Escape')
        self.assertIsNone(self.app.diff)
        self.assertTrue(cancel.is_set())
        finish(result, '')
        self.assertIsNone(diff.view)
        self.source.term.feed_child.assert_not_called()

    def test_draw_only_viewport_and_escape_untrusted_text(self):
        self.assertIsNotNone(importlib.util.find_spec('vp_diff_ui'))
        import vp_diff_ui as ui
        with patch.object(ui, 'ask', return_value=(None, '/local')), patch.object(ui, 'worker') as worker:
            self.popup()(None)
        context = b'unchanged\n' * 8000
        worker.call_args.args[1](compare(b'<old>&\n' + context, b'<new>&\n' + context), '')
        panel = self.app.diff
        panel.switch(True)
        cr, layout = Mock(), panel.area.create_pango_layout.return_value
        layout.get_pixel_size.return_value = (64, 18)
        with patch.object(ui, 'show_layout') as paint:
            panel.draw(panel.area, cr)
            self.assertTrue(4 <= paint.call_count < 100)
        self.assertIn('<old>&', [c.args[0] for c in layout.set_text.call_args_list])
        layout.set_markup.assert_not_called()
        self.assertTrue(self.gtk.Pango.attr_background_new.called)

    def test_binary_outcome_and_equal_are_explicit_without_text_controls(self):
        import vp_diff_ui as ui
        cases = [(b'\0a', b'\0a', 'Двоичные файлы совпадают'),
                 (b'\0a', b'\0b', 'Двоичные файлы различаются'),
                 (b'ok', b'ok', 'Файлы совпадают')]
        for left, right, message in cases:
            self.source.panel = self.panel
            with patch.object(ui, 'ask', return_value=(None, '/local')), patch.object(ui, 'worker') as worker:
                self.popup()(None)
            panel = self.app.diff
            worker.call_args.args[1](compare(left, right), '')
            self.assertIsNone(panel.view)
            self.assertIn(message, panel.message.set_text.call_args.args[0])
            panel.b.set_visible.assert_called_with(False)
            panel.close()

    def test_timeout_and_shutdown_do_not_wait_for_local_storage(self):
        import vp_diff_ui as ui
        with patch.object(ui, 'ask', return_value=(None, '/local')), \
             patch.object(self.files.threading, 'Thread') as thread, patch.object(ui, 'notice'):
            self.popup()(None)
            panel = self.app.diff
            self.assertTrue(thread.call_args.kwargs['daemon'])
            panel.deadline = 0
            self.assertFalse(panel.check())
            self.assertIsNone(self.app.diff)
            self.assertTrue(panel.cancel.is_set())
            self.files.worker(Mock(), Mock())
            self.assertFalse(thread.call_args.kwargs['daemon'])

    def test_terminal_exit_cancels_before_idle_cleanup(self):
        import vp_diff_ui as ui
        with patch.object(ui, 'ask', return_value=(ui.capture(self.other), '/other')), patch.object(ui, 'worker'):
            self.popup()(None)
        panel = self.app.diff
        self.other.master_watch = None
        self.other.stop_events = Mock()
        self.other.exited(self.other.term, 0)
        self.assertTrue(panel.cancel.is_set())
        self.assertIsNone(self.app.diff)

    def test_lock_or_master_replacement_cancels_pending_read(self):
        activate = self.popup()
        import vp_diff_ui as ui
        with patch.object(ui, 'ask', return_value=(None, '/local')), patch.object(ui, 'worker') as worker:
            activate(None)
            diff = self.app.diff
            self.app.set_locked(self.app.ws.page, True)
            self.assertTrue(diff.cancel.is_set())
            self.app.set_locked(self.app.ws.page, False)
            self.source.panel = self.panel
            self.popup()(None)
            diff = self.app.diff
            self.pins['/mux1'] = (1, 2, 4)
            worker.call_args.args[1](compare(b'a', b'b'), '')
            self.assertTrue(diff.cancel.is_set())
            self.assertIsNone(diff.view)
            self.assertIsNone(self.app.diff)
