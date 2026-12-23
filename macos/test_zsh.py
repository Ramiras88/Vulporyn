"""Offline ZLE dispatch: no real dotfiles, PTY, UI or network."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'linux/desktop'))
import vp_manual
import vp_suggest


class Zsh(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pane = SimpleNamespace(control_dir=self.root, program='/bin/zsh',
                                    endpoint=None, event_fd=8, start_events=Mock(),
                                    stop_events=Mock(), suggest=None, term=Mock())

    def test_scoped_login(self):
        with patch.dict(os.environ, {'ZDOTDIR': '/other/config'}, clear=True), \
                patch.object(sys, 'platform', 'darwin'), patch('vp_suggest.ZleSuggestions') as create:
            for shell, endpoint in [('/bin/bash', None), ('/other/zsh', None), ('/bin/zsh', object())]:
                self.pane.program, self.pane.endpoint = shell, endpoint
                self.assertEqual(vp_manual.zsh_settings(self.pane), [])
            self.pane.start_events.assert_not_called()
            self.pane.program, self.pane.endpoint = '/bin/zsh', None
            self.assertEqual(vp_manual.shell_args('/bin/zsh', self.root), ['/bin/zsh', '-l'])
            self.assertEqual(vp_manual.zsh_settings(self.pane),
                             ['ZDOTDIR=' + str(self.root), 'VULPORYN_ZDOTDIR=/other/config'])
            self.assertIs(self.pane.suggest, create.return_value)
            self.pane.start_events.assert_called_once()
            self.assertEqual(os.environ['ZDOTDIR'], '/other/config')
            rc = (self.root / '.zshenv').read_text('utf8')
            self.assertNotIn('/other/config', rc)
            self.assertNotIn('history', rc.lower())
            self.assertNotIn('eval ', rc)
            self.assertNotIn('accept-line', rc)
            self.assertIn('zle -F -w', rc)
            self.assertIn('git status', rc)
            self.assertIn('CONTEXT', rc)
            self.assertIn('CURSOR', rc)
            self.assertIn('BUFFER', rc)

    def test_fifo_only(self):
        s = vp_suggest.ZleSuggestions.__new__(vp_suggest.ZleSuggestions)
        s.pane, s.fd, s.path = self.pane, 42, self.root / 'suggest'
        s.visible, s.expanded, s.muted, s.index = True, False, False, 0
        s.prefix = vp_suggest.Prefix()
        for ch in 'git s':
            s.prefix.advance(ch)
        idx = s.prefix.matches[0]
        self.pane.events = vp_manual.CommandEvents()
        self.pane.events.feed(b'R 1000001\n')
        with patch.object(s, 'shown', return_value=True), patch.object(s, 'active', return_value=True), \
                patch('os.path.samestat', return_value=True), patch('os.fstat'), patch('os.stat'), \
                patch('os.read', side_effect=BlockingIOError), patch('os.write') as write, \
                patch('vp_fix.editor_fd') as bash:
            s.accept()
            write.assert_called_once_with(42, f'1000001 {idx} 5\n'.encode())
            bash.assert_not_called()
            self.assertIsNone(s.prefix)

    def test_gate_and_cleanup(self):
        p = self.pane
        p.app = SimpleNamespace(suggestions=False, hints=vp_suggest.Options(), closed=False,
                                ws=SimpleNamespace(focus=p, page=SimpleNamespace(locked=False, hints_muted=False)),
                                commands=None, search=None, editor=None, manager=None, sessions=None,
                                spaces=None, file_editor=None)
        p.pid, p.live, p.ended, p.manual = 91, True, False, None
        p.term.get_has_selection.return_value = False
        p.term.get_cursor_position.return_value = (4, 0)
        p.term.get_row_count.return_value = 25
        adj = p.term.get_vadjustment()
        adj.get_page_size.return_value = adj.get_upper.return_value = 25
        p.events = vp_manual.CommandEvents()
        p.events.feed(b'R 1000001\n')
        s = vp_suggest.ZleSuggestions.__new__(vp_suggest.ZleSuggestions)
        s.pane, s.fd, s.path, s.visible, s.muted = p, 42, p.control_dir / 'suggest', False, False
        with patch('os.tcgetpgrp', create=True, return_value=91) as fg, \
                patch('select.select', return_value=([], [], [])) as pending:
            self.assertFalse(s.active())
            p.app.suggestions = True
            self.assertTrue(s.active())
            fg.return_value = 92
            self.assertFalse(s.active(), 'another process owns the terminal')
            fg.return_value = 91
            pending.return_value = ([p.event_fd], [], [])
            self.assertFalse(s.active(), 'pending line-finish must block input tracking')
            pending.return_value = ([], [], [])
            for obj, attr in [(p, 'manual'), (p, 'endpoint'), (p.app.ws.page, 'locked'),
                              (p.app.ws.page, 'hints_muted'), (s, 'muted')]:
                with patch.object(obj, attr, True):
                    self.assertFalse(s.active())
            p.app.hints = vp_suggest.Options(popular=False, history=True)
            self.assertFalse(s.active())
            p.app.hints = vp_suggest.Options()
            p.events.feed(b'X\n')
            self.assertFalse(s.active())
        rc = self.root / '.zshenv'
        rc.touch()
        s.path.touch()
        with patch('os.close') as close:
            s.close()
            close.assert_called_once_with(42)
        self.assertFalse(rc.exists())
        self.assertFalse(s.path.exists())

    def test_fallback(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(sys, 'platform', 'darwin'), \
                patch('vp_suggest.ZleSuggestions', side_effect=OSError):
            self.assertEqual(vp_manual.zsh_settings(self.pane), [])
            self.pane.stop_events.assert_called_once()
            self.assertFalse(list(self.root.iterdir()))

    def test_existing_bootstrap_is_not_ours(self):
        rc = self.root / '.zshenv'
        rc.write_bytes(b'fixture')
        with patch.dict(os.environ, {}, clear=True), patch.object(sys, 'platform', 'darwin'), \
                patch('vp_suggest.ZleSuggestions') as create:
            self.assertEqual(vp_manual.zsh_settings(self.pane), [])
            create.assert_not_called()
            self.assertEqual(rc.read_bytes(), b'fixture')


if __name__ == '__main__':
    unittest.main()
