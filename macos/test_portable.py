"""Portable policy tests without a display, a user profile or a real volume."""

import io
import os
import stat
import sys
from contextlib import nullcontext
from types import SimpleNamespace
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).absolute().parents[1] / 'linux' / 'desktop'))
import vp_darwin
import vp_export
import vp_portable as store
import vp_portable_crypto as crypto


class Provider(unittest.TestCase):
    def test_only_explicit_dylib_even_on_missing_symbol(self):
        path = '/Installed Copy.app/Contents/Frameworks/libcrypto.3.dylib'
        crypto._evp.cache_clear()
        self.addCleanup(crypto._evp.cache_clear)
        with patch.object(sys, 'platform', 'darwin'), \
                patch.object(vp_darwin, 'crypto_path', create=True, return_value=path), \
                patch.object(crypto.c, 'CDLL') as load:
            load.return_value = object()
            with self.assertRaises(AttributeError):
                crypto._evp()
            load.assert_called_once_with(path)
            load.reset_mock()
            load.return_value = Mock()
            self.assertIs(crypto._evp(), load.return_value)
            load.assert_called_once_with(path)


class Volume(unittest.TestCase):
    def setUp(self):
        self.folder = Path('test folder')
        self.fs = Mock(O_RDONLY=0, O_NOFOLLOW=2, O_NONBLOCK=4, path=os.path)
        self.data = crypto.seal(store.encode(store.State()), None)
        self.leaf = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=1, st_size=len(self.data),
                                    st_dev=7, st_ino=8, st_ctime_ns=9)
        self.directory = SimpleNamespace(st_mode=stat.S_IFDIR, st_dev=7, st_ino=3)
        self.fs.lstat.return_value = self.leaf
        self.fs.open.return_value = 22
        self.fs.fstat.side_effect = lambda fd: self.directory if fd == 21 else self.leaf
        self.stream = io.BytesIO(self.data)
        self.fs.fdopen.return_value = self.stream
        self.enterContext(patch.object(sys, 'platform', 'darwin'))
        self.enterContext(patch.object(store, 'os', self.fs))
        self.enterContext(patch.dict(sys.modules, fcntl=Mock(LOCK_EX=1, LOCK_NB=2)))
        self.walk = self.enterContext(patch.object(vp_export, 'darwin_directory',
                                                  return_value=nullcontext((21, (17, 4)))))
        self.mount = self.enterContext(patch.object(vp_export, 'darwin_mount', return_value=(17, 4)))

    def test_publish_exclusively_through_pinned_directory(self):
        self.fs.O_WRONLY, self.fs.O_CREAT, self.fs.O_EXCL = 8, 16, 32
        self.fs.urandom.return_value = bytes(16)
        self.fs.scandir.return_value = nullcontext(iter(()))
        self.fs.fdopen.side_effect = lambda *a, **k: io.BytesIO(self.data)
        with patch.object(store.tempfile, 'mkstemp', side_effect=AssertionError('no path staging')):
            store.create(self.folder, store.State(), None)
        name = self.fs.open.call_args_list[0].args[0]
        self.assertRegex(name, r'^\.vp-[a-f0-9]+$')
        self.assertEqual(self.fs.open.call_args_list[0].args[1:], (58, 0o600))
        self.assertEqual(self.fs.open.call_args_list[0].kwargs, {'dir_fd': 21})
        self.fs.link.assert_called_once_with(name, store.FILENAME, src_dir_fd=21,
                                            dst_dir_fd=21, follow_symlinks=False)
        self.fs.unlink.assert_any_call(name, dir_fd=21)
        self.fs.replace.assert_not_called()
        self.fs.fsync.assert_any_call(21)

    def test_pinned_read_without_proc_or_path_resolution(self):
        session = store.attach(self.folder, None)
        self.assertEqual(session.state, store.State())
        self.walk.assert_called_with(str(self.folder))
        self.fs.open.assert_called_once_with(store.FILENAME, 6, dir_fd=21)
        self.mount.assert_any_call(22)
        self.assertTrue(self.stream.closed)

    def test_mount_or_directory_change_rejected(self):
        pin = store._validate_folder(self.folder)
        self.walk.return_value = nullcontext((21, (17, 5)))
        with self.assertRaises(ValueError):
            store._validate_folder(self.folder, pin)
        self.walk.return_value = nullcontext((21, (17, 4)))
        self.directory = SimpleNamespace(st_mode=stat.S_IFDIR, st_dev=7, st_ino=4)
        with self.assertRaises(ValueError):
            store._validate_folder(self.folder, pin)

    def test_wrong_leaf_volume_fails_before_read(self):
        self.mount.return_value = (17, 5)
        with self.assertRaises(ValueError):
            store.protected(self.folder)
        self.mount.assert_any_call(22)
        self.fs.fdopen.assert_not_called()
        self.fs.close.assert_called_with(22)

    def test_non_regular_or_linked_file_is_never_opened(self):
        for mode, links in [(stat.S_IFIFO, 1), (stat.S_IFLNK, 1), (stat.S_IFREG, 2)]:
            self.leaf.st_mode, self.leaf.st_nlink = mode, links
            with self.assertRaises(ValueError):
                store.protected(self.folder)
        self.walk.assert_called_with(str(self.folder))
        self.fs.open.assert_not_called()


class Launch(unittest.TestCase):
    def test_frozen_child_is_a_new_app_with_no_user_arguments(self):
        exe = '/Installed Copy.app/Contents/MacOS/Vulporyn'
        gtk = Mock()
        with patch.dict(sys.modules, vp_gtk=gtk, vp_manager=Mock()), \
                patch.object(sys, 'platform', 'darwin'), patch.object(sys, 'executable', exe), \
                patch.object(sys, 'frozen', True, create=True):
            import vp_portable_ui as ui
            launcher = gtk.Gio.SubprocessLauncher.new.return_value
            self.assertIs(ui.spawn(None), launcher.spawnv.return_value)
            launcher.setenv.assert_called_once_with('PYINSTALLER_RESET_ENVIRONMENT', '1', True)
            launcher.spawnv.assert_called_once_with([exe, '--portable-open'])


if __name__ == '__main__':
    unittest.main()
