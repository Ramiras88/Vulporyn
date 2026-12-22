"""Offline Linux Desktop distribution tests. No installation or live SSH."""
import os
import re
import subprocess as sp
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / 'desktop'
VERSION, = re.findall(r'^VERSION = "([0-9.]+)"', (SRC/'vp_core.py').read_text('utf8'), re.M)


class Launch(unittest.TestCase):
    def test_direct_isolated_launch(self):
        entry = SRC / 'vulporyn'
        self.assertNotIn(b'/sh', entry.read_bytes().splitlines()[0], 'launcher still requires sh')
        with tempfile.TemporaryDirectory(prefix='Проверка запуска ') as tmp:
            link = Path(tmp) / 'vulporyn'
            link.symlink_to(entry)
            (Path(tmp) / 'sitecustomize.py').write_text('raise SystemExit(90)')
            env = dict(os.environ, PYTHONPATH=tmp, HOME=tmp, PATH='/missing', DISPLAY='')
            version = sp.check_output([link, '--version'], env=env, cwd=tmp, text=True, timeout=10)
            self.assertEqual(version.strip(), 'Vulporyn Desktop ' + VERSION)
            bad = sp.run([link, '--command', 'touch unexpected'], cwd=tmp, capture_output=True, timeout=10)
            self.assertNotEqual(bad.returncode, 0)
            self.assertFalse((Path(tmp) / 'unexpected').exists())


