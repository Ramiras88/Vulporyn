"""Synthetic SSH import tests. Never use real config, SSH or credentials."""

import unittest
from importlib.util import find_spec


class ImportTests(unittest.TestCase):
    def test_csv_and_termius_export_route_by_contents(self):
        import vp_import as vi
        self.assertTrue(hasattr(vi, 'parse_sources'))
        fmt, rows = vi.parse_sources('\ufeffHost,Name,User,GROUP,port\r\n[::1],"Зал, ""A""",qa,Сеть,\r\n'.encode())
        self.assertEqual(fmt, 'CSV')
        self.assertEqual((rows[0].name, rows[0].endpoint.label, rows[0].group, rows[0].status),
                         ('Зал, "A"', 'qa@[::1]', 'Сеть', 'new'))
        data = b'# Termius export\nHost node\n User ops\n HostName node.example'
        self.assertEqual(vi.parse_sources(data), ('OpenSSH', vi.parse_config(data)))

    def test_strict_csv_bounds_metadata_and_unknown_files(self):
        import vp_import as vi
        header = b'name,host,user,port,group\n'
        record = b'ok,example,qa,,Team\n'
        for blob in (b'OTHER HIDDEN', b'\x00', b'\xff', b'x' * (vi.LIMIT + 1),
                     header + record * 4097, header + b'un"quoted,h,u,,g',
                     header + b'"unterminated,h,u,,g', header + record + b'HIDDEN',
                     header + b'"abc"x,h,u,,g', header + b'a,h,u,,,HIDDEN',
                     b'name,user,host,port,password\na,u,h,,HIDDEN',
                     b'name,name,host,port,group\na,u,h,,HIDDEN',
                     b'Host a\nUser u\n' + header + record,
                     b'\xff\xfe' + (header + record).decode().encode('utf-16-le')):
            with self.subTest(length=len(blob)), self.assertRaisesRegex(ValueError, '[А-Яа-я]') as exc:
                vi.parse_sources(blob)
            self.assertNotIn('HIDDEN', str(exc.exception))
        self.assertEqual(len(vi.parse_sources(header + record * 4096)[1]), 4096)
        for field, value in ((0, ''), (0, '🚀' * 49), (0, ' bad'), (0, 'x\u202ey'),
                             (1, 'bad..host'), (1, 'u@host'), (1, '0x7f000001'), (2, ''),
                             (2, 'u:p'), (3, '0'), (3, '65536'), (3, '+22'), (3, '２２'),
                             (4, 'x\t'), (4, 'abc '), (4, '🚀' * 33), (4, 'a\u2066b')):
            fields = ['name', 'host', 'qa', '22', 'group']
            fields[field] = value
            row = vi.parse_sources(header + ','.join(fields).encode())[1][0]
            self.assertTrue(row.status == 'skip' and row.reason and not row.endpoint)

    def test_source_groups_are_indices_not_sentinels(self):
        import vp_import as vi
        from vp_core import Endpoint, SSHProfile, SSHBook
        data = ('name,host,user,port,group\nБаза,db,qa,,DB\nбаза,other,qa,,Alt\n'
                'dup,DB,qa,22,T\nnew,db,qa,23,\nother,db,QA,,Из файла\n').encode()
        for choice in (0, 1, 2, 3):
            book = self.book()
            for i, group in enumerate(('Из файла', 'Без группы')):
                book.save(SSHProfile(Endpoint.parse(f'existing{i}'), f'old{i}', group))
            fmt, rows = vi.parse_sources(data)
            preview = vi.Preview(book, rows, fmt)
            self.assertEqual(preview.selected, {0, 3, 4})
            self.assertEqual(preview.rows[1].group, 'Alt')
            self.assertEqual(preview.group_labels[0], 'Из файла')
            self.assertEqual(preview.group_labels[-1], 'Без группы')
            for bad in (-1, 4):
                with self.assertRaises(ValueError):
                    preview.save(bad)
            expected = [['DB', '', 'Из файла'], *([g] * 3 for g in book.groups()), [''] * 3]
            saved = preview.save(choice)
            self.assertEqual([p.group for p in saved], expected[choice])
            self.assertEqual(SSHBook(book.legacy).items[-3:], saved)
            with self.assertRaises(ValueError):
                preview.save(choice)

    def test_portable_store_import_has_no_local_fallback(self):
        import vp_portable as p
        import vp_import as vi
        from unittest.mock import patch
        folder = self.book().legacy.parent
        p.create(folder, p.State(view='catalog'), None)
        session = p.attach(folder, None)
        fmt, rows = vi.parse_sources(b'name,host,user,port,group\nX,x,u,,QA')
        with patch('vp_core._atomic_setting', side_effect=AssertionError):
            preview = vi.Preview(session.book(), rows, fmt)
            preview.save(0)
            self.assertEqual(p.attach(folder, None).state.items[0].group, 'QA')
            fmt, rows = vi.parse_sources(b'name,host,user,port,group\nY,y,u,,QA')
            preview = vi.Preview(session.book(), rows, fmt)
            p.attach(folder, None).change(view='palette')
            before = (folder / p.FILENAME).read_bytes()
            with self.assertRaises(ValueError):
                preview.save(0)
            self.assertEqual((folder / p.FILENAME).read_bytes(), before)
            folder.rename(folder.with_name('removed'))
            with self.assertRaises((ValueError, OSError)):
                preview.save(0)
            self.assertFalse(folder.exists())

    def test_putty_registry_only_sessions_and_no_secret_projection(self):
        import vp_import as vi
        prefix = 'HKEY_CURRENT_USER\\Software\\SimonTatham\\PuTTY\\Sessions\\'
        fields = ('"Protocol"="ssh"\n"UserName"="qa"\n"HostName"="host"\n'
                  '"PortNumber"=dword:000008ae\n"ProxyMethod"=dword:00000000\n'
                  '"RemoteCommand"="HIDDEN"\n"ProxyPassword"="HIDDEN"\n')
        body = (f'[{prefix}Default%20Settings]\n{fields}[{prefix}%D0%AF%20%2B]\n{fields}'
                f'[{prefix}manual]\n{fields.replace("host", "key")}'
                '"PublicKeyFile"="C:\\\\HIDDEN"\n[HKEY_CURRENT_USER\\Other]\n"Key"="HIDDEN"\n')
        for blob in (('REGEDIT4\n' + body).encode(), b'\xff\xfe' +
                     ('Windows Registry Editor Version 5.00\n\n' + body).replace('\n', '\r\n').encode('utf-16-le')):
            fmt, rows = vi.parse_sources(blob)
            self.assertEqual(fmt, 'PuTTY')
            self.assertEqual([(r.name, r.status) for r in rows], [('Я +', 'new'), ('manual', 'key')])
            self.assertNotIn('HIDDEN', repr(rows))
            preview = vi.Preview(self.book(), rows, fmt)
            preview.toggle_bulk()
            preview.toggle_bulk()
            self.assertEqual(preview.selected, {0})
            preview.toggle(1)
            saved = preview.save(0)
            self.assertEqual([p.label for p in saved], ['qa@host:2222', 'qa@key:2222'])
            self.assertTrue(all(p.group == 'PuTTY' and not p.key and not p.retry for p in saved))
            self.assertNotIn(b'HIDDEN', preview.book.path.read_bytes())

    def test_putty_refuses_ambiguous_and_non_direct(self):
        import vp_import as vi
        head = 'REGEDIT4\n[HKEY_CURRENT_USER\\Software\\SimonTatham\\PuTTY\\Sessions\\one]\n'
        fields = ['"Protocol"="ssh"', '"UserName"="ops"', '"HostName"="one"', '"PortNumber"=dword:00000016']
        for extra in ('"ProxyMethod"=dword:00000005', '"ProxyType"=dword:00000001',
                      '"ProxyHost"="HIDDEN"', '"ProxyTelnetCommand"="HIDDEN"'):
            rows = vi.parse_sources((head + '\n'.join(fields + [extra])).encode())[1]
            self.assertEqual(rows[0].status, 'skip')
            self.assertNotIn('HIDDEN', repr(rows))
        for i, bad in enumerate(('"Protocol"="telnet"', '"UserName"=""', '"HostName"="ops@one"',
                                 '"PortNumber"=dword:00010000')):
            for replacement in (bad, ''):
                lines = fields.copy()
                lines[i] = replacement
                self.assertEqual(vi.parse_sources((head + '\n'.join(lines)).encode())[1][0].status, 'skip')
        for bad in (head + 'Host x\nUser qa', head + '[broken', head + '"ProxyMethod" = bad\nHost x'):
            with self.assertRaises(ValueError):
                vi.parse_sources(bad.encode())

    def test_moba_bookmarks_explicit_login_and_route_veto(self):
        from vp_import import parse_sources
        data = '[Bookmarks]\nSubRep=Web\nDemo=#109#0%web.example%22%ops%%-1%-1%%%%%0%0%0%%1080%%0%0%1#Font#0\n'
        short = parse_sources(data.encode())[1][0]
        assert short.endpoint is not None
        self.assertEqual((short.status, short.group, short.endpoint.label), ('new', 'Web', 'ops@web.example'))
        import vp_import as vi
        header = '[Bookmarks]\nSubRep=\nImgNum=42\n[Bookmarks_1]\nSubRep=QA\\DB\nImgNum=41\n'
        fields = '0%host%22%user%%-1%-1%%%%%0%0%0%%%-1%0%0%0%%1080%%0%0%1'.split('%')

        def parse(values, suffix=''):
            record = header + 'Имя=#42#' + '%'.join(values) + suffix + '#Font#0\n'
            fmt, rows = vi.parse_sources(record.encode())
            self.assertEqual(fmt, 'MobaXterm')
            self.assertNotIn('HIDDEN', repr(rows))
            return rows[0]

        for suffix in ('', ' ', '; logout'):
            row = parse(fields, suffix)
            self.assertEqual((row.name, row.endpoint.label, row.group, row.status),
                             ('Имя', 'user@host', 'QA\\DB', 'new'))
        for i, value, status in ((0, '4', 'skip'), (3, '<default>', 'skip'), (3, '[HIDDEN]', 'skip'),
                                 (7, 'HIDDEN', 'new'), (9, '22', 'new'), (9, '222', 'skip'),
                                 (12, '1', 'skip'), (14, 'HIDDEN', 'key'), (19, '1', 'skip'),
                                 (27, '2', 'skip'), (27, '1', 'new')):
            changed = fields + [''] * 11
            changed[i] = value
            self.assertEqual(parse(changed).status, status, i)
        for i in (8, 10, 15, 20, 22, 26, 35, 36):
            changed = fields + [''] * 11
            changed[i] = 'HIDDEN'
            self.assertEqual(parse(changed).status, 'skip', i)
        for invalid in ('[Passwords]\n', 'a=#1#0%host%22%user#Font#0', 'Host HIDDEN\nUser qa',
                        'SubRep=other', 'a=#x#0%host#Font#0'):
            with self.assertRaises(ValueError):
                vi.parse_sources((header + invalid).encode())

    def test_tabby_routed_by_top_level_and_read_one_file(self):
        import vp_import as vi
        from unittest.mock import patch
        data = ('version: 8\nprofiles:\n  - type: ssh\n    name: Tab\n    group: east\n'
                '    options:\n      host: tab.example\n      user: ops\n      password: HIDDEN\n'
                'groups:\n  - id: east\n    name: Восток\n')
        path = self.book().legacy.with_name('looks-like.csv')
        path.parent.mkdir()
        path.write_bytes(b'\xef\xbb\xbf' + data.replace('\n', '\r\n').encode())
        with patch('subprocess.Popen', side_effect=AssertionError), patch('os.system', side_effect=AssertionError):
            fmt, rows = vi.read_sources(path)
        self.assertEqual(fmt, 'Tabby')
        self.assertEqual((rows[0].group, rows[0].endpoint.label), ('Восток', 'ops@tab.example'))
        self.assertNotIn('HIDDEN', repr(rows))
        for extra, expected in (('jumpHost: gateway', 'skip'), ('auth: publicKey', 'key'),
                                ('port: 65536', 'skip')):
            row = vi.parse_sources(data.replace('password: HIDDEN', extra).encode())[1][0]
            self.assertEqual(row.status, expected)
        for invalid in (b'encrypted: true\nconfig: HIDDEN', b'Host a\nUser qa\nprofiles: []',
                        b'profiles:\n  bad: HIDDEN\nHost a\nUser qa'):
            with self.assertRaises(ValueError) as exc:
                vi.parse_sources(invalid)
            self.assertNotIn('HIDDEN', str(exc.exception))

    def test_runtime_import_entry(self):
        from pathlib import Path
        import ast

        folder = Path(__file__).parent
        tree = ast.parse((folder / 'vp_import_ui.py').read_text('utf-8'))
        attrs = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        self.assertTrue({'destination', 'group_labels', 'format_name'} <= attrs)
        self.assertTrue(any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                            and n.func.id == 'read_sources' for n in ast.walk(tree)))

    def test_putty_malformed_and_duplicate_fields_abort_the_entire_file(self):
        import vp_import as vi
        prefix = 'REGEDIT4\n[HKEY_CURRENT_USER\\Software\\SimonTatham\\PuTTY\\Sessions\\one]\n'
        data = (prefix + '"Protocol"="ssh"\n"UserName"="ops"\n"HostName"="one"\n'
                '"PortNumber"=dword:00000016\n')
        for extra in ('"ProxyMethod"="HIDDEN"', '"hostname"="other"', '"PublicKeyFile"=dword:00000001',
                      '"ProxyHost"="HIDDEN"\n"ProxyHost"=""', '[-HKEY_CURRENT_USER\\Other]'):
            with self.subTest(extra=extra):
                with self.assertRaises(ValueError) as exc:
                    vi.parse_sources((data + extra).encode())
                self.assertNotIn('HIDDEN', str(exc.exception))
        for extra, expected in (('"DetachedCertificate"="HIDDEN"', 'key'),
                                ('"ProxyMethod"=dword:00000000\n"ProxyHost"="HIDDEN"\n'
                                 '"ProxyTelnetCommand"="HIDDEN"', 'new')):
            row = vi.parse_sources((data + extra).encode())[1][0]
            self.assertEqual(row.status, expected)
            self.assertNotIn('HIDDEN', repr(row))

    def test_empty_exports_and_ambiguous_line_breaks(self):
        import vp_import as vi
        for data in ('name,host,user,port,group\n', 'REGEDIT4\n', '[Bookmarks]\nSubRep=\n',
                     'name,host,user,port,group\na,h,u,,x\r', 'Host x\nUser qa\n#\x85HIDDEN'):
            with self.subTest(data=data), self.assertRaises(ValueError):
                vi.parse_sources(data.encode())
        fmt, rows = vi.parse_sources(b'name,host,user,port,group\n \nname,host,user,,g\n')
        self.assertEqual((fmt, rows[0].group), ('CSV', 'g'))

    def test_csv_name_cannot_change_format_or_trigger_tabby(self):
        import vp_import as vi
        from unittest.mock import patch
        data = b'name,host,user,port,group\nprofiles:,node,qa,,Team\nencrypted: false,box,qa,,Team'
        with patch.dict('sys.modules', {'vp_tabby': None}):
            fmt, rows = vi.parse_sources(data)
        self.assertEqual(fmt, 'CSV')
        self.assertEqual([r.name for r in rows], ['profiles:', 'encrypted: false'])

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

    def test_import_refuses_parent_links_and_nonlocal_mounts(self):
        import os
        import vp_import as vi
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        if os.name != 'posix':
            self.skipTest('Linux mount and dir_fd policy')
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            real = base / 'real'
            real.mkdir()
            target = real / 'export.csv'
            target.write_bytes(b'name,host,user,port,group\nA,a.example,u,,QA\n')
            self.assertEqual(vi.read_sources(target)[0], 'CSV')
            link = base / 'link'
            link.symlink_to(real, target_is_directory=True)
            with self.assertRaises(ValueError):
                vi.read_sources(link / target.name)
            with patch('vp_export.local_mount', side_effect=ValueError('not local')):
                with self.assertRaises(ValueError):
                    vi.read_sources(target)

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
                    # The only additional reads allowed are kernel mount metadata.
                    import re
                    inputs = [call.args[0] for call in op.call_args_list if not re.fullmatch(
                        r'/proc/self/(mountinfo|fdinfo/[0-9]+)', str(call.args[0]))]
                    self.assertEqual(inputs, [path])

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
