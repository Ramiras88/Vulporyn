"""Synthetic portable data only. No desktop, shell, user config or SSH access."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vp_core import Endpoint, SSHBook, SSHProfile, Shortcuts

HEADER = b'VPD1\t0\t0\t1\t0\n'
HOST = 'H\tТест\tops@box:222\tTeam\t4\t1\t2\tWeb БД\n'.encode()
KEYS = b'K\tnew\tF9\nK\tssh\t\n'
ALL = b'VPD1\t1\t1\t2\t2\n' + HOST + KEYS


class Format(unittest.TestCase):
    def test_explicit_export_only(self):
        import vp_portable as p

        with tempfile.TemporaryDirectory() as home:
            path = Path(home) / 'hosts'
            book = SSHBook(path)
            book.save(SSHProfile(Endpoint.parse('ops@box:222'), 'Тест', 'Team', 'key',
                                 str(Path(home) / 'PRIVATE_KEY'), True, 'rose', 'a' * 96,
                                 ('Web', 'БД'), 'test'))
            book.set_view('catalog')
            keys = Shortcuts(path.with_name('shortcuts.v1'))
            keys.assign('new', 'F9')
            keys.assign('ssh', '')
            original = book.path.read_bytes()
            for mask, expected in ((15, ALL), (1, HEADER + b'H\t' + 'Тест'.encode()
                                   + b'\tops@box:222\t\t0\t0\t0\t\n'), (3, HEADER + HOST),
                                   (4, ALL.split(b'\n')[0] + b'\n'), (8, HEADER + KEYS)):
                state = p.export(book, keys, 'wide', 'left', 'accent', mask)
                self.assertEqual(p.encode(state), expected)
                self.assertEqual(p.decode(expected), state)
                for item in state.items:
                    self.assertEqual((item.auth, item.key, item.retry), ('auto', '', ''))
            self.assertEqual(book.path.read_bytes(), original)
            for mask in (0, 2, 16):
                with self.assertRaises(ValueError):
                    p.export(book, keys, 'wide', 'left', 'accent', mask)

    def test_strict_data(self):
        import vp_portable as p

        for bad in (b'', HEADER[:-1], HEADER + b'\n', b'\xef\xbb\xbf' + HEADER,
                    HEADER.replace(b'1\t0\n', b'3\t0\n'), HEADER.replace(b'\n', b'\r\n'),
                    HEADER + b'\xff\n', ALL + HOST, HEADER + HOST * 2, HEADER + HOST + HOST.replace(b'box', b'BOX'),
                    HEADER + HOST.replace(b'ops', b'\0'), HEADER + HOST.replace(b'Team', b'\x1b'),
                    HEADER + HOST.replace(b'Team', b'x' * 65), HEADER + HOST.replace(b'Web ', b'web  '),
                    HEADER + HOST.replace(b'ops@box', b'\t'), HEADER + b'C\tcmd\n',
                    HEADER + HOST.replace(b'Web ', b'#foo '), HEADER + HOST.replace(b'4\t', b'6\t'),
                    HEADER + KEYS * 2, HEADER + KEYS + b'K\tsh\tF9\n', HEADER + b'K\tfoo\tF9\n',
                    HEADER + b'K\tnew\tCtrl+C\n', HEADER + b'K\tnew\tCtrl+Shift+T\n',
                    HEADER + b'K\tsh\talt+x\n', HEADER + b'x' * p.LIMIT + b'\n'):
            with self.subTest(bad=bad[:100]), self.assertRaises(ValueError):
                p.decode(bad)
        large = HEADER + b''.join(HOST.replace(b'box', f'box{i}'.encode()) for i in range(4096))
        self.assertEqual(p.encode(p.decode(large)), large)
        with self.assertRaises(ValueError):
            p.decode(large + HOST)


class Store(unittest.TestCase):
    def setUp(self):
        import vp_portable as p
        self.p = p
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = self.root / 'USB диск'
        self.file = self.folder / p.FILENAME
        self.data = p.decode(ALL)

    def test_new_and_empty_only(self):
        p = self.p
        self.folder.mkdir()
        sentinel = self.folder / '.foreign'
        sentinel.write_bytes(b'other')
        with self.assertRaises(ValueError):
            p.create(self.folder, self.data, None)
        self.assertEqual(sentinel.read_bytes(), b'other')
        sentinel.unlink()
        p.create(self.folder, self.data, None)
        self.assertFalse(p.protected(self.folder))
        self.assertEqual(p.attach(self.folder, None).state, self.data)
        old = self.file.read_bytes()
        with self.assertRaises(ValueError):
            p.create(self.folder, p.State(), None)
        self.assertEqual(self.file.read_bytes(), old)
        self.file.write_bytes(old[:-1])
        with self.assertRaises(ValueError):
            p.attach(self.folder, None)
        self.file.write_bytes(b'x' * (p.LIMIT + 65))
        with self.assertRaises(ValueError):
            p.protected(self.folder)
        self.assertEqual(list(self.folder.iterdir()), [self.file])

    def test_stale_changed_and_disconnected(self):
        p = self.p
        p.create(self.folder, self.data, None)
        a, b = p.attach(self.folder, None), p.attach(self.folder, None)
        a.change(editor='inline')
        old = self.file.read_bytes()
        with self.assertRaises(ValueError):
            b.change(log='off')
        self.assertEqual(b.state, self.data)
        self.assertEqual(self.file.read_bytes(), old)
        self.folder.rename(self.root / 'gone')
        with self.assertRaises((ValueError, OSError)):
            a.change(log='off')
        self.assertFalse(self.folder.exists())
        self.folder.mkdir()
        self.file.write_bytes(old)
        with self.assertRaises(ValueError):
            a.change(log='off')
        self.assertEqual(self.file.read_bytes(), old)

    def test_encrypted_memory_adapters(self):
        from vp_import import Preview, parse_config
        from test_portable_crypto import PASS
        p = self.p
        p.create(self.folder, self.data, PASS)
        self.assertTrue(p.protected(self.folder))
        old = self.file.read_bytes()
        for wrong in (None, PASS.strip()):
            with self.assertRaises(ValueError):
                p.attach(self.folder, wrong)
        self.assertEqual(self.file.read_bytes(), old)
        session = p.attach(self.folder, PASS)
        with patch('vp_core._atomic_setting', side_effect=AssertionError), \
                patch('vp_core._read_book', side_effect=AssertionError):
            book, keys = session.book(), session.keys()
            self.assertEqual(keys.lookup('F9'), 'new')
            self.assertEqual(book.view, 'catalog')
            keys.assign('new', 'F8')
            self.assertNotEqual(self.file.read_bytes()[4:32], old[4:32])
            book.set_view('drawer')
            session.change(filters='row', editor='inline', log='off')
            preview = Preview(book, parse_config(b'Host other\n HostName isolated.invalid\n User lab\n'))
            preview.save('OpenSSH')
            self.assertEqual(book.items[1].label, 'lab@isolated.invalid')
            self.assertEqual(keys.lookup('F8'), 'new')
            with self.assertRaises(ValueError):
                book.save(SSHProfile(Endpoint.parse('key'), auth='agent'))
        self.assertEqual(list(self.folder.iterdir()), [self.file])
        for secret in (b'isolated.invalid', b'ops@box', b'OpenSSH', PASS.encode()):
            self.assertNotIn(secret, self.file.read_bytes())
        reopened = p.attach(self.folder, PASS)
        self.assertEqual(reopened.state, session.state)
        self.assertEqual(reopened.state.items, tuple(book.items))
        self.assertEqual(reopened.state.view, 'drawer')
        self.assertEqual(reopened.keys().mapping['new'], 'F8')
        self.file.unlink()
        for write in (lambda: keys.reset(), lambda: book.remove(book.items[0])):
            with self.assertRaises((OSError, ValueError)):
                write()
        self.assertFalse(self.file.exists())
        self.assertEqual(tuple(book.items), reopened.state.items)
        self.assertEqual(keys.mapping, reopened.keys().mapping)

    def test_window_only_stores(self):
        from vp_commands import Library
        from vp_workspaces import Spaces
        self.p.create(self.folder, self.data, None)
        before = self.file.read_bytes()
        a = self.p.attach(self.folder, None)
        b = self.p.attach(self.folder, None)
        with patch('vp_commands._read_book', side_effect=AssertionError), \
                patch('vp_workspaces._read_book', side_effect=AssertionError):
            lib = Library(None, session=a)
            old = Library(None, session=a)
            lib.save([])
            with self.assertRaises(ValueError):
                old.save(old.items)
            self.assertFalse(Library(None, session=a).items)
            self.assertTrue(Library(None, session=b).items)
            spaces = Spaces(None, session=a)
            old = Spaces(None, session=a)
            spaces.switch('layout')
            with self.assertRaises(ValueError):
                old.switch('layout')
            self.assertEqual(Spaces(None, session=a).view, 'layout')
            self.assertEqual(Spaces(None, session=b).view, 'list')
            a.close()
            for fn in (lambda: lib.save([]), spaces.check_current):
                with self.assertRaises(ValueError):
                    fn()
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(list(self.folder.iterdir()), [self.file])

    def test_portable_ssh_never_offers_user_keys(self):
        args, files = self.p.ssh_commands(self.data.items[0], '/tmp/private/socket')
        for arg in ('IdentityAgent=none', 'IdentityFile=none', 'PubkeyAuthentication=no',
                    'HostbasedAuthentication=no', 'GSSAPIAuthentication=no',
                    'UserKnownHostsFile=/tmp/private/known_hosts', 'HashKnownHosts=yes',
                    'StrictHostKeyChecking=ask'):
            self.assertIn(arg, args)
        self.assertIn('ProxyCommand=/bin/false', files)
        self.assertEqual(args[-2:], ['--', 'ops@box'])

    def test_create_pins_existing_directory_while_sealing(self):
        import vp_portable_crypto as crypto
        self.folder.mkdir()
        original = crypto.seal

        def unplug(*args):
            self.folder.rename(self.root / 'removed')
            self.folder.mkdir()
            return original(*args)

        with patch.object(crypto, 'seal', side_effect=unplug), self.assertRaises((ValueError, OSError)):
            self.p.create(self.folder, self.data, None)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_close_cannot_downgrade(self):
        p = self.p
        p.create(self.folder, self.data, None)
        session = p.attach(self.folder, None)
        old = self.file.read_bytes()
        book = session.book()
        session.close()
        with self.assertRaises(ValueError):
            book.set_view('palette')
        self.assertEqual(self.file.read_bytes(), old)

    def test_publish_failure_preserves_previous(self):
        p = self.p
        p.create(self.folder, self.data, None)
        session = p.attach(self.folder, None)
        old = self.file.read_bytes()
        with patch.object(os, 'replace', side_effect=OSError), self.assertRaises((OSError, ValueError)):
            session.change(filters='row')
        self.assertEqual(session.state, self.data)
        self.assertEqual(self.file.read_bytes(), old)
        self.assertEqual(list(self.folder.iterdir()), [self.file])

    @unittest.skipUnless(os.name == 'posix', 'Linux only')
    def test_fifo_links_and_busy_folder(self):
        import fcntl
        p = self.p
        p.create(self.folder, self.data, None)
        session = p.attach(self.folder, None)
        fd = os.open(self.folder, os.O_DIRECTORY | os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with self.assertRaises((ValueError, BlockingIOError)):
                session.change(log='off')
        finally:
            os.close(fd)
        other = self.root / 'foreign'
        self.file.rename(other)
        before = other.read_bytes()
        for create_link in (lambda: os.mkfifo(self.file), lambda: self.file.symlink_to(other),
                            lambda: os.link(other, self.file)):
            create_link()
            with self.assertRaises((ValueError, OSError)):
                p.attach(self.folder, None)
            with self.assertRaises((ValueError, OSError)):
                session.change(log='off')
            self.file.unlink()
        self.assertEqual(other.read_bytes(), before)
        alias = self.root / 'alias'
        alias.symlink_to(self.folder)
        with self.assertRaises((ValueError, OSError)):
            p.create(alias, self.data, None)
        self.assertEqual(list(self.folder.iterdir()), [])
