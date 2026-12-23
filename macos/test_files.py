"""Offline Darwin policy checks, including on a non-Darwin build host."""

import ctypes
import io
import os
import stat
from contextlib import nullcontext
import sys
import unittest
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).absolute().parents[1] / 'linux' / 'desktop'))
import vp_export
import vp_import


class MountTests(unittest.TestCase):
    def test_native_binding_uses_64_bit_layout_and_reuses_library(self):
        vp_export._darwin_binding.cache_clear()
        self.addCleanup(vp_export._darwin_binding.cache_clear)

        def query(fd, ptr):
            self.assertEqual(ctypes.sizeof(ptr._obj), 2168)
            self.assertEqual(type(ptr._obj).name.offset, 72)
            ptr._obj.name = b'apfs'
            ptr._obj.flags = 0x1000
            ptr._obj.fsid[:] = (17, 4)
            return 0

        with patch.object(vp_export, 'CDLL') as load, patch.object(vp_export, 'os') as native:
            native.uname.return_value.machine = 'arm64'
            load.return_value.fstatfs.side_effect = query
            for fd in (10, 11):
                self.assertEqual(vp_export.darwin_mount(fd), (17, 4))
            load.assert_called_once()

    def test_only_local_apfs_with_valid_identity(self):
        self.assertTrue(hasattr(vp_export, 'darwin_mount'))
        with patch.object(vp_export, '_darwin_statfs') as query:
            query.return_value = (b'apfs', 0x1000, (17, 4))
            self.assertEqual(vp_export.darwin_mount(11), (17, 4))
            query.assert_called_once_with(11)
            for kind, flags, fsid in [(b'apfs', 0, (17, 4)), (b'apfs', 0x1000, (0, 0)),
                                      (b'smbfs', 0x1000, (17, 4)), (b'', 0x1000, (17, 4))]:
                query.return_value = kind, flags, fsid
                with self.assertRaises(ValueError):
                    vp_export.darwin_mount(11)

    def test_walk_checks_every_fd_and_pins_actual_target(self):
        fake = Mock(O_DIRECTORY=1, O_RDONLY=0, O_NOFOLLOW=2, W_OK=2, X_OK=1)
        fake.open.side_effect = [10, 11, 12]
        fake.fstat.return_value = SimpleNamespace(st_dev=7, st_ino=8)
        with patch.object(sys, 'platform', 'darwin'), patch.object(vp_export, 'os', fake), \
                patch.object(vp_export, 'darwin_mount', create=True, side_effect=[1, 2, 2, 2, 3, 2]) as mount, \
                patch('builtins.open', side_effect=AssertionError('no procfs on macOS')):
            pin = vp_export.directory('/Users/test')
            self.assertEqual(pin, ('/Users/test', 2, 7, 8))
            self.assertEqual(fake.open.call_args_list, [call('/', 3, dir_fd=None),
                             call('Users', 3, dir_fd=10), call('test', 3, dir_fd=11)])
            self.assertEqual(mount.call_args_list, [call(10), call(11), call(12)])
            self.assertEqual(fake.close.call_args_list, [call(10), call(11), call(12)])
            vp_export.check_directory('/Users/test', 13, pin)
            with self.assertRaises(OSError):
                vp_export.check_directory('/Users/test/sub', 14, pin)
            fake.fstat.return_value.st_ino += 1
            with self.assertRaises(OSError):
                vp_export.check_directory('/Users/test', 15, pin)


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.payload = b'Host sample\n User example\n'
        self.path = PurePosixPath('/Users/test/input')
        self.fake = Mock(O_RDONLY=0, O_NOFOLLOW=2, O_NONBLOCK=4, path=os.path)
        self.fake.open.return_value = 22
        self.fake.lstat.return_value = self.info()
        self.fake.fstat.return_value = self.info()
        self.fake.fdopen.return_value = io.BytesIO(self.payload)
        self.enterContext(patch.object(sys, 'platform', 'darwin'))
        self.enterContext(patch.object(vp_import, 'os', self.fake))
        self.walk = self.enterContext(patch.object(vp_export, 'darwin_directory',
                                                  return_value=nullcontext((21, (17, 4)))))
        self.mount = self.enterContext(patch.object(vp_export, 'darwin_mount', return_value=(17, 4)))

    def info(self, ino=12, changed=0):
        return SimpleNamespace(st_mode=stat.S_IFREG, st_dev=7, st_ino=ino, st_size=len(self.payload),
                               st_mtime_ns=1, st_ctime_ns=changed)

    def test_import_reads_pinned_leaf(self):
        data = vp_import._read_local(self.path)
        self.assertEqual(vp_import.parse_config(data)[0].name, 'sample')
        self.walk.assert_called_once_with('/Users/test')
        self.fake.open.assert_called_once_with('input', 6, dir_fd=21)
        self.mount.assert_called_once_with(22)
        self.assertTrue(self.fake.fdopen.return_value.closed)

    def test_special_file_rejected_before_open(self):
        self.fake.lstat.return_value.st_mode = stat.S_IFIFO
        with self.assertRaises(ValueError):
            vp_import._read_local(self.path)
        self.fake.open.assert_not_called()

    def test_replaced_leaf_or_mount_rejected_before_read(self):
        for inode, mount in [(13, (17, 4)), (12, (99, 4))]:
            self.fake.fstat.return_value = self.info(inode)
            self.mount.return_value = mount
            stream = self.fake.fdopen.return_value = Mock(wraps=io.BytesIO(self.payload))
            stream.__enter__ = Mock(return_value=stream)
            stream.__exit__ = Mock(return_value=False)
            with self.assertRaises(ValueError):
                vp_import._read_local(self.path)
            stream.read.assert_not_called()

    def test_same_size_change_refused(self):
        self.fake.fstat.side_effect = [self.info(), self.info(changed=1)]
        with self.assertRaises(ValueError):
            vp_import._read_local(self.path)
        self.assertTrue(self.fake.fdopen.return_value.closed)


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(sys.modules, vp_gtk=Mock()))
        import vp_files as files
        self.files = files
        self.enterContext(patch.object(sys, 'platform', 'darwin'))
        self.enterContext(patch.object(files, 'blocked', return_value=False))
        self.enterContext(patch.object(files, 'alert', return_value=True))
        self.pin = ('/out', (17, 4), 7, 8)
        self.check = self.enterContext(patch.object(vp_export, 'directory', return_value=self.pin))
        self.queue = Mock(pending=[], timer=True)

    def test_manual_download_pins_before_and_after_confirmation(self):
        source = Mock(remote=['offline'])
        with patch.object(self.files, '_binding', return_value=(None, None)):
            self.files.Transfers.submit(self.queue, source, '/in', ['file'], None, '/out')
        self.assertEqual(self.check.call_args_list, [call('/out'), call('/out')])
        self.assertEqual(self.queue.pending[0].local_pin, self.pin)

    def test_swapped_destination_not_queued(self):
        self.check.side_effect = [self.pin, (*self.pin[:-1], 9)]
        self.files.Transfers.submit(self.queue, None, '/in', ['file'], None, '/out')
        self.assertFalse(self.queue.pending)

    def test_pinned_local_copy_dispatches_without_ssh(self):
        self.files.Transfers.submit(self.queue, None, '/in', ['file'], None, '/out')
        job, = self.queue.pending
        self.assertEqual(job.local_pin, self.pin)
        with patch.object(self.files, 'worker') as worker:
            self.files.Transfers.dispatch(self.queue)
            worker.assert_called_once()


if __name__ == '__main__':
    unittest.main()
