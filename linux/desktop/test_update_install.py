"""Offline AppImage transaction. Only inert bytes in a fresh private directory."""
from dataclasses import replace
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from test_updates import SAMPLE, TEST_PUBLIC, SIGNATURES, signed_release
import vp_updates as u
from vp_core import VERSION
try:
    import vp_update_install as install
except ModuleNotFoundError as e:
    if e.name != 'vp_update_install':
        raise
    install = None

KIND = 'x86_64.AppImage'
OLD = b'old inert test content'


def saved(folder, kind=KIND):
    offer = u.select([signed_release(kind)], '0.1.0', kind, True)
    with patch.object(u, '_open', side_effect=[io.BytesIO(SAMPLE), io.BytesIO(bytes.fromhex(SIGNATURES[kind]))]):
        return u.fetch(offer, folder, threading.Event(), lambda n: None)


class Evidence(unittest.TestCase):
    def test_environment_is_not_identity(self):
        self.assertIsNotNone(install, 'no verified AppImage identity')
        with patch.dict(os.environ, APPDIR='/tmp/.mount_fake', APPIMAGE='/tmp/Vulporyn.AppImage'):
            self.assertIsNone(install.capture())
            self.assertIsNone(install._running)

    def test_mounted_identity(self):
        # Observed in Mint with the pinned type-2 runtime; not fuse.AppImage.
        root = '/tmp/.mount_VulporABC123'
        name = 'Vulporyn-0.1.0-x86_64.AppImage'
        row = (f'488 29 0:62 / {root} ro,nosuid,nodev,relatime shared:578 - '
               f'fuse.{name} {name} ro,user_id=1000,group_id=1000').encode()
        for change, expected in (({}, True), ({b'fuse.': b'ext4.'}, False),
                                 ({b' ro,': b' rw,'}, False), ({b'user_id=1000': b'user_id=1001'}, False),
                                 ({b'488 ': b'489 '}, False), ({b'.mount_': b'.other_'}, False),
                                 ({b' Vulporyn-': b' Other-'}, False)):
            sample = row.replace(*next(iter(change.items()))) if change else row
            self.assertEqual(install._mount_matches(sample, 488, root, name, 1000), expected)
        self.assertFalse(install._mount_matches(row, 488, root, 'Vulporyn.AppImage', 1000))

    def test_require_bootstrap_and_image(self):
        self.assertTrue(hasattr(install, 'apply'), 'missing application gate')
        with tempfile.TemporaryDirectory() as tmp, patch('vp_update_key.PUBLIC_KEY', TEST_PUBLIC):
            for kind in (KIND, 'amd64.deb', 'linux-desktop.tar.gz'):
                sample = saved(Path(tmp), kind)
                self.assertFalse(install.eligible(sample))
                self.assertFalse(install.apply(sample))
                self.assertEqual(sample.path.read_bytes(), SAMPLE)
                with sample.path.open('rb') as f:
                    self.assertFalse(install._type2(f))