class Distribution(unittest.TestCase):
    def test_update_payload(self):
        import build
        expected = {p.name for p in SRC.glob('vp_*.py')} | {
            'vulporyn.py', 'jade.css', 'jade.png', 'suggestions.tsv'}
        self.assertCountEqual(build.MODULES, expected)
        self.assertTrue({'vp_updates.py', 'vp_updates_ui.py', 'vp_update_key.py',
                         'vp_update_install.py'} <= set(build.MODULES))
        bootstrap = (HERE / 'bootstrap.py').read_text('utf8')
        self.assertLess(bootstrap.index('capture()'), bootstrap.index('os.environ.pop'))
        self.assertIn(build.RUNTIME_SHA, (SRC / 'vp_update_install.py').read_text('utf8'))
        self.assertIn('ca-certificates', (HERE / 'build.py').read_text('utf8'))
        for lib in ('libssl.so.3', 'libcrypto.so.3'):
            self.assertIn(lib, (HERE / 'bootstrap.py').read_text('utf8'))
            self.assertIn(lib, (HERE / 'build.py').read_text('utf8'))

    def test_retry_payload(self):
        import build
        self.assertIn('vp_retry.py', build.MODULES)
        self.assertFalse({'test_retry.py', 'retry_smoke.py'} & set(build.MODULES))

    def test_export_payload(self):
        import build
        self.assertIn('vp_export.py', build.MODULES)
        self.assertFalse({'test_export.py', 'export_smoke.py'} & set(build.MODULES))

    def test_suggest_payload(self):
        import build
        self.assertTrue({'vp_suggest.py', 'suggestions.tsv'} <= set(build.MODULES))
        self.assertFalse({'suggest_smoke.py', 'test_suggest.py'} & set(build.MODULES))
        lines = (SRC / 'suggestions.tsv').read_text('utf8').splitlines()
        commands = []
        for row in lines:
            command, hint = row.split('\t')
            self.assertRegex(command, r'^[A-Za-z0-9][A-Za-z0-9 -]{1,62}$')
            self.assertTrue(hint.isprintable() and 0 < len(hint) <= 48)
            commands.append(command)
        self.assertEqual(len(commands), len(set(commands)))
        self.assertIn('docker compose logs', commands)

    def test_fix_payload(self):
        import build
        self.assertIn('vp_fix.py', build.MODULES)
        self.assertFalse({'fix_smoke.py', 'test_fix.py'} & set(build.MODULES))

    def test_import_payload(self):
        import build
        self.assertTrue({'vp_import.py', 'vp_import_ui.py'} <= set(build.MODULES))
        self.assertFalse({'config', 'ssh-profiles.v1', 'import_smoke.py', 'test_import.py'} & set(build.MODULES))

    def test_commands_payload(self):
        import build
        expected = {p.name for p in SRC.glob('vp_commands*.py')}
        self.assertIn('vp_commands.py', expected)
        self.assertTrue(expected <= set(build.MODULES))
        self.assertNotIn('commands.v1', build.MODULES)
        self.assertFalse(any('test' in name or 'smoke' in name for name in build.MODULES))

    def test_edit_payload(self):
        import build
        self.assertTrue({'vp_edit.py', 'vp_edit_ui.py'} <= set(build.MODULES))
        self.assertGreaterEqual(tuple(map(int, build.VERSION.split('.'))), (0, 0, 47))

    def test_search_payload(self):
        import build
        self.assertGreaterEqual(tuple(map(int, build.VERSION.split('.'))), (0, 0, 45))
        self.assertTrue({'vp_search.py', 'vp_search_ui.py'} <= set(build.MODULES))
        self.assertFalse(any('test' in name or 'smoke' in name for name in build.MODULES))

    def test_log_payload(self):
        import build
        self.assertIn('vp_logs.py', build.MODULES)
        self.assertNotIn('log-mode', build.MODULES)

    def test_session_payload(self):
        import build
        self.assertTrue({'vp_sessions.py', 'vp_sessions_ui.py'} <= set(build.MODULES))
        self.assertFalse(any('smoke' in name for name in build.MODULES))

    def test_workspace_payload(self):
        import build
        self.assertTrue({'vp_workspaces.py', 'vp_spaces_ui.py'} <= set(build.MODULES))

    def check_desktop_modules(self, tree):
        import build
        expected = {p.name for p in SRC.glob('vp_*.py')} | {
            'vulporyn.py', 'jade.css', 'jade.png', 'suggestions.tsv'}
        self.assertCountEqual(build.MODULES, expected)
        for module in sorted(expected):
            self.assertEqual((tree/'usr/share/vulporyn'/module).read_bytes(), (SRC/module).read_bytes())
        self.assertEqual((tree/'usr/share/doc/vulporyn/LICENSE').read_bytes(),
                         (HERE.parents[1]/'LICENSE').read_bytes())
        self.assertFalse(any(tree.rglob('workspaces.v1')))
        self.assertFalse(any(tree.rglob('commands.v1')))
        self.assertFalse(any(tree.rglob('session-view')))
        self.assertFalse(any(tree.rglob('*_smoke.py')))

    def test_deb_menu(self):
        import configparser
        entry = configparser.ConfigParser(interpolation=None)
        entry.read(HERE / 'vulporyn.desktop', encoding='utf8')
        self.assertIn('Desktop Entry', entry, 'no menu launcher')
        item = entry['Desktop Entry']
        self.assertEqual(item['Exec'], 'vulporyn')
        self.assertFalse(item.getboolean('Terminal'))
        self.assertEqual(item['Icon'], 'vulporyn')
        self.assertEqual(item['StartupWMClass'], 'Vulporyn')
        self.assertIn('TerminalEmulator;', item['Categories'])
        sp.run(['desktop-file-validate', HERE / 'vulporyn.desktop'], check=True)
        with tempfile.TemporaryDirectory(prefix='Test package ') as tmp:
            out = Path(tmp) / 'packages'
            self.build(out)
            deb, = out.glob('*.deb')
            info = sp.check_output(['dpkg-deb', '-f', deb], text=True)
            for field in ['Package: vulporyn', 'Version: ' + VERSION, 'Architecture: amd64',
                          'python3-gi', 'gir1.2-vte-2.91', 'openssh-client', 'ca-certificates']:
                self.assertIn(field, info)
            root = Path(tmp) / 'unpacked'
            sp.run(['dpkg-deb', '-R', deb, root], check=True)
            self.check_desktop_modules(root)
            self.assertEqual({p.name for p in (root/'DEBIAN').iterdir()}, {'control'})
            self.assertEqual((root/'usr/share/applications/vulporyn.desktop').read_bytes(),
                             (HERE/'vulporyn.desktop').read_bytes())
            icon = root/'usr/share/icons/hicolor/128x128/apps/vulporyn.png'
            self.assertEqual(icon.read_bytes(), (SRC/'jade.png').read_bytes())
            link = root/'usr/bin/vulporyn'
            self.assertTrue(link.resolve().is_relative_to(root))
            sp.run([link, '--check'], check=True, timeout=15)
            self.assertEqual(sp.check_output([link, '--version'], text=True).strip(),
                             'Vulporyn Desktop ' + VERSION)
            self.assertFalse(any(root.rglob('test_*')))
            self.assertFalse(any(root.rglob('*.pyc')))
            self.assertFalse(any(root.rglob('*.sh')))
            expected = deb.read_bytes()
            self.assertNotEqual(self.build(out, check=False).returncode, 0)
            self.assertEqual(deb.read_bytes(), expected)

    @unittest.skipUnless(os.environ.get('VP_RUNTIME'), 'provide VP_RUNTIME and its adjacent runtime.LICENSE')
    def test_portable(self):
        runtime = Path(os.environ['VP_RUNTIME']).resolve()
        with tempfile.TemporaryDirectory(prefix='Проверка AppImage ') as tmp:
            out = Path(tmp) / 'packages'
            build = self.build(out, '--runtime', runtime, check=False)
            self.assertEqual(build.returncode, 0, build.stderr.decode(errors='replace'))
            image, = out.glob('*.AppImage')
            self.assertTrue(os.access(image, os.X_OK))
            self.assertEqual(image.read_bytes()[:runtime.stat().st_size], runtime.read_bytes())
            self.assertEqual(image.read_bytes()[runtime.stat().st_size:][:4], b'hsqs')
            env = dict(os.environ, HOME=tmp, PYTHONHOME='/missing', PYTHONPATH=tmp)
            (Path(tmp)/'sitecustomize.py').write_text('raise SystemExit(90)')
            version = sp.check_output([image, '--version'], cwd=tmp, env=env, text=True, timeout=30)
            self.assertEqual(version.strip(), 'Vulporyn Desktop ' + VERSION)
            sp.run([image, '--appimage-extract'], cwd=tmp, check=True, stdout=sp.DEVNULL, timeout=60)
            tree = Path(tmp)/'squashfs-root'
            self.check_desktop_modules(tree)
            sp.run([tree/'AppRun', '--check'], check=True, timeout=15)
            self.assertEqual((tree/'AppRun').read_bytes()[:4], b'\x7fELF')
            self.assertEqual((tree/'.DirIcon').read_bytes(), (SRC/'jade.png').read_bytes())
            self.assertEqual((tree/'vulporyn.desktop').read_bytes(), (HERE/'vulporyn.desktop').read_bytes())
            self.assertTrue((tree/'usr/bin/python3.12').is_file())
            self.assertTrue((tree/'usr/lib/libvte-2.91.so.0').is_file())
            for name in ('libssl.so.3', 'libcrypto.so.3'):
                self.assertTrue((tree/'usr/lib'/name).is_file())
            import ssl
            trust = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            trust.load_verify_locations(cafile=str(tree/'usr/share/vulporyn/mozilla.pem'))
            self.assertGreater(trust.cert_store_stats()['x509_ca'], 0)
            self.assertFalse(any(tree.rglob('*.pyc')))
            self.assertFalse(any(tree.rglob('*.sh')))
            self.assertFalse(any(tree.rglob('ssh-profiles.v1')))
            for path in tree.rglob('*'):
                self.assertTrue(path.resolve(strict=True).is_relative_to(tree))
            self.assertEqual(sp.check_output([tree/'AppRun', '--version'], text=True).strip(), version.strip())
            bad = Path(tmp)/'invalid'
            bad.write_bytes(runtime.read_bytes() + b'X')
            rejected = self.build(Path(tmp)/'bad-output', '--runtime', bad, check=False)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn(b'SHA256', rejected.stderr)
            self.assertFalse((Path(tmp)/'bad-output').exists())

    def build(self, out, *options, check=True):
        self.assertTrue((HERE/'build.py').is_file(), 'missing distribution builder')
        return sp.run(['/usr/bin/python3', '-IB', HERE/'build.py', out, *options],
                      check=check, stderr=None if check else sp.PIPE, timeout=160)


if __name__ == '__main__':
    unittest.main()