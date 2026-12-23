"""macOS updater contract, offline on the host and with native APFS in CI."""
import hashlib
import io
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'linux/desktop'))
import vp_updates as u

DATA = b'harmless disposable payload'
ARM = 'macos-arm64.dmg'
INTEL = 'macos-x86_64.dmg'
PUBLIC = 'b23f44920192393496594cffea47c3ab7711604d2166ea8d35b05d293ed8aa84'
SIG = {
    ARM: bytes.fromhex('96130556b0aa08d18f03ef0e42c4faffe174d32954348eedd8759b416df561b2'
                       'f3966329fe4a6fc3b88eba1a64cc087da38d0fdd869b666f6411182af274110c'),
    INTEL: bytes.fromhex('b6e96685b3e9f0e9852f32c2e2012c1a3f18f8639d02e0087cf4fdb12fd47d9a'
                         '9d785dc52cf2f0aa442e4b90c8c5f4ee3473878b0900439dbbd88be6d63cb80e')
}


def fixture(kind):
    tag = 'macos-v0.1.2-beta.1'
    name = 'Vulporyn-0.1.2-beta.1-' + kind
    url = u.BASE + tag + '/' + name
    return dict(tag_name=tag, prerelease=True, draft=False, assets=[
        dict(name=name, state='uploaded', size=len(DATA), digest='sha256:' + hashlib.sha256(DATA).hexdigest(),
             browser_download_url=url),
        dict(name=name+'.sig', size=64, state='uploaded', browser_download_url=url+'.sig')])


class MacUpdate(unittest.TestCase):
    def test_native_arch(self):
        for cpu, expected in [('arm64', ARM), ('x86_64', INTEL)]:
            with patch.object(sys, 'platform', 'darwin'), patch('platform.machine', return_value=cpu):
                self.assertEqual(u.package(), expected)

    def test_separate_beta_channel_and_asset(self):
        linux = dict(tag_name='v0.1.1', draft=False, prerelease=False, assets=[])
        for kind in (ARM, INTEL):
            row = fixture(kind)
            item = u.select([row, linux], '0.1.1', kind, True)
            self.assertTrue(item.signed)
            self.assertEqual(item.url, row['assets'][0]['browser_download_url'])
            self.assertEqual(item.tag, 'v0.1.2-beta.1')
            self.assertIsNone(u.select([row, linux], '0.1.2-beta.1', kind, True))
            self.assertIsNone(u.select([row, linux], '0.1.1', 'amd64.deb', True))
            self.assertIsNone(u.select(linux, '0.1.2-beta.1', kind))
            with self.assertRaises(u.UpdateError):
                u.select([row], '0.1.1', INTEL if kind == ARM else ARM, True)
            for bad in (dict(row, assets=row['assets'][:1]), dict(row, assets=row['assets']*2)):
                with self.assertRaises(u.UpdateError):
                    u.select([bad], '0.1.1', kind, True)

    def test_unsigned_dmg_cannot_reach_transport(self):
        item = u.Release('v0.1.2-beta.1', ARM, len(DATA), hashlib.sha256(DATA).hexdigest(), '')
        with tempfile.TemporaryDirectory() as work, patch.object(u, '_open', return_value=io.BytesIO(DATA)) as send:
            with self.assertRaises(u.UpdateError):
                u.fetch(item, Path(work), threading.Event(), lambda n: None)
            send.assert_not_called()

    @unittest.skipUnless(sys.platform == 'darwin', 'requires local APFS')
    def test_native_download(self):
        import subprocess
        import vp_update_install
        kind = u.package()
        item = u.select([fixture(kind)], '0.1.1', kind, True)
        self.assertGreater(u.tls_context().cert_store_stats()['x509_ca'], 0)
        with tempfile.TemporaryDirectory() as work, patch('vp_update_key.PUBLIC_KEY', PUBLIC):
            base = Path(work).resolve()
            folder = base / 'Загрузки DMG'
            folder.mkdir()
            link = base / 'link'
            link.symlink_to(folder)
            def save(path, signature, data=DATA):
                with patch.object(u, '_open', side_effect=[io.BytesIO(data), io.BytesIO(signature)]):
                    return u.fetch(item, path, threading.Event(), lambda n: None)
            for path, sig, content in [(link, SIG[kind], DATA), (folder, bytes(64), DATA),
                                       (folder, SIG[kind], DATA[::-1])]:
                with self.assertRaises(u.UpdateError):
                    save(path, sig, content)
                self.assertEqual(list(folder.iterdir()), [])
            saved = save(folder, SIG[kind])
            self.assertFalse(vp_update_install.eligible(saved))
            with self.assertRaises(u.UpdateError):
                save(folder, SIG[kind])
            self.assertEqual(saved.path.read_bytes(), DATA)
            self.assertTrue(subprocess.check_output(['/usr/bin/xattr', '-p', 'com.apple.quarantine', saved.path]))
            self.assertEqual(list(folder.iterdir()), [saved.path])
            print('VP_MAC_UPDATE_PASS', kind, 'signed DMG, quarantine, no overwrite, rejected tampering')

    def test_offline_signer_matches_client(self):
        if sys.platform == 'darwin':
            self.skipTest('maintainer-only tool, tested on signing host')
        sys.path.insert(0, str(ROOT / 'shared'))
        import sign_update
        for kind in (ARM, INTEL):
            item = u.Release('v0.1.2-beta.1', kind, 12, 'a'*64, '', True)
            self.assertEqual(sign_update.message(item.name, item.size, item.digest), u.message(item))
        with self.assertRaises(ValueError):
            sign_update.message('Vulporyn-0.1.2-macos-any.dmg', 1, 'f'*64)

    def test_frozen_crypto_is_bundle_local(self):
        import vp_darwin
        with tempfile.TemporaryDirectory() as work, patch.object(sys, 'frozen', True, create=True), \
                patch.dict(os.environ, VP_BUILD_CRYPTO='wrong.dylib'):
            contents = Path(work).resolve() / 'Space.app' / 'Contents'
            lib = contents / 'Frameworks' / 'libcrypto.3.dylib'
            lib.parent.mkdir(parents=True)
            exe = contents / 'MacOS' / 'Vulporyn'
            exe.parent.mkdir()
            exe.touch()
            with patch.object(sys, 'executable', str(exe)):
                with self.assertRaises(OSError):
                    vp_darwin.crypto_path()
                lib.touch()
                self.assertEqual(Path(vp_darwin.crypto_path()), lib)


if __name__ == '__main__':
    unittest.main()
