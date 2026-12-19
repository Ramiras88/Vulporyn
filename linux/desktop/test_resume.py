"""Offline SFTP v3 fixture, no SSH process, socket, shell or real profile."""

import os
import stat
import struct
import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import vp_sftp as s
from vp_core import Endpoint, SSHProfile, transfer_metrics


class QueueTests(unittest.TestCase):
    def setUp(self):
        # No PyGObject or desktop on the host. Exercise the real queue, not its widgets.
        with patch.dict(sys.modules, vp_gtk=MagicMock()):
            import vp_files

        self.ui = vp_files
        self.job = vp_files.Job(None, '/src', ('big',), None, '/dst')

    def test_resume_percentage_includes_prefix_speed_excludes_it(self):
        job = self.job
        job.resuming = True
        job.baseline, job.amount, job.total, job.started = 70, 80, 100, 1
        self.assertEqual(transfer_metrics([job.sample(3)]), (80, 5, 4))

    def test_closed_card_no_longer_pins_last_job(self):
        queue = self.ui.Transfers.__new__(self.ui.Transfers)
        queue.paused = []
        queue.corner = MagicMock()
        queue.corner_job = (self.job, self.job.status)
        queue.show_corner()
        self.assertIsNone(queue.corner_job)

    def pane(self, node, socket):
        return SimpleNamespace(endpoint=node, manual=None, socket=socket,
                               remote=node.commands(socket)[1], live=True, ended=False,
                               ready=lambda: True)

    def pause_upload(self, pane):
        queue = self.ui.Transfers.__new__(self.ui.Transfers)
        from vp_core import Workspace
        queue.app = SimpleNamespace(closed=False, window=None, ws=Workspace())
        self.page = queue.app.ws.add(pane)
        queue.pending, queue.paused, queue.dispatch = [], [], lambda: None
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(self.ui, 'alert'))
        self.identity = stack.enter_context(patch('vp_sessions.identity', return_value=(1, 2, 3)))
        job = self.ui.Job(None, '/src', ('big',), pane, '/dst')
        self.assertTrue(job.keys)
        queue.pause(job)
        self.assertFalse(job.target or job.dst_argv or job.pins)
        self.queue, self.job = queue, job

    def try_resume(self, pane, accepted):
        self.page.panes = [pane]
        self.queue.resume(self.job)
        if accepted:
            self.assertEqual(self.queue.pending, [self.job])
            self.assertIs(self.job.target, pane)
            self.assertIs(self.job.dst_argv, pane.remote)
        else:
            self.assertEqual(len(self.queue.pending), 0)
            self.assertEqual(self.queue.paused, [self.job])
            self.assertIsNone(self.job.target)

    def test_profile_requires_same_auth_not_just_same_address(self):
        host = Endpoint.parse('user@host:2222')
        self.pause_upload(self.pane(SSHProfile(host, auth='agent'), 'first'))
        self.try_resume(self.pane(SSHProfile(host, auth='password'), 'second'), False)
        self.try_resume(self.pane(SSHProfile(host, name='renamed', auth='agent'), 'third'), True)

    def test_profile_requires_same_key_without_retaining_path_or_profile(self):
        host = Endpoint.parse('user@host:2222')
        key = str(Path(__file__).absolute().with_name('id_fixture_a'))
        profile = SSHProfile(host, name='private label', auth='key', key=key)
        self.pause_upload(self.pane(profile, 'first'))
        other = SSHProfile(host, auth='key', key=key + '.other')
        self.try_resume(self.pane(other, 'second'), False)
        self.assertNotIn('id_fixture_a', repr(self.job.keys))
        self.assertNotIn(profile.name, repr(self.job.keys))
        self.try_resume(self.pane(SSHProfile(host, auth='key', key=key), 'third'), True)

    def test_bare_endpoint_is_not_an_auto_profile(self):
        host = Endpoint.parse('user@host:2222')
        self.pause_upload(self.pane(SSHProfile(host), 'first'))
        self.try_resume(self.pane(host, 'second'), False)
        self.try_resume(self.pane(SSHProfile(host), 'third'), True)

    def test_manual_alias_requires_original_master_even_at_same_socket_path(self):
        from vp_manual import retry_target

        alias = Endpoint.parse('user@alias')
        target = retry_target([alias.label])
        pane = self.pane(alias, 'first')
        pane.endpoint, pane.manual = None, alias
        pane.pid, pane.control_dir, pane.term = 42, 'private', MagicMock()
        pane.sync_files = MagicMock()
        with patch('vp_manual.inspect_foreground', return_value=('first', target)):
            self.pause_upload(pane)
            self.identity.return_value = (1, 2, 4)
            self.try_resume(pane, False)
            pane.sync_files.assert_called_once_with()
            self.identity.return_value = (1, 2, 3)
            # A tab opened from a manual SSH session carries a ManualTarget directly.
            self.try_resume(self.pane(target, 'second'), False)
            self.try_resume(pane, True)

    def test_attached_tab_must_still_belong_to_its_master(self):
        profile = SSHProfile(Endpoint.parse('user@host:2222'))
        self.pause_upload(self.pane(profile, 'first'))
        tab = self.pane(profile, 'second')
        tab.mux = ('second', (1, 2, 2))
        self.try_resume(tab, False)
        tab.mux = ('second', (1, 2, 3))
        self.try_resume(tab, True)

    def test_queued_resume_rechecks_live_socket_before_worker(self):
        node = Endpoint.parse('user@host:2222')
        pane = SimpleNamespace(remote=node.commands('socket')[1], socket='socket',
                               endpoint=node, manual=None, ready=lambda: True)
        with patch('vp_sessions.identity', return_value=(1, 1, 1)):
            job = self.ui.Job(None, '/src', ('big',), pane, '/dst')
        job.resuming = True
        queue = self.ui.Transfers.__new__(self.ui.Transfers)
        queue.pending, queue.paused, queue.timer, queue.update = [job], [], None, lambda: None
        with patch('vp_sessions.identity', return_value=(1, 2, 3)), patch.object(self.ui, 'worker') as launch:
            queue.dispatch()
        launch.assert_not_called()
        self.assertEqual(queue.paused, [job])
        self.assertFalse(job.target or job.dst_argv or job.pins)


