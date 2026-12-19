import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class Storage(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / 'vulporyn' / 'commands.v1'

    def test_examples_roundtrip_and_stale(self):
        from vp_commands import Library

        a, b = Library(self.path), Library(self.path)
        self.assertFalse(self.path.exists())
        self.assertEqual(len(a.items), 7)
        self.assertEqual([x.group for x in a.items if x.favorite], ['Docker', 'Система', 'Git'])
        a.save(a.items[:1])
        data = 'VPSN1\n1\tDocker\tЛоги контейнера\tdocker logs --tail {lines} {container}\n'.encode()
        self.assertEqual(self.path.read_bytes(), data)
        if os.name == 'posix':
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(Library(self.path).items, a.items)
        with self.assertRaises(ValueError):
            b.save([])
        with patch('os.replace', side_effect=OSError), self.assertRaises(OSError):
            a.save([])
        self.assertEqual(a.items, Library(self.path).items)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        a.save([])
        self.assertEqual(self.path.read_bytes(), b'VPSN1\n')
        self.assertFalse(Library(self.path).items)

    def test_no_partial_reads_or_repairs(self):
        from vp_commands import Library

        self.path.parent.mkdir()
        head, row = b'VPSN1\n', b'0\tg\tt\tc\n'
        self.path.write_bytes(head + row*256)
        old = Library(self.path)
        self.assertEqual(len(old.items), 256)
        with self.assertRaises(ValueError):
            old.save(old.items + old.items)
        for bad in (b'', b'\xef\xbb\xbf'+head, head+row[:-1], head+b'\n', head+b'\xff',
                    head+row*257, head+row+b'2\tg\tt\tc\n', head+b'0\t \tt\tc\n', head+row+b'\t\n',
                    head+row.replace(b'c', b'\r'), head+row.replace(b'c', b'{bad'), b'x'*(2**20+1)):
            self.path.write_bytes(bad)
            with self.assertRaises(ValueError):
                Library(self.path)
            with self.assertRaises(ValueError):
                old.save([])
            self.assertEqual(self.path.read_bytes(), bad)

    @unittest.skipUnless(os.name == 'posix', 'Unix links')
    def test_links(self):
        from vp_commands import Library

        self.path.parent.mkdir()
        self.path.symlink_to('absent')
        with self.assertRaises(ValueError):
            Library(self.path)


class Templates(unittest.TestCase):
    def test_literal_and_repeated_parameters(self):
        from vp_commands import Command

        cmd = Command('Docker', 'Test', '$HOME "{{{_id}}}" {lines}:{_id} $(date)')
        self.assertEqual(cmd.names, ('_id', 'lines'))
        self.assertEqual(cmd.render({'_id': 'worker.1-a', 'lines': '000001'}),
                         '$HOME "{worker.1-a}" 000001:worker.1-a $(date)')
        for bad in ('{', '}', '{}', '{{}', '{ю}', '{1}', '{a}{b}{c}', '{a.b}', '{'+'a'*33+'}'):
            with self.assertRaises(ValueError, msg=bad):
                Command('x', 'y', bad)
        for key, values in [('_id', ['', 'a b', '-x', '.x', 'a;b', 'ю', 'x\n', 'x'*129]),
                            ('lines', ['', '0a', '１２', '1234567', '1\r'])]:
            for value in values:
                args = {'_id': '_', 'lines': '50', key: value}
                with self.assertRaises(ValueError):
                    cmd.render(args)
        with self.assertRaises(ValueError):
            cmd.render({})

    def test_exact_lengths_and_visibility(self):
        from vp_commands import Command

        self.assertEqual(Command('😀'*24, 'A'*80, 'x'*1024).render({}), 'x'*1024)
        for bad in ('', ' ', '\n', '\t', '\r', '\0', '\x1b', '\x7f', '\x85', '\u061c',
                    '\u2028', '\u2029', '\u202e', '\u2066', '\u200b', '\ufeff', '\u034f',
                    '\u3164', '\u2800', '\ufe0f', '\ud800', '😀'*513):
            for i in range(3):
                fields = ['x', 'y', 'text']
                fields[i] = 'a'+bad+'b' if bad.strip(' ') else bad
                with self.assertRaises(ValueError, msg=repr(fields)):
                    Command(*fields)
        for args in [('😀'*24+'a', 't', 'a'), ('x', 't'*81, 'a'), ('x', 't', 'a'*1025)]:
            with self.assertRaises(ValueError):
                Command(args[0], args[1], args[2])
        self.assertEqual(Command('x', 'y', '{arg}'*16).render({'arg': 'a'*128}), 'a'*2048)
        with self.assertRaises(ValueError):
            Command('x', 'y', '{arg}'*16+'a').render({'arg': 'a'*128})
