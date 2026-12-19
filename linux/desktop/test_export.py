"""No desktop, real SSH, profiles or clipboard required."""

import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch


@unittest.skipUnless(sys.platform == 'linux', 'Linux mount and dir_fd checks')
class DirectoryTests(unittest.TestCase):
    def test_only_real_local_directory_and_no_worker_retarget(self):
        import vp_export
        import vp_sftp

        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            (base / 'source').write_bytes(b'test')
            out = base / 'out'
            out.mkdir()
            alias = base / 'alias'
            alias.symlink_to(base, target_is_directory=True)
            for path in (base / 'source', alias, alias / 'out', base / 'missing', Path('/proc')):
                with self.subTest(path=path), self.assertRaises((OSError, ValueError)):
                    vp_export.directory(str(path))
            pin = vp_export.directory(str(out))
            out.rename(base / 'old')
            out.mkdir()
            with self.assertRaises((ValueError, OSError)):
                vp_sftp.copy_files(None, root, ['source'], None, str(out), threading.Event(),
                                   Mock(), local_pin=pin)
            self.assertFalse(list(out.iterdir()))


class GestureTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(sys.modules, vp_gtk=Mock()))
        sys.modules.pop('vp_files', None)
        import vp_files
        from vp_core import Workspace
        from vp_sftp import Selection

        self.files = vp_files
        app = self.app = Mock(closed=False, ws=Workspace(), drag=None)
        pane = self.pane = Mock(socket='test', endpoint=Mock(label='lab-one'), remote=['test'])
        pane.foreground.return_value = ('test', None)
        self.page = app.ws.add(pane)
        panel = self.panel = pane.panel = vp_files.FilePanel.__new__(vp_files.FilePanel)
        panel.pane, panel.app, panel.path = pane, app, '/remote'
        panel.address, panel.cancel, panel.loading = Mock(), threading.Event(), False
        panel.address.get_text.return_value = panel.path
        panel.selection = Mock(return_value=Selection([('test', False, 4)]))
        panel.listed_pin = ('test', (1, 2, 3))
        self.binding = stack.enter_context(patch.object(vp_files, '_binding', side_effect=lambda p:
            ('key', panel.listed_pin) if p else (None, None)))
        self.alert = stack.enter_context(patch.object(vp_files, 'alert', return_value=True))
        self.directory = stack.enter_context(patch('vp_export.directory', return_value=(8, 2, 1)))
        queue = app.transfers = vp_files.Transfers.__new__(vp_files.Transfers)
        queue.app, queue.pending, queue.dispatch = app, [], Mock()
        self.review = panel.export_guard()

    def gesture(self):
        tree, ctx, data = Mock(), Mock(), Mock()
        self.xds = self.panel.direct_save = Mock()
        self.xds.read.return_value = '/local'
        self.panel.drag_begin(tree, ctx)
        ctx.get_dest_window.return_value.get_window_type.return_value = self.files.Gdk.WindowType.FOREIGN
        ctx.get_selected_action.return_value = self.files.Gdk.DragAction.COPY
        data.get_target.return_value.name.return_value = 'XdndDirectSave0'
        return tree, ctx, data

    def test_hover_without_drop_never_schedules(self):
        tree, ctx, data = self.gesture()
        self.panel.drag_get(tree, ctx, data, 3, 0)
        self.panel.drag_end(tree, ctx)
        data.set.assert_called_once_with(data.get_target(), 8, b'E')
        self.xds.read.assert_not_called()
        self.xds.clear.assert_called_once()
        self.files.GLib.idle_add.assert_not_called()

    def test_foreign_request_cannot_read_private_token(self):
        tree, ctx, data = self.gesture()
        self.panel.dropped(ctx, 0)
        data.get_target.return_value.name.return_value = 'application/x-vulporyn-files'
        self.panel.drag_get(tree, ctx, data, 1, 0)
        data.set.assert_not_called()

    def test_ambiguous_second_reply_disarms(self):
        tree, ctx, data = self.gesture()
        self.panel.dropped(ctx, 0)
        self.panel.drag_get(tree, ctx, data, 3, 0)
        self.xds.read.return_value = '/other'
        self.panel.drag_get(tree, ctx, data, 3, 0)
        self.panel.drag_end(tree, ctx)
        self.files.GLib.idle_add.assert_not_called()

    def test_invalid_export_preserves_internal_target(self):
        tree, ctx, data = self.gesture()
        ctx.get_dest_window.return_value.get_window_type.return_value = self.files.Gdk.WindowType.TOPLEVEL
        self.panel.dropped(ctx, 0)
        self.panel.drag_get(tree, ctx, data, 3, 0)
        data.get_target.return_value.name.return_value = 'application/x-vulporyn-files'
        self.panel.drag_get(tree, ctx, data, 1, 0)
        data.set.assert_called_with(data.get_target(), 8, self.app.drag[4])
        self.panel.drag_end(tree, ctx)
        self.files.GLib.idle_add.assert_not_called()

    def test_drag_failure_after_request_cancels(self):
        tree, ctx, data = self.gesture()
        self.panel.dropped(ctx, 0)
        self.panel.drag_get(tree, ctx, data, 3, 0)
        self.panel.drag_failed(tree, ctx, self.files.Gtk.DragResult.USER_CANCELLED)
        self.panel.drag_end(tree, ctx)
        self.xds.clear.assert_called_once()
        self.files.GLib.idle_add.assert_not_called()

    def test_non_x11_internal_copy_without_destination_window(self):
        tree, ctx, data = Mock(), Mock(), Mock()
        self.panel.direct_save = None
        self.panel.drag_begin(tree, ctx)
        ctx.get_dest_window.return_value = None
        data.get_target.return_value.name.return_value = 'application/x-vulporyn-files'
        self.panel.drag_get(tree, ctx, data, 1, 0)
        data.set.assert_called_once_with(data.get_target(), 8, self.app.drag[4])

    def test_large_review_lists_every_name_before_confirming(self):
        names = tuple(f'item{i}' for i in range(25))
        self.app.transfers.submit(self.pane, '/remote', names, None, '/local', export=self.review)
        dialog = self.files.Gtk.MessageDialog.return_value
        dialog.set_default_response.assert_called_once_with(self.files.Gtk.ResponseType.NO)
        self.files.Gtk.Label.return_value.set_text.assert_called_once_with(
            'lab-one · /remote\n→ Этот ПК · /local\n\n' + '\n'.join(names))
        self.assertFalse(self.app.transfers.pending)

    def test_non_x11_or_no_gdk(self):
        import vp_export

        tree = Mock()
        tree.get_display.return_value.__gtype__ = Mock()
        tree.get_display.return_value.__gtype__.name = 'GdkWaylandDisplay'
        self.assertIsNone(vp_export.DirectSave.for_widget(tree))
        tree.get_display.return_value.__gtype__.name = 'GdkX11Display'
        with patch.object(vp_export, 'CDLL', side_effect=OSError):
            self.assertIsNone(vp_export.DirectSave.for_widget(tree))

    def submit(self):
        self.app.transfers.submit(self.pane, '/remote', self.panel.selection(), None,
                                  '/local', export=self.review)

    def test_confirmed_download_preserves_selection_and_pin(self):
        self.submit()
        self.alert.assert_called_once()
        detail = self.alert.call_args.args[2]
        for part in ('lab-one', '/remote', '/local', 'test'):
            self.assertIn(part, detail)
        job, = self.app.transfers.pending
        self.assertIsNone(job.target)
        self.assertEqual(job.local_pin, (8, 2, 1))
        self.assertIs(job.names, self.panel.selection())

    def test_stale_before_dialog(self):
        self.binding.side_effect = ValueError()
        self.submit()
        self.alert.assert_not_called()
        self.assertFalse(self.app.transfers.pending)

    def test_stale_during_review(self):
        def replace():
            self.panel.listed_pin = ('test', (1, 7, 9))
        self.alert.side_effect = lambda *a: (replace() or True)
        self.submit()
        self.alert.assert_called_once()
        self.assertFalse(self.app.transfers.pending)

    def test_lock_cycle_during_review(self):
        def lock(*args):
            self.app.ws.lock_epoch += 2
            return True
        self.alert.side_effect = lock
        self.submit()
        self.alert.assert_called_once()
        self.assertFalse(self.app.transfers.pending)

    def test_retarget_during_review(self):
        self.directory.side_effect = [(8, 2, 1), (8, 5, 1)]
        self.submit()
        self.alert.assert_called_once()
        self.assertFalse(self.app.transfers.pending)