class Server(s._Remote):
    """Exercise the real client's framing, handles, offsets and rename flags."""

    def __init__(self, root, cancel):
        super().__init__(None, cancel)
        self.root = root
        self.opened = {}
        self.replies = []
        self.writes = []
        self.links = set()
        self.fail_at = None

    def exchange(self, request=None):
        if request:
            stream = s._Packet(request)
            while stream.tell() < len(request):
                args = s._Packet(stream.string())
                op, key = args.take(1)[0], args.take(4)
                try:
                    kind, body = self.run_op(op, key, args)
                except FileNotFoundError:
                    kind, body = s._STATUS, s._uint(2) + s._string('missing')
                self.replies.append(s._Packet(bytes([kind]) + key + body))
        return self.replies.pop(0)

    def run_op(self, op, key, args):
        raw = args.string()
        if op in (s._FSTAT, s._WRITE, s._READ, s._CLOSE):
            f = self.opened[raw]
            path = Path(f.name)
        else:
            name = raw.decode()
            assert name.startswith('/') and '..' not in name
            path = self.root / name[1:]
        if op == s._REALPATH:
            return s._NAME, s._uint(1) + s._string(raw) + bytes(8)
        if op in (s._LSTAT, s._FSTAT):
            info = path.lstat() if op == s._LSTAT else os.fstat(f.fileno())
            mode = stat.S_IFLNK if path in self.links else info.st_mode
            return s._ATTRS, struct.pack('>IQIII', 13, info.st_size, mode, 0, int(info.st_mtime))
        if op == s._OPEN:
            mode = {42: 'xb', 1: 'rb', 3: 'r+b'}[args.uint()]
            self.opened[key] = path.open(mode, buffering=0)
            return s._HANDLE, s._string(key)
        if op == s._CLOSE:
            self.opened.pop(raw).close()
        elif op == s._RENAME:
            dest = self.root / args.string().decode()[1:]
            assert not dest.exists()
            path.rename(dest)
        elif op == s._REMOVE:
            path.unlink()
        elif op in (s._READ, s._WRITE):
            offset = int.from_bytes(args.take(8), 'big')
            f.seek(offset)
            if op == s._READ:
                return s._DATA, s._string(f.read(args.uint()))
            if self.fail_at == offset:
                self.fail_at = None
                self.replies.clear()
                raise ConnectionError('lost SFTP')
            data = args.string()
            self.writes.append((offset, len(data)))
            f.write(data)
        else:
            raise AssertionError(op)
        return s._STATUS, s._uint(0)


class ResumeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.src, self.dst = self.root / 'src', self.root / 'dst'
        self.src.mkdir()
        self.dst.mkdir()
        self.block = s._CHUNK * s._WINDOW
        self.data = bytes(range(251)) * 9600
        (self.src / 'big').write_bytes(self.data)
        self.cancel = threading.Event()
        self.server = Server(self.root, self.cancel)
        original = s._side

        @contextmanager
        def fixture(argv, cancel):
            if argv is None:
                with original(None, cancel) as local:
                    yield local
            else:
                try:
                    yield self.server
                finally:
                    for f in self.server.opened.values():
                        f.close()
                    self.server.opened.clear()

        side = patch.object(s, '_side', fixture)
        side.start()
        self.addCleanup(side.stop)
        self.progress = []
        self.assertTrue(hasattr(s, 'Resume'), 'No in-memory resume state')
        self.state = s.Resume()

    def interrupt(self, names=('big',)):
        self.server.fail_at = self.block + s._CHUNK
        with self.assertRaises(ConnectionError):
            s.copy_files(None, str(self.src), names, ['ssh'], '/dst', self.cancel,
                         self.progress.append, resume=self.state)
        self.assertTrue(self.state.partial)
        self.assertFalse((self.dst / 'big').exists())
        self.stage, = self.dst.glob('.vp-*.part')
        self.server.writes.clear()

    def resume(self):
        return s.resume_files(self.state, None, ['new-master'], self.cancel, self.progress.append)

    def test_bad_prefix_link_parent_or_conflict_never_written_or_removed(self):
        self.interrupt()
        original = self.stage.read_bytes()
        for path in (self.stage, self.dst):
            self.server.links.add(path)
            with self.assertRaises(OSError):
                self.resume()
            self.server.links.clear()
        conflict = self.dst / 'big'
        conflict.write_bytes(b'other')
        with self.assertRaises(FileExistsError):
            self.resume()
        self.assertEqual(conflict.read_bytes(), b'other')
        conflict.unlink()
        for data in (original[:100], original + self.data, b'?' + original[1:]):
            self.stage.write_bytes(data)
            with self.assertRaises(OSError):
                self.resume()
            self.assertEqual(self.stage.read_bytes(), data)
        self.assertEqual(self.server.writes, [])

    def test_changed_later_source_aborts_before_first_write(self):
        (self.src / 'last').write_bytes(b'old')
        self.interrupt(('big', 'last'))
        (self.src / 'last').write_bytes(b'new content')
        with self.assertRaises(OSError):
            self.resume()
        self.assertEqual(len(self.server.writes), 0)
        self.assertTrue(self.stage.exists())

    def test_identical_size_replacement_refused_even_when_time_preserved(self):
        self.interrupt()
        path = self.src / 'big'
        old = path.stat()
        path.rename(self.src / 'moved')
        path.write_bytes(self.data[:-1] + b'?')
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
        with self.assertRaises(OSError):
            self.resume()
        self.assertFalse(self.server.writes)

    def test_cancel_after_resume_removes_owned_stage(self):
        self.interrupt()
        with self.assertRaises(InterruptedError):
            s.resume_files(self.state, None, ['new-master'], self.cancel, lambda _: self.cancel.set())
        self.assertFalse(list(self.dst.iterdir()))
        self.assertIsNone(self.state.partial)

    def test_disconnect_twice_then_finish(self):
        self.interrupt()
        self.server.fail_at = self.stage.stat().st_size + self.block
        with self.assertRaises(ConnectionError):
            self.resume()
        self.assertEqual(self.state.ack, self.stage.stat().st_size)
        self.assertEqual(self.resume(), 1)
        self.assertEqual((self.dst / 'big').read_bytes(), self.data)

    def test_stage_modified_during_append_not_published(self):
        self.interrupt()

        def tamper(n):
            if n == len(self.data):
                with self.stage.open('r+b') as f:
                    f.write(b'X')

        with self.assertRaises(OSError):
            s.resume_files(self.state, None, ['master'], self.cancel, tamper)
        self.assertFalse((self.dst / 'big').exists())
        self.assertTrue(self.stage.exists())

    def interrupt_download(self):
        def lost(n):
            self.progress.append(n)
            raise ConnectionError('lost remote reader')

        with self.assertRaises(ConnectionError):
            s.copy_files(['ssh'], '/src', ('big',), None, str(self.dst), self.cancel,
                         lost, resume=self.state)
        self.stage, = self.dst.glob('.vp-*.part')
        self.assertEqual(self.stage.read_bytes(), self.data[:self.block])

    def test_download_rejects_replaced_stage(self):
        self.interrupt_download()
        self.stage.rename(self.dst / 'original')
        self.stage.write_bytes(self.data[:self.block])
        with self.assertRaises(OSError):
            s.resume_files(self.state, ['ssh'], None, self.cancel, self.progress.append)
        self.assertEqual(self.stage.read_bytes(), self.data[:self.block])

    def test_download_rejects_remote_suffix_change_same_mtime(self):
        self.interrupt_download()
        path = self.src / 'big'
        before = path.stat()
        path.write_bytes(self.data[:-1] + bytes([self.data[-1] ^ 1]))
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaises(OSError):
            s.resume_files(self.state, ['ssh'], None, self.cancel, self.progress.append)
        self.assertEqual(self.stage.read_bytes(), self.data[:self.block])

    def test_download_then_publish(self):
        self.interrupt_download()
        self.assertEqual(s.resume_files(self.state, ['ssh'], None, self.cancel, self.progress.append), 1)
        self.assertEqual((self.dst / 'big').read_bytes(), self.data)
        self.assertFalse(self.stage.exists())

    def test_no_resume_on_cancel_or_denied_write(self):
        for error in (InterruptedError(), PermissionError()):
            state = s.Resume()
            with patch.object(self.server, 'write', side_effect=error), self.assertRaises(type(error)):
                s.copy_files(None, str(self.src), ('big',), ['ssh'], '/dst', self.cancel,
                             self.progress.append, resume=state)
            self.assertFalse(list(self.dst.iterdir()))
            self.assertFalse(state.partial)

    def test_only_unsent_bytes_and_unfinished_files(self):
        (self.src / 'first').write_bytes(b'done')
        (self.src / 'last').write_bytes(b'pending')
        self.interrupt(('first', 'big', 'last'))
        offset = self.stage.stat().st_size
        self.assertGreater(offset, self.block)  # Lost within an unacknowledged window.
        (self.dst / 'first').write_bytes(b'keep')
        (self.src / 'first').unlink()
        self.assertEqual(self.resume(), 3)
        self.assertEqual(self.server.writes[0][0], offset)
        self.assertEqual((self.dst / 'first').read_bytes(), b'keep')
        self.assertEqual((self.dst / 'big').read_bytes(), self.data)
        self.assertEqual((self.dst / 'last').read_bytes(), b'pending')
        self.assertEqual(self.progress[-1], 4 + len(self.data) + 7)
        self.assertFalse(self.stage.exists())
        self.assertFalse(self.state.partial)