@unittest.skipUnless(sys.platform == 'linux', 'Linux filesystem semantics')
class Transaction(unittest.TestCase):
    def setUp(self):
        self.assertTrue(hasattr(install, 'apply'), 'no AppImage transaction')
        tmp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.image = self.root / 'Vulporyn.AppImage'
        self.backup = self.root / ('Vulporyn.AppImage.previous-' + VERSION)
        self.image.write_bytes(OLD)
        self.image.chmod(0o750)
        self.profile = self.root / 'profile'
        self.profile.write_bytes(b'unchanged')
        for ctx in (patch('vp_update_key.PUBLIC_KEY', TEST_PUBLIC),
                    patch.object(install, '_type2', return_value=True),
                    patch.object(install, '_running', install._pin(self.image))):
            ctx.start()
            self.addCleanup(ctx.stop)
        self.file = saved(self.root)

    def test_target_policy(self):
        path = self.root / ('Vulporyn-' + VERSION + '-x86_64.AppImage')
        path.write_bytes(OLD)
        path.chmod(0o755)
        self.assertEqual(install._pin(path).path, path)
        self.assertFalse(install._mounted(self.root))
        path.chmod(0o777)
        with self.assertRaises(ValueError):
            install._pin(path)
        path.chmod(0o755)
        os.link(path, self.root / 'alias')
        with self.assertRaises(ValueError):
            install._pin(path)
        with self.assertRaises(ValueError):
            install._pin(self.profile)
        link = self.root / 'redirect'
        link.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises((ValueError, OSError)):
            install._pin(link / self.image.name)

    def test_swap_and_manual_rollback(self):
        self.assertTrue(install.eligible(self.file))
        self.assertTrue(install.apply(self.file))
        self.assertEqual(self.image.read_bytes(), SAMPLE)
        self.assertEqual(self.image.stat().st_mode & 0o777, 0o750)
        self.assertEqual(self.backup.read_bytes(), OLD)
        self.assertEqual(self.file.path.read_bytes(), SAMPLE)
        self.assertFalse(self.file.path.stat().st_mode & 0o111)
        self.assertFalse(install.apply(self.file))
        subprocess.run(['/usr/bin/mv', '-T', '--', self.backup, self.image], check=True)
        self.assertEqual(self.image.read_bytes(), OLD)
        self.assertEqual(self.profile.read_bytes(), b'unchanged')
        self.assertCountEqual(self.root.iterdir(), [self.file.path, self.image, self.profile])


    def unchanged(self):
        self.assertEqual(self.image.read_bytes(), OLD)
        self.assertEqual(self.profile.read_bytes(), b'unchanged')

    def test_bad_offer(self):
        for item in (replace(self.file.item, signed=False), replace(self.file.item, tag='v0.0.1'),
                     replace(self.file.item, kind='amd64.deb')):
            self.assertFalse(install.apply(replace(self.file, item=item)))
        with patch('vp_update_key.PUBLIC_KEY', 'aa' * 32):
            self.assertFalse(install.apply(self.file))
        with patch.object(install, '_type2', return_value=False):
            self.assertFalse(install.apply(self.file))
        self.unchanged()

    def test_backup_collision(self):
        self.backup.symlink_to(self.root / 'absent')
        self.assertFalse(install.eligible(self.file))
        self.assertFalse(install.apply(self.file))
        self.assertTrue(self.backup.is_symlink())
        self.backup.unlink()
        self.backup.write_bytes(b'other backup')
        self.assertFalse(install.apply(self.file))
        self.assertEqual(self.backup.read_bytes(), b'other backup')
        self.unchanged()

    def test_changed_target_and_symlink(self):
        moved = self.root / 'moved'
        self.image.rename(moved)
        self.image.symlink_to(moved)
        self.assertFalse(install.apply(self.file))
        self.assertTrue(self.image.is_symlink())
        self.image.unlink()
        self.image.write_bytes(OLD)
        self.image.chmod(0o750)
        self.assertFalse(install.apply(self.file))
        self.unchanged()

    def test_changed_download(self):
        self.file.path.write_bytes(b'!' * len(SAMPLE))
        self.assertFalse(install.apply(self.file))
        self.assertFalse(install.apply(replace(self.file, identity=u.identity(self.file.path.lstat()))))
        self.file.path.unlink()
        self.file.path.symlink_to(self.profile)
        self.assertFalse(install.apply(self.file))
        self.unchanged()

    def test_stage_replaced_during_exchange(self):
        exchange = install._exchange
        def late(fd, stage, target):
            if not (self.root / stage).is_symlink() and (self.root / stage).read_bytes() == SAMPLE:
                (self.root / stage).unlink()
                (self.root / stage).symlink_to(self.profile)
            exchange(fd, stage, target)
        with patch.object(install, '_exchange', side_effect=late):
            self.assertFalse(install.apply(self.file))
        self.assertFalse(self.image.is_symlink())
        self.unchanged()

    def test_exchange_failure(self):
        with patch.object(install, '_exchange', side_effect=OSError):
            self.assertFalse(install.apply(self.file))
        self.unchanged()
        self.assertFalse(self.backup.exists())

    def test_post_swap_recovery(self):
        seen = []
        def fail(*args):
            seen.append(self.image.read_bytes())
            raise OSError
        with patch.object(install, '_confirm', side_effect=fail):
            self.assertFalse(install.apply(self.file))
        self.assertEqual(seen, [SAMPLE])
        self.unchanged()
