"""Read-only tab policy. Use real Desktop / Pane / Transfers handlers without GTK."""

import os
import sys
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

from vp_core import Workspace


class LockTests(unittest.TestCase):
    def test_edit_menu_from_before_lock_cycle_is_invalid(self):
        panel = self.files.FilePanel.__new__(self.files.FilePanel)
        panel.app, panel.pane = self.app, self.b
        panel.edit_target = Mock(return_value=('pin', '/src/file'))
        panel.cursor, panel.edit_file = Mock(), Mock()
        tree = Mock()
        tree.get_path_at_pos.return_value = (Mock(),)
        tree.get_path_at_pos.return_value[0].get_indices.return_value = [0]
        event = Mock(button=3, x=1, y=1, type=self.ui.Gdk.EventType.BUTTON_PRESS)
        self.assertTrue(panel.edit_popup(tree, event))
        callback = self.ui.Gtk.MenuItem.return_value.connect.call_args.args[1]
        self.app.set_locked(self.page, True)
        self.app.set_locked(self.page, False)
        callback(None)
        panel.edit_file.assert_not_called()

    def test_cancelled_session_worker_must_finish_before_lock(self):
        from vp_sessions_ui import SessionPanel

        panel = SessionPanel.__new__(SessionPanel)
        panel.app, panel.origin = self.app, self.b
        panel.busy, panel.cancel = False, Mock()
        panel.cancel.is_set.return_value = False
        panel.valid, panel.render = lambda: True, Mock()
        panel.mux = ('master', (1, 2, 3))
        self.app.sessions = panel
        with patch('vp_sessions_ui.threading.Thread') as thread, patch('vp_sessions_ui.request'), \
                patch('vp_sessions_ui.GLib.idle_add') as idle:
            panel.start('create')
            panel.cancel.is_set.return_value = True
            self.app.sessions = None
            self.app.set_locked(self.page, True)
            self.assertFalse(self.page.locked)
            thread.call_args.kwargs['target']()
            fn, *args = idle.call_args.args
            fn(*args)
        self.app.set_locked(self.page, True)
        self.assertTrue(self.page.locked)

    def test_locked_tab_refuses_stale_unlock_menu(self):
        app = self.app
        app.keys = app.reconnect_policy = Mock()
        app.chevron, app.tab_menu, app.themes_menu = Mock(), Mock(), Mock()
        app.transfers.show = Mock()
        app.set_locked(self.page, True)
        with patch.object(self.ui, 'menu_for') as menu:
            app.menu()
        old_unlock = dict(menu.call_args.args[0])['Снять блокировку']
        app.set_locked(self.page, False)
        app.set_locked(self.page, True)
        old_unlock()
        self.assertTrue(self.page.locked)

    def test_locked_tab_cannot_arm_while_session_or_ssh_start_is_pending(self):
        self.app.sessions = Mock()
        self.app.set_locked(self.page, True)
        self.assertFalse(self.page.locked)
        self.app.sessions = None
        self.b.pid = None
        self.app.set_locked(self.page, True)
        self.assertFalse(self.page.locked)

    def test_locked_session_actions_cannot_restart_or_modify_split(self):
        app, p = self.app, self.b
        p.endpoint, p.socket = Mock(), 'master'
        app.reconnect_policy = Mock()
        p.lost_target = Mock()
        p.foreground = lambda: (None, None)
        app.new, app.select, app.activate = Mock(), Mock(), Mock()
        p.cwd, p.program = lambda: '/', 'sh'
        app.set_locked(self.page, True)
        with patch.object(self.ui, 'alert', return_value=False) as prompt:
            self.assertFalse(app.can_retry(p, True))
            app.retry_ssh(p, active=True)
            p.rejoin(p.lost_target)
            app.open_sessions(p, p.socket, True)
            app.run('clone')
            app.run('vertical')
            app.close_one(p)
            prompt.assert_not_called()
        self.assertEqual(self.page.axis, 'horizontal')
        app.new.assert_not_called()
        self.assertIsNone(app.sessions)

    def interrupted(self):
        app, p = self.app, self.b
        p.endpoint, p.box, p.mux = Mock(label='lab'), Mock(), None
        p.ended, p.pid = True, None
        self.policy = app.reconnect_policy = Mock()
        self.drop = self.stack.enter_context(patch.object(app, 'drop'))
        self.policy.enabled.return_value = True
        with patch.object(self.ui, 'button') as button:
            p.finish_exit(255 << 8)
        return next(c.args[1] for c in button.call_args_list if c.args[0] == '×')

    def test_retry_bar_close_requires_unlock(self):
        close = self.interrupted()
        self.app.set_locked(self.page, True)
        close()
        self.drop.assert_not_called()
        self.app.set_locked(self.page, False)
        self.drop.assert_not_called()
        close()
        self.drop.assert_called_once_with(self.b)

    def test_disable_retry_keeps_locked_split_but_clears_retry_actions(self):
        self.interrupted()
        app, p = self.app, self.b
        bar = p.retry_bar
        self.other.retry_bar = Mock()
        self.other.ended, self.other.pid = True, None
        app.set_locked(self.page, True)
        app.ws.page = self.second
        self.policy.enabled.return_value = False
        switch = Mock()
        switch.get_active.return_value = False
        app.toggle_reconnect(switch)
        self.drop.assert_called_once_with(self.other)
        bar.destroy.assert_called_once_with()
        self.assertIsNone(p.retry_bar)
        self.assertIsNone(p.retry_button)
        self.assertIsNone(p.candidate)
        self.assertIsNone(p.lost_target)
        app.set_locked(self.page, False)
        p.term.set_input_enabled.assert_called_with(False)
        self.policy.enabled.return_value = True
        self.assertFalse(app.can_retry(p, False))
        self.drop.assert_called_once_with(self.other)
        app.close_panes([p])
        self.drop.assert_called_with(p)

    def test_retry_disabled_between_locked_interruption_and_idle_cleanup(self):
        app, p = self.app, self.b
        app.drop, app.reconnect_policy = Mock(), Mock()
        p.endpoint, p.mux, p.socket, p.remote = Mock(), ('master', (1, 2, 3)), 'master', ['ssh']
        app.set_locked(self.page, True)
        p.ended, p.pid = True, None
        app.reconnect_policy.enabled.return_value = False
        p.finish_exit(255 << 8)
        app.drop.assert_not_called()
        self.assertIsNone(p.socket)
        self.assertIsNone(p.remote)
        self.assertIsNone(p.retry_bar)

    def test_reconnect_confirmation_expires_on_lock_cycle(self):
        app, p = self.app, self.b
        p.endpoint = Mock(label='lab')
        app.reconnect_policy, app.activate = Mock(), Mock()

        def confirm(*_):
            app.set_locked(self.page, True)
            app.set_locked(self.page, False)
            return True

        with patch.object(self.ui, 'alert', side_effect=confirm), patch.object(os, 'access', return_value=False) as check:
            app.retry_ssh(p, active=True)
            check.assert_not_called()

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(sys.modules, vp_gtk=Mock(CTRL=4, ALT=8, SHIFT=1)))
        for name in ('vulporyn', 'vp_files', 'vp_sessions_ui'):
            sys.modules.pop(name, None)
        import vulporyn
        import vp_files

        self.ui, self.files = vulporyn, vp_files
        self.notice = self.stack.enter_context(patch.object(vp_files, 'notice'))
        self.stack.enter_context(patch.object(vulporyn, 'notice', self.notice))
        self.app = app = vulporyn.Desktop.__new__(vulporyn.Desktop)
        app.ws, app.window, app.restyle = Workspace(), Mock(), Mock()
        app.closed = False
        app.compact = None
        app.quick = app.note = app.drag = app.clip = app.sessions = app.file_editor = None
        app.manager = app.editor = app.spaces = None
        app.transfers = queue = vp_files.Transfers.__new__(vp_files.Transfers)
        queue.app, queue.pending, queue.paused, queue.dispatch = app, [], [], Mock()
        self.a, self.b, self.other = [self.pane() for _ in range(3)]
        self.second = app.ws.add(self.other)
        self.page = app.ws.add(self.a)
        app.ws.split('horizontal', lambda: self.b)

    def pane(self):
        p = self.ui.Pane.__new__(self.ui.Pane)
        p.app, p.pid, p.term, p.live, p.ended = self.app, 11, Mock(), True, False
        p.title = 'shell'
        p.lost_bar = p.retry_bar = p.retry_button = None
        p.endpoint = p.manual = p.remote = p.socket = p.panel = None
        p.foreground, p.ready = lambda: (p.socket, p.endpoint), lambda: True
        return p

    def test_paste_cancelled_even_if_unlocked_during_confirmation(self):
        self.stack.enter_context(patch.object(os, 'tcgetpgrp', return_value=11, create=True))
        self.ui.Gtk.Clipboard.get.return_value.wait_for_text.return_value = 'one\ntwo'

        def confirm(*_):
            self.app.set_locked(self.page, True)
            self.app.set_locked(self.page, False)
            return True

        alert = self.stack.enter_context(patch.object(self.ui, 'alert', side_effect=confirm))
        self.b.paste()
        alert.assert_called_once()
        self.b.term.paste_text.assert_not_called()
        self.b.term.feed_child.assert_not_called()
        self.b.term.set_input_enabled.assert_called_with(True)
        self.other.term.set_input_enabled.assert_not_called()

    def test_refuse_lock_until_both_sides_idle(self):
        app = self.app
        for source, target in ((self.a, self.other), (self.other, self.b)):
            job = self.files.Job(source, '/src', ('a',), target, '/dst')
            app.jobs.append(job)
            for job.t0 in (0, 3):
                app.set_locked(self.page, True)
                self.assertFalse(self.page.locked)
            app.jobs.remove(job)
        app.file_editor = Mock(pane=self.a)
        app.set_locked(self.page, True)
        self.assertFalse(self.page.locked)
        app.file_editor = None
        self.b.ended = True
        app.set_locked(self.page, True)
        self.assertTrue(self.page.locked)
        app.set_locked(self.page, False)
        self.b.term.set_input_enabled.assert_called_with(False)
        self.assertTrue(self.notice.called)

    def test_submit_checks_each_owner_and_shared_master_not_only_focus(self):
        app = self.app
        self.a.socket = 'master'
        app.set_locked(self.page, True)
        app.ws.page = self.second
        with patch.object(self.files, 'alert', return_value=True) as confirm:
            for source, target in ((self.a, self.other), (self.other, self.b), (None, self.a)):
                app.transfers.submit(source, '/src', ('a',), target, '/dst')
            self.other.socket = 'master'
            app.transfers.submit(None, '/src', ('a',), self.other, '/dst')
            self.other.socket = 'independent'
            app.ws.page = self.page
            app.transfers.submit(None, '/src', ('a',), None, '/dst')
            confirm.assert_not_called()
            self.assertFalse(app.jobs)
            app.ws.page = self.second
            app.transfers.submit(None, '/src', ('a',), self.other, '/dst')
            self.assertEqual(len(app.jobs), 1)

    def test_manual_master_lock_checks_live_socket_without_binding_files(self):
        from vp_manual import retry_target

        app, original, borrowed = self.app, self.b, self.other
        target = retry_target(['lab-one'])
        original.foreground = lambda: ('manual-master', target)
        borrowed.endpoint, borrowed.socket = target, 'manual-master'
        borrowed.mux = (borrowed.socket, (1, 2, 3))
        app.set_locked(self.page, True)
        app.ws.page = self.second
        panel = self.files.FilePanel.__new__(self.files.FilePanel)
        panel.app, panel.pane, panel.edit_target = app, borrowed, Mock(return_value=None)
        with patch.object(self.files, 'alert', return_value=True) as confirm:
            app.transfers.submit(None, '/src', ('a',), borrowed, '/dst')
            app.transfers.submit(borrowed, '/src', ('a',), None, '/dst')
            panel.edit_file(0)
            confirm.assert_not_called()
            panel.edit_target.assert_not_called()
        self.assertFalse(app.jobs)
        self.assertEqual((original.socket, original.manual, original.remote), (None, None, None))
        app.set_locked(self.page, False)
        app.set_locked(self.second, True)
        app.ws.page = self.page
        self.assertTrue(self.files.blocked(app, original))
        # Same alias, different master: a stale file-panel cache must not bind it.
        original.socket = borrowed.socket
        original.foreground = lambda: ('replacement', target)
        self.assertFalse(self.files.blocked(app, original))
        self.assertIsNone(original.remote)

    def test_submit_discards_stale_dialog(self):
        def lock_during_confirmation(*_):
            self.app.set_locked(self.page, True)
            self.app.set_locked(self.page, False)
            return True

        with patch.object(self.files, 'alert', side_effect=lock_during_confirmation):
            self.app.transfers.submit(self.other, '/src', ('f',), self.b, '/dst')
        self.assertFalse(self.app.jobs)
        self.app.transfers.dispatch.assert_not_called()

    def test_paused_upload_and_queued_relay_check_before_dispatch(self):
        from vp_core import Endpoint
        queue = self.app.transfers
        self.a.socket = 'master'
        self.a.endpoint = Endpoint.parse('user@host')
        self.a.remote = self.a.endpoint.commands(self.a.socket)[1]
        self.app.set_locked(self.page, True)
        self.app.ws.page = self.second
        with patch('vp_sessions.identity', return_value=(1, 2, 3)):
            job = self.files.Job(None, '/src', ('a',), self.a, '/dst')
            queue.pause(job)
            queue.resume(job)
            self.assertEqual(queue.paused, [job])
            self.assertIsNone(job.target)
            self.assertFalse(queue.pending)
            queue.pending.append(self.files.Job(self.other, '/src', ('a',), self.a, '/dst'))
            queue.timer, queue.update, queue.history, queue.compare = None, Mock(), Mock(), False
            queue.dismiss = Mock()
            with patch.object(self.files, 'worker') as launch:
                self.files.Transfers.dispatch(queue)
                launch.assert_not_called()
            self.assertFalse(queue.pending)