class ExportTests(unittest.TestCase):
    def test_only_exact_probe_in_one_local_uri(self):
        import vp_export

        def parse(value):
            return vp_export.destination(value, "probe")

        self.assertEqual(parse(b"file:///home/%D0%AF%20%23/probe"), "/home/Я #")
        for uri in (b"file://host/d/probe", b"file:////d/probe", b"file:///d/probe?",
                    b"sftp://host/d/probe", b"file:///d/probe#x", b"/d/probe", b"probe",
                    b"file:///d/other", b"file:///d/probe/", b"file:///d//probe",
                    b"file:///d/%2e%2e/probe", b"file:///d%2fprobe", b"file:///d/%00/probe",
                    b"file:///d/%ff/probe", b"file:///d/%X0/probe", b"file:///d/%0D/probe",
                    b"file:///d/%E2%80%AE/probe", b"file:///a/probe\nfile:///b/probe",
                    b"file:///a\\b/probe", b"file:///" + b"a" * 17000 + b"/probe"):
            with self.subTest(uri=uri[:50]), self.assertRaises(ValueError):
                parse(uri)

    def test_refuse_unknown_mount_or_network(self):
        import vp_export

        for fs in (b'nfs', b'cifs', b'fuse.gvfsd-fuse', b'proc', b'9p', b'autofs', b'unknown'):
            with self.subTest(fs=fs), self.assertRaises(ValueError):
                vp_export.local_mount(8, [b'8 1 4:6 / /mnt rw - ' + fs + b' none rw'])
        with self.assertRaises(ValueError):
            vp_export.local_mount(8, [b'9 1 4:6 / /mnt rw - ext4 none rw'])
        vp_export.local_mount(8, [b'8 1 4:6 / /mnt rw - ext4 none rw'])
