"""Synthetic, headless SSH catalog checks. Never open a terminal or a network connection."""

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from vp_core import ENVIRONMENTS, Endpoint, SSHBook, SSHProfile, ssh_details


class Catalog(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'hosts'
        self.book = SSHBook(self.path)
        self.web = SSHProfile(Endpoint.parse('ops@web.example'), 'Web', 'QA', favorite=True,
                              tags=('Web',), environment='prod')

    def test_quick_connect_keeps_prod_guard_for_equivalent_addresses(self):
        guarded = replace(self.web, guard=True)
        self.book.save(guarded)
        self.book.save(replace(self.web, endpoint=Endpoint.parse('ops@web.example:2222')))
        book = SSHBook(self.path)
        for query in ('ops@WEB.example', 'ops@Web.Example:22', 'ops@web.example:00022'):
            with self.subTest(query=query):
                self.assertEqual(book.choices(query)[0].for_session(), guarded)
                self.assertEqual(book.choices(query, environment='dev'), [])
        self.assertFalse(book.choices('ops@web.example:2222')[0].guard)
        self.assertEqual(book.choices('OPS@WEB.example:22')[0].endpoint.user, 'OPS')

    def test_local_metadata(self):
        self.book.save(self.web)
        before = self.book.snapshot
        self.assertEqual(tuple(ENVIRONMENTS), ('', 'prod', 'test', 'dev', 'home'))
        p = SSHBook(self.path).items[0]
        self.assertEqual((p.note, p.guard, p.last_seen), ('', False, 0))
        text = '  <i>Не команда</i>\n$(exit) ⚙️😀  '
        updated = replace(p, note=text, guard=True, last_seen=9999999999)
        home = SSHProfile(Endpoint.parse('me@web.example'), environment='home', note='😀' * 256)
        self.book.save(updated, p)
        self.book.save(home)
        self.assertEqual(SSHBook(self.path).items, [home, updated])
        self.assertEqual(self.book.choices(environment='home'), [home])
        self.assertEqual(updated.commands('socket'), p.commands('socket'))
        self.assertEqual(self.book.find('команда'), [])
        for output in (repr(updated), ssh_details(updated, ready=True, ended=False)):
            self.assertNotIn('команда', output)
            self.assertNotIn('9999999999', output)
        self.book.remove(home)
        self.book.save(p, updated)
        self.assertEqual(self.book.snapshot, before)

    def test_recents(self):
        a = replace(self.web, guard=True, note='private')
        b = replace(self.web, endpoint=Endpoint.parse('dev@web.example'), favorite=False)
        c = SSHProfile(Endpoint.parse('unused'))
        for p in (a, b, c):
            self.book.save(p)
        stale = SSHBook(self.path)
        before = self.book.snapshot
        self.assertTrue(hasattr(self.book, 'record_login'))
        for wrong in (replace(a, name='other'), replace(a, auth='password'),
                      replace(a, endpoint=Endpoint.parse('ops@web.example:2222'))):
            self.assertFalse(self.book.record_login(wrong, 5))
        self.assertFalse(self.book.choices(recent=True))
        self.assertEqual(self.book.snapshot, before)
        self.assertTrue(self.book.record_login(a.for_session(), 1))
        self.assertTrue(self.book.record_login(b, 2))
        latest = [replace(b, last_seen=2), replace(a, last_seen=1)]
        self.assertEqual(SSHBook(self.path).choices(recent=True), latest)
        self.assertEqual(self.book.choices('#web', True, 'QA', tag='web', environment='prod',
                                           opened={a.endpoint.identity}, recent=True), latest[1:])
        self.assertEqual(self.book.choices('unused', recent=True), [])
        self.assertEqual(self.book.choices('new@host', recent=True), [])
        with self.assertRaises(ValueError):
            stale.save(replace(a, note='stale'), a)
        self.assertEqual(SSHBook(self.path).choices(recent=True), latest)
        self.book.clear_recent()
        self.assertEqual(self.book.snapshot, before)
        self.book.record_login(a, 3)
        old = self.book.choices(recent=True)[0]
        moved = replace(old, endpoint=Endpoint.parse('ops@other'))
        self.book.save(moved, old)
        self.assertEqual(SSHBook(self.path).items, [c, b, replace(moved, last_seen=0)])

    def test_recents_do_not_invalidate_retry(self):
        from vp_retry import allowed, consent

        key = self.path.with_name('dummy')
        key.touch()
        p = consent(replace(self.web, auth='key', key=str(key)))
        self.book.save(replace(p, note='private', last_seen=1234))
        self.assertTrue(allowed(p, self.path))
        self.assertFalse(allowed(replace(p, guard=True), self.path))

    def test_portable(self):
        import vp_portable as vp

        p = replace(self.web, guard=True, last_seen=1234, note='Ж\n😀', color='jade')
        self.book.save(p)
        before = self.book.snapshot
        for mask in (1, 3):
            copied = vp.export(self.book, None, 'inline', 'row', 'text', mask).items[0]
            self.assertEqual((copied.guard, copied.environment, copied.last_seen, copied.note),
                             (True, 'prod', 0, ''))
        header = b'VPD1\t0\t0\t1\t0\n'
        row = b'H\tWeb\tops@web.example\tQA\t0\t1\t1\tWeb'
        data = header + row + b'\td0960af09f9880\t1\t1234\n'
        self.assertEqual(vp.encode(vp.State((p,))), data)
        self.assertEqual(vp.decode(data).items, (p,))
        home = header + row.replace(b'1\tWeb', b'4\tWeb') + b'\n'
        self.assertEqual(vp.decode(home).items[0].environment, 'home')
        self.assertEqual(vp.encode(vp.decode(home)), home)
        for suffix in (b'', b'\t', b'\t1\t0\t', b'\t2\t0', b'6\t1\t0', b'FF\t1\t0',
                       b'ff\t1\t0', b'61 62\t1\t0', b'0d0a\t1\t0', b'61' * 513 + b'\t1\t0',
                       b'\t0\t01', b'\t0\t-1', b'\t0\t', b'\t0\t10000000000'):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                vp.decode(header + row + b'\t' + suffix + b'\n')
        with self.assertRaises(ValueError):
            vp.decode(home[:-1] + b'\t\t1\t0\n')
        folder = self.path.with_name('copy')
        vp.create(folder, vp.State((p,)), None)
        sess = vp.attach(folder, None)
        book, stale = sess.book(), sess.book()
        book.record_login(p, 5678)
        with self.assertRaises(ValueError):
            stale.clear_recent()
        edited = replace(book.items[0], note='другое')
        book.save(edited, book.items[0])
        sess.close()
        self.assertEqual(vp.attach(folder, None).state.items, (edited,))
        self.assertEqual(self.book.path.read_bytes(), before)

    def test_import_never_projects_private_metadata(self):
        import vp_import as vi

        p = replace(self.web, guard=True, note='private', last_seen=1234)
        self.book.save(p)
        before = self.book.snapshot
        for column in ('note', 'guard', 'last_seen'):
            with self.assertRaises(ValueError):
                vi.parse_sources(f'name,host,user,port,group,{column}\nX,y,u,,a,private'.encode())
        fmt, rows = vi.parse_sources(b'Host test\n  User dev\n  # note=private\n')
        preview = vi.Preview(self.book, rows, fmt)
        self.assertEqual(self.book.path.read_bytes(), before)
        item, = preview.save(0)
        self.assertEqual((item.note, item.guard, item.last_seen), ('', False, 0))
        self.assertEqual(SSHBook(self.path).items, [p, item])

    def test_strict_metadata(self):
        self.book.save(self.web)
        self.assertTrue(hasattr(self.web, 'note'))
        data = json.loads(self.book.snapshot)
        fields: list[tuple[str, object]] = [('note', v) for v in (1, None, '😀' * 256 + 'x', '\r\n', '\ud800', '\0', '\t',
                  '\x7f', '\x80', '\x9f', '\u061c', '\u200e', '\u200f', '\u2028', '\u2029',
                  '\u202a', '\u202e', '\u2066', '\u2069')]
        fields += [('guard', 1), ('guard', '1'), ('last_seen', True), ('last_seen', -1),
                   ('last_seen', 10000000000), ('last_seen', '1'), ('last_seen', 1.0)]
        for k, v in fields:
            with self.subTest(field=k, value=v):
                row = dict(data['items'][0], **{k: v})
                blob = json.dumps(dict(data, items=[row])).encode()
                self.book.path.write_bytes(blob)
                with self.assertRaises(ValueError):
                    SSHBook(self.path)
                self.assertEqual(self.book.path.read_bytes(), blob)
        for env in ('', 'home', 'test', 'dev'):
            with self.assertRaises(ValueError):
                replace(self.web, environment=env, guard=True)
