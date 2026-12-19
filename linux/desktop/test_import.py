"""Synthetic OpenSSH import tests. Never use real config, SSH or credentials."""

import unittest
from importlib.util import find_spec


class ImportTests(unittest.TestCase):
    def test_selectors_and_first_values(self):
        self.assertIsNotNone(find_spec('vp_import'), 'missing offline import model')
        from vp_import import parse_config
        rows = parse_config(b'\xef\xbb\xbfuSeR = "Ops" # global\r\nhOsT WEB-? !web-b\n pOrT=2222\n'
                            b'Host web-a web-b WEB-A\n User ignored\n hOsTnAmE "web.example"\n'
                            b'Host other\n Host *\n Port 2200\nHost *.invalid\n User x\n')
        self.assertEqual([(r.name, r.endpoint.label) for r in rows], [
            ('web-a', 'Ops@web.example:2200'), ('web-b', 'Ops@web.example:2200'),
            ('WEB-A', 'Ops@web.example:2222'), ('other', 'Ops@other:2200')])
        self.assertTrue(all(r.status == 'new' for r in rows))

    def test_literal_aliases_resolve_before_profile_name_deduplication(self):
        from vp_import import Preview, parse_config
        rows = parse_config(b'Host api\n User ops\n Port 2200\nHost API\n User dev\n Port 2222\n')
        self.assertEqual([r.endpoint.label for r in rows], ['ops@api:2200', 'dev@API:2222'])
        preview = Preview(self.book(), rows)
        self.assertEqual([r.status for r in preview.rows], ['new', 'duplicate'])
        self.assertEqual(preview.selected, {0})

    def test_strict_file_and_host_limits(self):
        import vp_import as vi
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import os
        valid = b'User qa\nHost one\n#'
        large = valid.ljust(1024 * 1024, b'a')
        many = b'User qa\nHost ' + b' '.join(('h%d' % n).encode() for n in range(4096))
        for blob in (large + b'x', many + b' h', b'\xff', valid + b'\0', b'Host "ambiguous'):
            with self.subTest(length=len(blob)), self.assertRaisesRegex(ValueError, '[А-Яа-я]'):
                vi.parse_config(blob)
        self.assertEqual(len(vi.parse_config(many)), 4096)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'source'
            path.write_bytes(large)
            self.assertEqual(vi.read_config(path)[0].name, 'one')
            with self.assertRaises(ValueError):
                vi.read_config(path.parent)
            if os.name == 'posix':
                link = path.with_name('link')
                link.symlink_to(path)
                with self.assertRaises(ValueError):
                    vi.read_config(link)
                link.unlink()
                os.mkfifo(link)
                with self.assertRaises(ValueError):
                    vi.read_config(link)

    def test_fail_closed_even_in_unmatched_block(self):
        from vp_import import parse_config
        for line in ('Include hidden', 'mAtCh exec hidden', 'INCLUDE = "hidden"', 'Match all'):
            with self.subTest(line=line), self.assertRaisesRegex(ValueError, 'Include|Match') as exc:
                parse_config(('Host one\n User a\nHost unused*\n ' + line).encode())
            self.assertNotIn('hidden', str(exc.exception))

    def test_explicit_user_and_endpoint_validation(self):
        from vp_import import parse_config
        rows = parse_config(b'Host local\nHost v6\nUser qa\nHostName 2001:db8::1\nPort 0022')
        self.assertEqual((rows[0].status, rows[0].reason), ('skip', 'Не указан User'))
        self.assertEqual(rows[1].endpoint.label, 'qa@[2001:db8::1]')
        for field in ('HostName %h', 'HostName ${HOST}', 'HostName bad..addr', 'HostName bad!',
                      'HostName a@b', 'HostName example:23', 'HostName 192.0.2.999', 'HostName -q',
                      'User a:b', 'User ""', 'User bad@host', 'User a b', 'Port 0', 'Port 65536',
                      'Port +7', 'Port p', 'Port 22 23', 'HostName "bad address"'):
            with self.subTest(field=field):
                row = parse_config(('Host test\n' + field + '\nUser safe').encode())[0]
                self.assertEqual(row.status, 'skip')
                self.assertTrue(row.reason)
        for name in ('-bad', 'x@y', 'a' * 97, 'bad%h', 'bad..host', 'u:p@h'):
            self.assertEqual(parse_config(f'Host {name}\nUser qa'.encode())[0].status, 'skip')
        self.assertEqual(parse_config(('Host ' + 'x' * 96 + '\nHostName a\nUser qa').encode())[0].status, 'new')

    def test_only_safe_defaults(self):
        from vp_import import parse_config
        options = ('ServerAliveInterval 5', 'ServerAliveCountMax 8', 'ConnectTimeout 10',
                   'TCPKeepAlive yes', 'Compression yes', 'LogLevel INFO', 'VisualHostKey yes',
                   'ForwardAgent no', 'ForwardX11 NO', 'AddKeysToAgent yes', 'UseKeychain yes',
                   'IdentitiesOnly no', 'AddressFamily any', 'StrictHostKeyChecking ask',
                   'BatchMode no', 'ProxyCommand none', 'ProxyJump none')
        self.assertEqual(parse_config(('User abc\nHost x\n' + '\n'.join(options)).encode())[0].status, 'new')
        for key in ('ProxyJump', 'ProxyCommand', 'RemoteCommand', 'LocalCommand', 'LocalForward',
                    'RemoteForward', 'DynamicForward', 'Tunnel', 'KnownHostsCommand', 'ForwardAgent',
                    'ForwardX11', 'AddressFamily', 'StrictHostKeyChecking', 'BatchMode', 'CertificateFile',
                    'CanonicalizeHostname', 'PreferredAuthentications', 'IdentityAgent', 'Password',
                    'UnknownOption', 'HostKeyAlias', 'UserKnownHostsFile'):
            with self.subTest(key=key):
                text = f'User qa\nHost bad\n {key} HIDDEN\nHost good\n'
                rows = parse_config(text.encode())
                self.assertEqual([r.status for r in rows], ['skip', 'new'])
                self.assertNotIn('HIDDEN', repr(rows))
        self.assertEqual(parse_config(b'User x\nProxyCommand none\nHost x\nProxyJump bad')[0].status, 'skip')

    def test_key_warning_no_path(self):
        from vp_import import parse_config
        for option in ('IdentitiesOnly yes', 'IdentityFile "~/HIDDEN path"', 'IdentityFile=HIDDEN'):
            row = parse_config(f'User qa\nHost x\n{option}'.encode())[0]
            self.assertEqual(row.status, 'key')
            self.assertIn('ключ', row.reason.lower())
            self.assertNotIn('HIDDEN', repr(row))

    def book(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from vp_core import SSHBook
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return SSHBook(Path(tmp.name) / 'app/hosts')

    def test_duplicates_bulk_opt_in_source_order_and_atomic_save(self):
        import vp_import as vi
        from vp_core import SSHProfile, Endpoint, SSHBook
        from unittest.mock import patch
        book = self.book()
        old = SSHProfile(Endpoint.parse('Dev@svc'), 'Existing', 'Old', favorite=True)
        book.save(old)
        book.set_view('catalog')
        before = book.path.read_bytes()
        rows = vi.parse_config(b'Host existing\n User a\nHost second\n HostName SVC\n User Dev\n Port 22\n'
                               b'Host x\n User dev\n HostName svc\nHost X\n User d\n'
                               b'Host y\n User dev\n HostName SVC\nHost key\n User ops\n IdentityFile HIDDEN\n'
                               b'Host bad\n ProxyJump jump\n User ops\nHost last\n User ops')
        self.assertTrue(hasattr(vi, 'Preview'))
        preview = vi.Preview(book, rows)
        self.assertEqual(preview.groups, ['OpenSSH', 'Old'])
        self.assertEqual([r.status for r in preview.rows],
                         ['duplicate', 'duplicate', 'new', 'duplicate', 'duplicate', 'key', 'skip', 'new'])
        self.assertEqual(preview.selected, {2, 7})
        for i in (0, 1, 3, 4, 6):
            preview.toggle(i)
        preview.toggle_bulk()
        self.assertFalse(preview.selected)
        preview.toggle_bulk()
        self.assertEqual(preview.selected, {2, 7})
        preview.toggle(5)
        self.assertEqual(preview.selected, {2, 5, 7})
        self.assertEqual(book.path.read_bytes(), before)
        with patch('vp_core.os.replace', side_effect=OSError):
            with self.assertRaises(OSError):
                preview.save('Old')
        self.assertEqual(book.items, [old])
        self.assertEqual(book.path.read_bytes(), before)
        self.assertEqual(list(book.path.parent.iterdir()), [book.path])
        with patch.object(book, '_write', wraps=book._write) as write:
            saved = preview.save('Old')
            write.assert_called_once()
        self.assertEqual([p.name for p in saved], ['x', 'key', 'last'])
        self.assertTrue(all(p.group == 'Old' and not p.key and p.auth == 'auto' for p in saved))
        self.assertNotIn(b'HIDDEN', book.path.read_bytes())
        after = SSHBook(book.legacy)
        self.assertEqual(after.items, [old] + saved)
        self.assertEqual(after.view, 'catalog')
        self.assertFalse(vi.Preview(after, rows).selected)

    def test_snapshot_capacity_and_invalid_selection(self):
        import vp_import as vi
        from vp_core import SSHBook
        book = self.book()
        preview = vi.Preview(book, vi.parse_config(b'Host x\nHost y z\n User qa'))
        self.assertEqual(preview.groups, ['OpenSSH'])
        preview.selected.add(0)
        with self.assertRaises(ValueError):
            preview.save('OpenSSH')
        preview.selected.remove(0)
        book.max_profiles = 1
        with self.assertRaises(ValueError):
            preview.save('OpenSSH')
        book.max_profiles = 4096
        with self.assertRaises(ValueError):
            preview.save('unknown')
        self.assertFalse(book.path.parent.exists())
        other = SSHBook(book.legacy)
        other.set_view('drawer')
        with self.assertRaisesRegex(ValueError, 'изменен'):
            preview.save('OpenSSH')
        self.assertFalse(book.items)
        self.assertEqual(book.path.read_bytes(), other.snapshot)
        preview = vi.Preview(other, vi.parse_config(b'Host x\nUser qa'))
        other.set_view('palette')
        with self.assertRaises(ValueError):
            preview.save('OpenSSH')

    def test_explicit_alias_must_match_and_no_option_smuggling(self):
        from vp_import import parse_config
        for text in ('User qa\nHost prod !prod\n ProxyJump jump',
                     'User qa\nHost prod\n ProxyCommand none#HIDDEN',
                     'User qa\nHost prod\n HostName bad#target',
                     'User qa\nHost prod\n HostName 0x7f000001'):
            with self.subTest(text=text):
                self.assertEqual(parse_config(text.encode())[0].status, 'skip')
        statuses = parse_config(b'User qa\nHost bad\n vendor-specific ignored\nHost ok')
        self.assertEqual([r.status for r in statuses], ['skip', 'new'])

    def test_one_file_only_and_no_process(self):
        from unittest.mock import patch
        from vp_import import read_config
        from tempfile import TemporaryDirectory
        from pathlib import Path
        import builtins
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config'
            for field in ('IdentityFile hidden', 'Include hidden', 'Match exec hidden',
                          'ProxyCommand hidden', 'RemoteCommand hidden'):
                path.write_text(f'User qa\nHost test\n{field}')
                with patch('builtins.open', wraps=builtins.open) as op, \
                        patch('subprocess.Popen', side_effect=AssertionError), \
                        patch('os.system', side_effect=AssertionError):
                    if field.startswith(('Include', 'Match')):
                        with self.assertRaises(ValueError):
                            read_config(path)
                    else:
                        self.assertNotIn('hidden', repr(read_config(path)))
                    op.assert_called_once()
                    self.assertEqual(op.call_args.args[0], path)

    def test_numeric_ipv6_literal_and_routed_defaults(self):
        from vp_import import parse_config
        rows = parse_config(b'Host 2001:db8::1 db-a db-b\n User ops\nHost db-* !DB-A\n ProxyJump jump')
        self.assertEqual([r.status for r in rows], ['new', 'skip', 'skip'])
        self.assertEqual(rows[0].endpoint.label, 'ops@[2001:db8::1]')
        for row in rows[1:]:
            self.assertIn('ProxyJump', row.reason)
        rows = parse_config(b'User ops\nHost db-a db-b DB-b\nHost * !db-a !DB-?\n pRoXyJuMp jump')
        self.assertEqual([r.status for r in rows], ['new', 'skip', 'new'])
        self.assertEqual(parse_config(b'Host *\n User ops\nHost !other\n'), [])

    def test_key_only_bulk_and_manual_group_limits(self):
        from vp_core import SSHProfile, Endpoint
        from vp_import import Preview, parse_config
        book = self.book()
        group = 'Я' * 64
        book.save(SSHProfile(Endpoint.parse('dev@localhost'), 'Ш' * 96, group))
        preview = Preview(book, parse_config(b'User qa\nHost x\n IdentitiesOnly yes'))
        preview.toggle_bulk()
        self.assertFalse(preview.selected)
        preview.toggle(0)
        self.assertEqual(preview.save(group)[0].group, group)
        for name, grp in (('Ш' * 97, ''), ('Имя', group + 'Я')):
            with self.assertRaises(ValueError):
                SSHProfile(Endpoint.parse('dev@example'), name, grp)
