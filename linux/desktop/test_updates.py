"""Offline, synthetic, GTK-free update contract."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

try:
    import vp_updates as u
except ModuleNotFoundError as e:
    if e.name != 'vp_updates':
        raise
    u = None


DATA = b'fixture' * 12000
TAR = 'linux-desktop.tar.gz'


def release(tag='v1.10.0', kind=TAR, **changes):
    name = f'Vulporyn-{tag[1:]}-{kind}'
    url = f'https://github.com/Ramiras88/Vulporyn/releases/download/{tag}/{name}'
    asset = dict(name=name, state='uploaded', size=len(DATA), browser_download_url=url,
                 digest='sha256:' + hashlib.sha256(DATA).hexdigest())
    return dict(dict(tag_name=tag, prerelease='-' in tag, draft=False, assets=[asset]), **changes)


class Transport(unittest.TestCase):
    def setUp(self):
        self.cancel = threading.Event()
        self.release = u.select(release(), '0.1.0', TAR)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def test_api(self):
        self.assertTrue(hasattr(u, 'check'))
        for pre, suffix in [(False, '/latest'), (True, '?per_page=30')]:
            body = json.dumps([release()] if pre else release()).encode()
            with patch.object(u, '_open', return_value=io.BytesIO(body)) as fetch:
                self.assertEqual(u.check('1.0.0', TAR, pre, self.cancel), self.release)
                self.assertEqual(fetch.call_args.args[0], u.API + suffix)

    def test_redacted_offline_and_size(self):
        with patch.object(u, '_open', side_effect=OSError('private')):
            with self.assertRaisesRegex(u.UpdateError, '^Нет связи с GitHub$'):
                u.check('0.1.0', TAR, False, self.cancel)
        for data in [b'!', b' ' * (2 * 1024**2) + json.dumps(release()).encode()]:
            with patch.object(u, '_open', return_value=io.BytesIO(data)), self.assertRaises(u.UpdateError):
                u.check('0.1.0', TAR, False, self.cancel)

    def test_redirect(self):
        host = 'release-assets.githubusercontent.com'
        self.assertEqual(u.redirect('https://' + host + '/file?abc'), (host, '/file?abc'))
        for url in ['https://evil/', 'http://'+host, 'https://x@'+host, 'https://'+host+':444/',
                    'https://'+host+'.evil/', 'https://'+host+'/\r\nx', '//'+host, None]:
            with self.assertRaises(u.UpdateError):
                u.redirect(url)

    def download(self, data, progress=lambda _: None):
        self.assertTrue(hasattr(u, 'download'))
        with patch.object(u, '_open', return_value=io.BytesIO(data)):
            return u.download(self.release, self.folder, self.cancel, progress)

    def test_download(self):
        seen = []
        result = self.download(DATA, seen.append)
        self.assertEqual(result.read_bytes(), DATA)
        self.assertEqual(seen[-1], 100)
        self.assertFalse(result.stat().st_mode & 0o111)
        result.write_bytes(b'old')
        with self.assertRaises(u.UpdateError):
            self.download(DATA)
        self.assertEqual(result.read_bytes(), b'old')
        self.assertEqual(list(self.folder.iterdir()), [result])

    def test_abort(self):
        for data in [DATA[:-1], DATA+b'!', DATA[:-1]+b'!']:
            with self.assertRaises(u.UpdateError):
                self.download(data)
            self.assertEqual(list(self.folder.iterdir()), [])
        with self.assertRaises(u.UpdateError):
            self.download(DATA, lambda _: self.cancel.set())
        self.assertTrue(self.cancel.is_set())
        self.assertEqual(list(self.folder.iterdir()), [])


class Preferences(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'updates.v1'
        self.assertTrue(hasattr(u, 'Settings'), 'no persistent update settings')

    def test_default_and_portable(self):
        for path in (None, self.path):
            store = u.Settings(path)
            self.assertFalse(store.read().auto or store.read().pre)
            self.assertIsNone(store.reserve(100000))
        portable = u.Settings(None)
        portable.change(auto=True, pre=True)
        self.assertFalse(portable.read().auto)
        self.assertTrue(portable.read().pre)
        self.assertIsNone(portable.reserve(100000))
        self.assertFalse(self.path.exists())

    def test_attempt_across_windows(self):
        a, b = u.Settings(self.path), u.Settings(self.path)
        a.change(auto=True, skip='v1.10.0')
        self.assertEqual(a.reserve(100000).last, 100000)
        b.change(pre=True)
        self.assertEqual(a.read().skip, 'v1.10.0')
        self.assertIsNone(b.reserve(186399))
        self.assertIsNone(a.reserve(1))
        self.assertTrue(b.reserve(186400).pre)
        self.assertIsNone(u.Settings(self.path).reserve(186400))

    def test_fail_closed(self):
        store = u.Settings(self.path)
        for raw in [b'!', b'{"auto":1}', b'{"auto":true,"last":"0"}']:
            self.path.write_bytes(raw)
            self.assertFalse(store.read().auto)
            self.assertIsNone(store.reserve(100000))
            self.assertEqual(self.path.read_bytes(), raw)
        self.path.unlink()
        store.change(auto=True)
        with patch('vp_core._atomic_setting', side_effect=OSError):
            self.assertIsNone(store.reserve(100000))
        self.assertEqual(store.read().last, 0)


class Integration(unittest.TestCase):
    def test_chevron(self):
        import ast
        source = Path(__file__).with_name('vulporyn.py').read_text('utf8')
        tree = ast.parse(source)
        desktop = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'Desktop')
        menu = next(n for n in desktop.body if isinstance(n, ast.FunctionDef) and n.name == 'menu')
        self.assertIn('Обновления…', [n.value for n in ast.walk(menu) if isinstance(n, ast.Constant)])
        self.assertIn('from vp_updates_ui import', source)

    def test_only_clean_exit(self):
        import ast
        module = ast.parse(Path(__file__).with_name('vulporyn.py').read_text('utf8'))
        run = next((f for f in module.body if isinstance(f, ast.FunctionDef) and f.name == 'run_desktop'), None)
        self.assertIsNotNone(run, 'missing normal-loop exit gate')
        from types import SimpleNamespace
        from unittest.mock import Mock
        gtk = Mock()
        ns = {'Gtk': gtk}
        exec(compile(ast.Module(body=[run], type_ignores=[]), '<loop>', 'exec'), ns)
        for closed, clean, exception in [(False, False, None), (True, False, None),
                                          (True, True, KeyboardInterrupt), (True, True, None)]:
            ui = Mock()
            app = SimpleNamespace(closed=closed, clean_exit=clean, shutdown=Mock(), updates=ui)
            gtk.main.side_effect = exception
            if exception:
                with self.assertRaises(exception):
                    ns['run_desktop'](app)
            else:
                ns['run_desktop'](app)
            app.shutdown.assert_called_once()
            self.assertEqual(ui.apply_on_exit.call_count, int(clean and not exception))


class Updates(unittest.TestCase):
    def test_select(self):
        self.assertIsNotNone(u, 'missing update selection')
        self.assertEqual(u.select(release(), '1.9.9', TAR).tag, 'v1.10.0')
        self.assertIsNone(u.select(release(), '1.10.0', TAR))
        self.assertIsNone(u.select(release(), '2.0.0', TAR))
        self.assertEqual(u.package(Path('/usr/share/vulporyn')), 'amd64.deb')
        self.assertEqual(u.package(Path('/src')), TAR)

    def test_channels(self):
        order = ['v1.0.0-alpha.2', 'v1.0.0-beta.3', 'v1.0.0-rc.2', 'v1.0.0-rc.10', 'v1.0.0']
        self.assertEqual(sorted(reversed(order), key=u.version), order)
        rows = [release(t) for t in reversed(order[:-1])] + [release('v2.0.0', draft=True)]
        self.assertEqual(u.select(rows, '0.1.0', TAR, True).tag, order[-2])
        for row in [release(order[0]), release(draft=True), release('v1.2'), release('v01.2.3'),
                    release('v1.2.3-rc.1', prerelease=False), release(prerelease=0), {}]:
            with self.assertRaises(u.UpdateError):
                u.select(row, '0.1.0', TAR)

    def test_fail_closed(self):
        for field, value in [('name', '../a'), ('digest', None), ('digest', 'sha256:'+'x'*64),
                             ('state', 'open'), ('size', True), ('size', 0), ('size', 268435457),
                             ('browser_download_url', 'https://github.com/elsewhere')]:
            row = release()
            row['assets'][0][field] = value
            with self.assertRaises(u.UpdateError):
                u.select(row, '0.1.0', TAR)
        for bad in [None, [], 'oops']:
            with self.assertRaises(u.UpdateError):
                u.select(release(assets=bad), '0.1.0', TAR)

    def test_summary(self):
        notes = u.select(release(body='## Info\n[doc](https://example.org)\x00\u202e **ok**\n'+'z'*900), '1.0.0', TAR).notes
        self.assertIn('Info', notes)
        self.assertIn('ok', notes)
        self.assertLessEqual(len(notes), 400)
        for bad in ['https:', '\x00', '\u202e', '**']:
            self.assertNotIn(bad, notes)


def signed_release(kind=TAR):
    row = release('v0.2.0-rc.3', kind)
    asset = row['assets'][0]
    asset.update(size=len(SAMPLE), digest='sha256:' + hashlib.sha256(SAMPLE).hexdigest())
    row['assets'].append(dict(name=asset['name'] + '.sig', size=64, state='uploaded',
                              browser_download_url=asset['browser_download_url'] + '.sig'))
    return row


SAMPLE = b'VP test only, never install\n'


class Signed(unittest.TestCase):
    def test_exact_signature_asset(self):
        for malformed in [dict(size=True), dict(size=64.0), dict(size=63), dict(state='pending'),
                          dict(browser_download_url='https://example.org/'), None]:
            row = signed_release()
            if malformed is None:
                row['assets'].append(row['assets'][-1])
            else:
                row['assets'][-1].update(malformed)
            with self.assertRaises(u.UpdateError):
                u.select([row], '0.1.0', TAR, True)
        self.assertTrue(u.select([signed_release()], '0.1.0', TAR, True).signed)
        self.assertFalse(u.select(release(), '0.1.0', TAR).signed)

    def test_bad_signature_never_published(self):
        item = u.select([signed_release()], '0.1.0', TAR, True)
        for sig in (b'', bytes(63), bytes(64), bytes(65), bytes.fromhex(SIGNATURES[TAR])):
            with tempfile.TemporaryDirectory() as tmp, patch.object(
                    u, '_open', side_effect=[io.BytesIO(SAMPLE), io.BytesIO(sig)]):
                with self.assertRaises(u.UpdateError):  # also: test key is NOT the release key
                    u.download(item, Path(tmp), threading.Event(), lambda n: None)
                self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_signed_download(self):
        for kind, signature in SIGNATURES.items():
            sig = bytes.fromhex(signature)
            item = u.select([signed_release(kind)], '0.1.0', kind, True)
            with tempfile.TemporaryDirectory() as tmp, patch('vp_update_key.PUBLIC_KEY', TEST_PUBLIC), \
                    patch.object(u, '_open', side_effect=[io.BytesIO(SAMPLE), io.BytesIO(sig)]) as fetch:
                self.assertTrue(hasattr(u, 'fetch'))
                saved = u.fetch(item, Path(tmp), threading.Event(), lambda n: None)
                self.assertEqual([call.args[0] for call in fetch.call_args_list], [item.url, item.url + '.sig'])
                self.assertEqual(saved.path.read_bytes(), SAMPLE)
                self.assertEqual(saved.signature, sig)
                self.assertFalse(saved.path.stat().st_mode & 0o111)
                for field in [dict(tag='v0.2.0'), dict(kind='amd64.deb' if kind == TAR else TAR),
                              dict(size=1), dict(digest='0'*64), dict(signed=False)]:
                    with self.assertRaises(u.UpdateError):
                        u.verify(u.replace(item, **field), sig)


# Public-only, disposable cross-client fixtures. Never use for releases.
TEST_PUBLIC = '51017174299e61f136df04974dca57ca35ca20c12d45ddc09a1b5f19ee99491d'
SIGNATURES = {
    'x86_64.AppImage': '0ccda8c29062a09012146287761b093d1dc1cca5468b910ef714aa48cacd509f251a2fb0b8b524441c5ed9a9822c6ce8203eb0dfab74251bba21bf4e50c15c07',
    'amd64.deb': '6e1bf31f5607a738a0cbb3e9219709ee9cfc20cc940c8b8784e4910e6933326d0cfac77c7fd7e050c6a7efb312892d0e6233ab8a95b8ed070ac4898920905804',
    'linux-desktop.tar.gz': '343bd967e1c7b6543aade3161e6c393de2f48885f0fae2e68da24e27778e97395ef2cbac27971e1d407ff1577e365cebe5d1ba1f10e0c7aaebbc43b5e77ae40c',
}
