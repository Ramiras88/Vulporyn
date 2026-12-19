"""Offline catalogue, prompt gate and explicit suggestion acceptance."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class SuggestTests(unittest.TestCase):
    def test_prompt_generation_and_private_binding(self):
        from vp_manual import CommandEvents, command_hooks

        events = CommandEvents()
        events.feed(b'R 1234567890123456\n')
        self.assertTrue(events.editing)
        self.assertEqual(events.prompt, 1234567890123456)
        for data in [b'S 21.000000\n', b'?', b'R\n', b'R 123;4\n', b'X\n']:
            events.feed(data)
            self.assertIsNone(events.prompt)
        rc = command_hooks('/tmp/example')
        self.assertIn('function __vp_suggest {', rc)
        self.assertNotIn('eval ', rc)
        self.assertNotIn('history', rc)

    def test_right_edge_requires_full_suffix_including_on_resize(self):
        from vp_suggest import Suggestions, Prefix
        from unittest.mock import Mock, patch

        s = Suggestions.__new__(Suggestions)
        s.pane, s.prefix, s.index = Mock(), Prefix(), 0
        for char in 'git s':
            s.prefix.advance(char)
        s.expanded, s.visible = False, True
        s.anchor = lambda: (100, 25, 9, 18)
        s.pane.term.get_allocated_width.return_value = 144
        with patch('vp_fix.editor_fd') as probe, patch('os.fstat') as stat:
            s.fd, s.path = 42, Path(__file__)
            s.accept()
            stat.assert_not_called()
            probe.assert_not_called()
            self.assertFalse(s.visible)

    def test_clamp_and_scroll(self):
        import vp_suggest as s

        for width, height, x, y in [(640, 310, 120, 10), (210, 145, 190, 125), (170, 95, 10, 40)]:
            box = s.placement(width, height, x, y, 18, 19, 17)
            self.assertIsNotNone(box)
            left, top, size, rows, first = box
            self.assertTrue(0 <= left <= width - size)
            self.assertTrue(0 <= top <= height - rows * s.ROW - 8)
            self.assertTrue(top >= y + 18 or top + rows * s.ROW + 8 <= y)
            self.assertTrue(first <= 17 < first + rows)
        self.assertIsNone(s.placement(100, 50, 25, 16, 18, 20, 0))

    @unittest.skipUnless(sys.platform == 'linux', 'Linux Bash only')
    def test_generated_bash_accepts_only_matching_packet(self):
        from vp_suggest import CATALOGUE, binding

        with tempfile.TemporaryDirectory() as home:
            path = Path(home) / 'suggest'
            os.mkfifo(path, 0o600)
            fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
            self.addCleanup(os.close, fd)
            setup, _ = binding(home)
            body = setup.split('function __vp_suggest {', 1)[1].split('\n    }', 1)[0]
            script = ('function __vp_suggest {' + body + '\n}\n'
                      'set -o emacs; shopt -s nocasematch; __vp_epoch=12345678; '
                      'READLINE_LINE=$1; READLINE_POINT=$2; __vp_suggest; '
                      'printf "%s:%s" "$READLINE_LINE" "$READLINE_POINT"')
            index = next(i for i, row in enumerate(CATALOGUE) if row[0] == 'git status')
            for stamp, length, line, point, expected in (
                ('12345678', '5', 'git s', 5, 'git status:10'),
                ('12345677', '5', 'git s', 5, 'git s:5'),
                ('12345678', '5', 'git S', 5, 'git S:5'),
                ('12345678', '5', 'git s', 4, 'git s:4'),
                ('12345678', '5', 'git sx', 5, 'git sx:5'),
                ('12345678', '1', 'g', 1, 'g:1'),
                ('12345678', '5+0', 'git s', 5, 'git s:5'),
                ('12345678', '5', 'git $(touch BAD)', 5, 'git $(touch BAD):5'),
            ):
                os.write(fd, f'{stamp} {index} {length}\n'.encode())
                result = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', script,
                                         'test', line, str(point)], env=dict(HOME=home),
                                        cwd=home, capture_output=True, timeout=3, check=True)
                self.assertEqual(result.stdout.decode(), expected)
                self.assertFalse(result.stderr)
                self.assertFalse((Path(home) / 'BAD').exists())

    def test_opt_in_only(self):
        import vp_suggest as s

        with tempfile.TemporaryDirectory() as home:
            path = Path(home) / 'settings' / 'suggestions'
            self.assertFalse(s.enabled(path))
            self.assertFalse(path.exists())
            s.set_enabled(path, True)
            self.assertTrue(s.enabled(path))
            s.set_enabled(path, False)
            self.assertFalse(s.enabled(path))
            path.write_bytes(b'on\nextra')
            self.assertFalse(s.enabled(path))

    def test_fixed_catalogue_and_prefix(self):
        from vp_suggest import CATALOGUE, parse, Prefix

        self.assertEqual(parse('git status\tПервый\ngit status\tДубль\ngit show\tВторой\n'),
                         (('git status', 'Первый'), ('git show', 'Второй')))
        for bad in ('oops', 'echo;exit\tx', 'echo $X\tx', 'ls\t', 'ls\tx\ty', 'ls\tx\x1b'):
            with self.assertRaises(ValueError):
                parse(bad)
        state = Prefix()
        state.advance('g')
        self.assertFalse(state.matches)
        for c in 'it s':
            state.advance(c)
        self.assertEqual([CATALOGUE[i][0] for i in state.matches][:4],
                         ['git status', 'git show', 'git stash list', 'git switch'])
        for c in 'tatus':
            state.advance(c)
        self.assertEqual([CATALOGUE[i][0] for i in state.matches], ['git status --short'])
        for text in ['Git', 'giXgit', 'gi!git', 'xgit']:
            state = Prefix()
            for c in text:
                state.advance(c)
            self.assertFalse(state.matches)
            self.assertFalse(state.ids)
            self.assertEqual(state.length, 0)
        state = Prefix()
        for c in 'Get-C':
            state.advance(c)
        self.assertEqual(CATALOGUE[state.matches[0]][0], 'Get-ChildItem')