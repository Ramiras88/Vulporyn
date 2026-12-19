"""Exercise the generated hook with Bash, never with a second Python mapping."""

import os
import string
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from vp_manual import CommandEvents, shell_args


class FixTests(unittest.TestCase):
    def test_edit_lifetime(self):
        events = CommandEvents()
        events.feed(b'E 20.000000 0\n')
        self.assertFalse(getattr(events, 'editing', False))
        events.feed(b'R\n')
        self.assertTrue(getattr(events, 'editing', False))
        for invalid in (b'S 21.000000\n', b'X\n', b'?', b'R 1\n', b'E 22.000000 1\n'):
            events.feed(b'\nR\n')
            events.feed(invalid)
            self.assertFalse(events.editing)

    def test_rc_scope(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(shell_args('/bin/sh', home, events=True), ['/bin/sh'])
            rc = Path(shell_args('/bin/bash', home, events=True)[2]).read_text('utf8')
            self.assertIn('bind -x', rc)
            self.assertIn('READLINE_LINE', rc)
            self.assertNotIn('eval ', rc)
            self.assertNotIn('export ', rc)

    @unittest.skipUnless(sys.platform == 'linux', 'Linux Bash only')
    def test_bash_literal_single_line(self):
        ru = 'ёйцукенгшщзхъфывапролджэячсмитьбю'
        us = "`qwertyuiop[]asdfghjkl;'zxcvbnm,."
        shifted = '~QWERTYUIOP{}ASDFGHJKL:"ZXCVBNM<>'
        ascii_only = string.ascii_letters + string.digits + string.punctuation
        literal = ' $(: > BAD) `: > BAD` ${x[2]} & / 😀 ї і ќ '
        cases = [('вщслук зы', 'docker ps'), ('пше ыефегы', 'git status'),
                 ('docker дщпы api', 'docker logs api'), (ru, us), (ru.upper(), shifted),
                 (ascii_only + literal + ru, ascii_only + literal + us), ('', ''),
                 ('ф' * 2048, 'a' * 2048), ('ф' * 2049, 'ф' * 2049),
                 ('ф\nа', 'ф\nа'), ('ф\rа', 'ф\rа')]
        with tempfile.TemporaryDirectory() as home:
            rc = Path(shell_args('/bin/bash', home, events=True)[2]).read_text('utf8')
            self.assertIn('function __vp_fix {', rc)
            body = rc.split('function __vp_fix {', 1)[1].split('\n}', 1)[0]
            script = ('function __vp_fix {' + body + '\n}\n'
                      'while IFS= read -r -d "" READLINE_LINE; do READLINE_POINT=2; '
                      '__vp_fix; [[ $READLINE_POINT == 2 ]] || exit 1; '
                      'printf "%s\\0" "$READLINE_LINE"; done')
            result = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', script],
                                    env=dict(HOME=home, LC_ALL='C.UTF-8'), cwd=home, timeout=5,
                                    input=''.join(s + '\0' for s, _ in cases).encode(), capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(result.stderr)
            self.assertFalse((Path(home) / 'BAD').exists())
            self.assertEqual(result.stdout.decode().split('\0'), [s for _, s in cases] + [''])
