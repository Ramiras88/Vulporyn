"""Offline release-tool tests, never use a real signing key."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sign_update as s


class Signing(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.asset = self.folder / 'Vulporyn-1.10.0-win64-Lite.zip'
        self.data = b'Test fixture, not a package.'
        self.asset.write_bytes(self.data)
        self.sha = hashlib.sha256(self.data).hexdigest()
        self.key = Ed25519PrivateKey.generate()
        self.pub = self.key.public_key()

    def test_domain_and_hash(self):
        for suffix in ('win64-Lite.zip', 'amd64.deb', 'x86_64.AppImage', 'linux-desktop.tar.gz'):
            for version, channel in [('1.10.0', 'stable'), ('2.0.0-rc.3', 'prerelease')]:
                name = f'Vulporyn-{version}-{suffix}'
                msg = s.message(name, len(self.data), self.sha)
                self.assertEqual(msg, (f'Vulporyn-Update-v1\n{channel}\nv{version}\n{name}\n'
                                       f'{len(self.data)}\n{self.sha}\n').encode('ascii'))
        for bad in ['bad.zip', '../'+self.asset.name, self.asset.name+'\n',
                    self.asset.name.replace('1.10.0', '01.1.0'), self.asset.name+'.sig']:
            with self.assertRaises(ValueError):
                s.message(bad, 2, self.sha)

    def test_detached_and_collision(self):
        sig = s.sign(self.asset, self.sha, self.key, self.pub)
        self.assertEqual(sig.name, self.asset.name + '.sig')
        self.assertEqual(sig.stat().st_size, 64)
        s.verify(self.asset, self.pub)
        with self.assertRaises(FileExistsError):
            s.sign(self.asset, self.sha, self.key, self.pub)
        self.asset.write_bytes(self.data[::-1])
        with self.assertRaises(InvalidSignature):
            s.verify(self.asset, self.pub)

    def test_no_sign_on_wrong_pin_or_input(self):
        with self.assertRaises(ValueError):
            s.sign(self.asset, '0' * 64, self.key, self.pub)
        with self.assertRaises(ValueError):
            s.sign(self.asset, self.sha, Ed25519PrivateKey.generate(), self.pub)
        self.assertEqual(list(self.folder.iterdir()), [self.asset])

    @unittest.skipUnless(os.name == 'nt' and os.environ.get('VP_TEST_DPAPI') == '1',
                         'explicit disposable user-protected key only')
    def test_protected_roundtrip(self):
        folder = self.folder / 'keys'
        pin = self.folder / 'pin.py'
        s.create(folder, pin)
        key = s.unlock(folder, s.pin(pin))
        self.assertNotIn(key.private_bytes_raw(), (folder / s.BLOB).read_bytes())
        self.assertEqual(key.public_key().public_bytes_raw(), s.pin(pin).public_bytes_raw())
        with self.assertRaises(FileExistsError):
            s.create(folder, self.folder / 'pin2.py')
        self.assertFalse((self.folder / 'pin2.py').exists())
        with self.assertRaises(ValueError):
            s.unlock(folder, self.pub)
        s.sign(self.asset, self.sha, key, s.pin(pin))
        s.verify(self.asset, s.pin(pin))


if __name__ == '__main__':
    unittest.main()
