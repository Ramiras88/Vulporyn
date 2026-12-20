"""Offline comparison tests; no GUI, real SSH, profiles or clipboard."""
import posixpath
import stat
import tempfile
import threading
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

import vp_edit
import vp_sftp as s
from vp_core import Endpoint


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.cancel = threading.Event()
        self.pins = {'/mux1': (1, 2, 3), '/mux2': (1, 3, 5)}
        identity = patch('vp_edit.identity', side_effect=self.pins.__getitem__)
        identity.start()
        self.addCleanup(identity.stop)
        self.source = self.remote('/mux1', '/old')
        self.channels = []
        channel = patch('vp_sftp._side', side_effect=self.open)
        channel.start()
        self.addCleanup(channel.stop)

    def remote(self, socket, path):
        argv = Endpoint.parse('lab').commands(socket)[1]
        return vp_edit.File(argv, (socket, self.pins[socket]), path)

    def open(self, argv, cancel):
        self.assertIn('ProxyCommand=/bin/false', argv)
        self.assertIs(cancel, self.cancel)
        self.channels.append(argv[argv.index('-S') + 1])
        side = Mock(path=posixpath, cancel=cancel)
        side.realpath.side_effect = lambda name: name
        side.open.side_effect = lambda name: nullcontext(b'handle')  # No write flag
        side.read.side_effect = lambda handle, start, length: b'old\n'[:length]
        def call(op, arg, reply):
            if op == s._READ:
                return None  # one-byte EOF probe
            self.assertIn(op, (s._LSTAT, s._FSTAT))
            packet = Mock()
            packet.attrs.return_value = (stat.S_IFREG | 0o400, 4, 1, 1, 1)
            return packet
        side.call.side_effect = call
        return nullcontext(side)

    def test_existing_master_only_same_or_other_and_stale(self):
        import vp_diff
        self.assertTrue(hasattr(vp_diff, 'read_pair'))
        for socket in self.pins:
            self.channels.clear()
            target = self.remote(socket, '/other')
            self.assertEqual(vp_diff.read_pair(self.source, target, self.cancel).status, 'equal')
            self.assertEqual(self.channels, ['/mux1', socket])
        self.channels.clear()
        self.pins['/mux2'] = (1, 3, 6)
        with self.assertRaises(ConnectionError):
            vp_diff.read_pair(self.source, target, self.cancel)
        self.assertEqual(self.channels, [])
        self.cancel.set()
        with self.assertRaises(InterruptedError):
            vp_diff.read_pair(self.source, self.source, self.cancel)
        self.assertEqual(self.channels, [])

    def test_local_regular_snapshot_only(self):
        import vp_diff
        self.assertTrue(hasattr(vp_diff, 'read_pair'))
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'файл конфигурации'
            path.write_bytes(b'changed\n')
            result = vp_diff.read_pair(self.source, str(path), self.cancel)
            self.assertEqual(result.counts, (1, 0, 0))
            self.assertEqual(path.read_bytes(), b'changed\n')
            self.assertEqual(self.channels, ['/mux1'])
            path.write_bytes(b'x' * (vp_edit.LIMIT + 1))
            for name in (temp, str(path), 'relative'):
                with self.assertRaises((ValueError, OSError)):
                    vp_diff.read_pair(self.source, name, self.cancel)


class ComparisonTests(unittest.TestCase):
    def test_equal_binary_and_invisible_differences(self):
        from vp_diff import compare
        self.assertEqual(compare(b'', b'').status, 'equal')
        self.assertEqual(compare(b'x' * (1 << 20), b'x' * (1 << 20)).status, 'equal')
        for raw in (b'a\x00', b'\xff', b'x\x1b[m'):
            self.assertEqual(compare(raw, raw).status, 'binary')
            self.assertFalse(compare(b'ok', raw).rows)
        for raw in (b'x\r\n', b'x', b'\xef\xbb\xbfx\n'):
            diff = compare(raw, b'x\n')
            self.assertEqual(diff.counts, (1, 0, 0))
            self.assertNotEqual(diff.rows[0].left.text, diff.rows[0].right.text)

    def test_limits_and_cancellation(self):
        from vp_diff import compare
        large = b'x' * ((1 << 20) + 1)
        with self.assertRaises(ValueError):
            compare(large, large)
        for raw in (b'\n' * 100000, b'x' * 50000):
            self.assertEqual(compare(b'old', raw).status, 'complex')
        repeated = b'line\n' * 8000
        self.assertEqual(compare(b'a\n' + repeated + b'b', b'c\n' + repeated + b'd').status, 'complex')
        self.assertEqual(compare(repeated + b'old', repeated + b'new').counts, (1, 0, 0))
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(InterruptedError):
            compare(b'a', b'b', cancel)

    def test_switch_and_fold_preserve_selected_change(self):
        import vp_diff
        self.assertTrue(hasattr(vp_diff, 'View'))
        view = vp_diff.View(vp_diff.compare(b'[group]\nx\na\nb\ny\n', b'[group]\n1\na\nb\n2\n'))
        self.assertFalse(view.split)
        self.assertEqual(len(view.lines), 6)
        self.assertEqual(view.lines[0].title, '[group]')
        self.assertEqual(view.lines[3].count, 2)
        view.move(-1)
        self.assertEqual(view.current, 1)
        self.assertEqual(view.anchor, 4)
        view.click(3)
        self.assertEqual(view.anchor, 6)
        self.assertEqual(view.lines[4].left.text, 'a')
        view.switch(True)
        self.assertEqual(len(view.lines), 5)
        self.assertEqual(view.lines[view.anchor].right.text, '2')
        view.switch(False)
        self.assertEqual(view.anchor, 6)
        view.click(3)
        self.assertEqual(view.anchor, 4)
        view.move(1)
        self.assertEqual(view.current, 0)
        view.click(5)
        self.assertEqual(view.current, 1)

    def test_navigation_uses_contiguous_blocks_not_physical_lines(self):
        from vp_diff import View, compare
        result = compare(b'a\nb\nkeep\nold\n', b'c\nd\nextra\nkeep\nnew\n')
        self.assertEqual(result.counts, (3, 0, 1))
        self.assertEqual([row.change for row in result.rows], [0, 0, 0, None, 1])
        view = View(result)
        view.move(1)
        self.assertEqual(view.lines[view.anchor].left.text, 'old')
        view.switch(True)
        self.assertEqual(view.anchor, 4)
        view.click(2)
        self.assertEqual(view.current, 0)

    def test_alignment_and_value_highlighting(self):
        from vp_diff import compare
        result = compare(b'[http]\ntimeout = 15s\nkeep\nold\nend\n',
                         b'[http]\ntimeout = 30s\nkeep\nend\nnew\n')
        self.assertEqual(result.counts, (1, 1, 1))
        self.assertEqual([(r.left.number if r.left else None, r.right.number if r.right else None)
                          for r in result.rows], [(1, 1), (2, 2), (3, 3), (4, None), (5, 4), (None, 5)])
        self.assertEqual([r.change for r in result.rows], [None, 0, None, 1, None, 2])
        for cell, value in zip(result.rows[1][:2], ('15', '30')):
            self.assertEqual(cell.text[slice(*cell.highlight)], value)
