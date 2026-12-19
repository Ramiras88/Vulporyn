"""Remote text policy. Transport and GTK integration: edit_smoke.py in LinuxLab."""

import unittest
from codecs import BOM_UTF8
from importlib.util import find_spec


class Text(unittest.TestCase):
    def test_round_trip(self):
        self.assertIsNotNone(find_spec('vp_edit'), 'missing remote editor')
        from vp_edit import decode, encode

        for bom in (b'', BOM_UTF8):
            for sep in (b'\n', b'\r\n'):
                for data in (b'', b'x', b'x\ny', b'x\n', 'ёж\n'.encode()):
                    raw = bom + data.replace(b'\n', sep)
                    self.assertEqual(decode(raw), data.decode())
                    self.assertEqual(encode(raw, decode(raw)), raw)
        self.assertEqual(encode(BOM_UTF8 + b'a\r\n', 'b\nc'), BOM_UTF8 + b'b\r\nc')
        self.assertEqual(len(decode(b'x' * 2**20)), 2**20)
        for bad in (b'x' * (2**20 + 1), b'a\0', b'\xff', b'x\r\ny\n', b'a\r'):
            with self.assertRaises(ValueError):
                decode(bad)
        for bad in ('x\r', 'x\0', 'ё' * 2**19, '\n' * 2**19):
            with self.assertRaises(ValueError):
                encode(BOM_UTF8 + b'x\r\n', bad)

    def test_owner_metadata(self):
        import struct
        import vp_sftp as s

        msg = struct.pack('>IQ5I', 15, 123, 1234, 5678, 0o100755, 10, 20)
        self.assertEqual(s._Packet(msg).attrs(owner=True), (0o100755, 123, 20, 1234, 5678))
        self.assertEqual(s._Packet(msg).attrs(True), (0o100755, 123, 20))
        with self.assertRaises(OSError):
            s._Packet(struct.pack('>IQIII', 13, 123, 0o100755, 10, 20)).attrs(owner=True)

    def test_preview(self):
        import vp_edit as editor

        self.assertTrue(hasattr(editor, 'differences'))
        diff = editor.differences
        self.assertEqual(diff('ok\na\nb\nc', 'ok\nA\nB\nc'), [
            ('−', 2, 'a'), ('+', 2, 'A'), ('−', 3, 'b'), ('+', 3, 'B')])
        self.assertEqual(diff('a\nb\nc', 'a\nx\nb\nc'), [('+', 2, 'x')])
        self.assertEqual(diff('a\nb\nc', 'a\nc'), [('−', 2, 'b')])
        self.assertEqual(diff('x\n', 'x'), [('−', 2, '')])
        self.assertLessEqual(len(diff('x\n' * 10000, 'y\n' * 10000)), 101)
        self.assertLessEqual(len(diff('a' * 2**20, 'b')[0][2]), 512)
