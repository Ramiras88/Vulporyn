"""Pure Linux Desktop behavior; does not launch a shell, open SSH or touch user state."""

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


class DesktopLogic(unittest.TestCase):
    """Exercise the shipping handlers with no display, PTY or system clipboard."""

    def setUp(self):
        self.adapter = Mock(CTRL=4, ALT=8, SHIFT=1)
        modules = patch.dict(sys.modules, vp_gtk=self.adapter)
        modules.start()
        self.addCleanup(modules.stop)
        for name in ("vulporyn", "vp_files", "vp_manager", "vp_shortcuts"):
            sys.modules.pop(name, None)
        import vulporyn
        import vp_files

        self.ui, self.files = vulporyn, vp_files

    def check(self):
        cli = SimpleNamespace(platform="linux", argv=["vulporyn", "--check"], exit=sys.exit)
        self.adapter.GLib.Error = RuntimeError
        with patch.object(self.ui, "sys", cli), patch.object(os, "access", return_value=False):
            with patch("builtins.print") as output, patch.object(self.ui, "Desktop") as desktop:
                self.ui.main()
                desktop.assert_not_called()
                return output.call_args.args

    def test_non_keyboard_insertions_invalidate_suggestions(self):
        from vp_commands_ui import CommandPalette

        pane = self.ui.Pane.__new__(self.ui.Pane)
        pane.term, pane.suggest, pane.app = Mock(), Mock(), Mock()
        pane.ready = lambda: True
        pane.socket = None
        pane.command_target = lambda: 'local'
        palette = CommandPalette.__new__(CommandPalette)
        palette.app = pane.app
        pane.app.commands = palette
        palette.index, palette.held, palette.editing, palette.origin = 0, set(), False, pane
        palette.insert, palette.preview, palette.close = Mock(), Mock(), Mock()
        palette.update = palette.preview.get_text = lambda *_: 'git'
        palette.target = 'local'
        palette.send()
        pane.term.feed_child.assert_called_once_with(b'git')
        pane.suggest.reset.assert_called_once_with()
        pane.suggest.reset.reset_mock()
        pane.app.ws.page = pane.app.ws.owner.return_value
        pane.app.ws.focus = pane
        with patch.object(self.files, 'blocked', return_value=False), \
             patch.object(self.files, 'drop_path_text', return_value='path'), \
             patch.object(self.files, 'location', return_value='local'), \
             patch.object(self.files, 'alert', return_value=True):
            self.files.insert_paths(pane, ['path'])
        pane.term.paste_text.assert_called_once_with('path')
        pane.suggest.reset.assert_called_once_with()

    def test_suggestion_pointer_only_intercepts_rows(self):
        pane = self.ui.Pane.__new__(self.ui.Pane)
        pane.app, pane.suggest, term = Mock(), Mock(), Mock()
        term.get_input_enabled.return_value = True
        event = SimpleNamespace(button=1, state=0, type=self.adapter.Gdk.EventType.BUTTON_PRESS,
                                direction=self.adapter.Gdk.ScrollDirection.DOWN)
        pane.suggest.hit.return_value = 2
        self.assertTrue(pane.scroll(term, event))
        pane.suggest.move.assert_called_once_with(1)
        self.assertTrue(pane.clicked(term, event))
        pane.suggest.accept.assert_called_once_with()
        self.assertEqual(pane.suggest.index, 2)
        pane.suggest.hit.return_value = None
        self.assertFalse(pane.clicked(term, event))
        self.assertFalse(pane.scroll(term, event))
        pane.suggest.accept.assert_called_once_with()

    def test_fix_disarms_before_vte_forwards_accept_line(self):
        pane = self.ui.Pane.__new__(self.ui.Pane)
        pane.events = self.ui.CommandEvents()
        pane.event_fd, pane.ended = 11, False
        term = Mock()
        term.get_input_enabled.return_value = True
        for key, state, remains in (('a', 0, True), ('Return', 0, False),
                                    ('KP_Enter', 0, False), ('j', 4, False), ('m', 4, False)):
            pane.events.feed(b'R\n')
            event = SimpleNamespace(keyval=ord(key[0]), state=state)
            self.adapter.Gdk.keyval_name.return_value = key
            self.assertFalse(pane.terminal_key(term, event))
            self.assertEqual(pane.events.editing, remains, key)
        pane.events.feed(b'R\n')
        term.get_input_enabled.return_value = False
        self.adapter.Gdk.keyval_name.return_value = 'Return'
        self.assertTrue(pane.terminal_key(term, SimpleNamespace(keyval=13, state=0, is_modifier=True)))
        self.assertTrue(pane.events.editing, 'blocked Return cannot accept the line')

    def test_terminal_shortcut_hint_after_recording(self):
        from vp_shortcuts import KeyEditor

        for cmd, key, ctrl, shift, warn in (
            ('new', 'x', True, False, True), ('new', 'F1', False, False, True),
            ('new', 'F12', False, False, True), ('new', 'F8', False, True, False),
            ('new', 'z', True, True, False), ('selection', 'F8', False, False, False),
            ('profile_edit', 'F8', False, False, False), ('profile_new', 'x', True, False, False),
        ):
            with self.subTest(cmd=cmd, key=key, shift=shift):
                editor = KeyEditor.__new__(KeyEditor)
                editor.recording, editor.record_index = True, 0
                editor.rows = Mock()
                editor.rows.get_row_at_index.return_value.cmd = cmd
                editor.keys = self.ui.Shortcuts(None)
                editor.keys._commit = Mock()
                editor.present, editor.message, editor.app = Mock(), Mock(), Mock()
                self.assertTrue(editor.keyboard(None, key, ctrl, shift, False))
                value = editor.keys._commit.call_args.args[0][cmd]
                message = editor.message.call_args.args[0]
                self.assertEqual('терминал' in message, warn)
                if warn:
                    self.assertIn(value, message)
                    self.assertIn('Vulporyn', message)

    def test_stack_automatic_focus_does_not_change_requested_split(self):
        chosen = SimpleNamespace(panel=None, term=Mock())
        other = SimpleNamespace(panel=None, term=Mock())
        app = self.ui.Desktop.__new__(self.ui.Desktop)
        app.ws = self.ui.Workspace()
        page = app.ws.add(chosen)
        page.panes.append(other)
        app.closed = False
        app.editor = app.manager = app.spaces = app.sessions = app.search = None
        app.buttons = app.boxes = {page: Mock()}
        app.restyle = Mock()
        app.stack = Mock()
        app.stack.set_visible_child.side_effect = lambda _: app.select(other)
        app.activate()
        chosen.term.grab_focus.assert_called_once()
        self.assertIs(page.current, chosen)
        app.search = Mock()
        app.activate()
        chosen.term.grab_focus.assert_called_once()
        self.assertIs(page.current, chosen)

    def test_return_in_search_cannot_repeat_onto_insert(self):
        from vp_commands_ui import CommandPalette

        palette = CommandPalette.__new__(CommandPalette)
        palette.app = Mock()
        palette.app.commands = palette
        palette.layer, palette.insert, palette.query = Mock(), Mock(), Mock()
        palette.armed, palette.fields, palette.held = None, {}, set()
        palette.index, palette.editing = 0, False
        palette.update = Mock(return_value='')
        event = SimpleNamespace(hardware_keycode=36, state=0)
        with patch.object(self.adapter.Gtk, 'Entry', type(palette.query)):
            self.assertTrue(palette.keyboard(palette.query, event, 'Return'))
            palette.send()
            self.assertTrue(palette.keyboard(palette.insert, event, 'Return'))
            palette.release(palette.app.window, event)
            palette.update.assert_not_called()
            self.assertIsNone(palette.armed)
            self.assertFalse(palette.held)

    def test_command_target_tracks_manual_master_and_lock(self):
        p = self.ui.Pane.__new__(self.ui.Pane)
        p.app = SimpleNamespace(ws=self.ui.Workspace(), closed=False)
        page = p.app.ws.add(p)
        p.pid, p.live, p.ended, p.mux, p.endpoint = 123, True, False, None, None
        p.term = Mock()
        p.term.get_pty.return_value.get_fd.return_value = 7
        p.foreground = Mock(return_value=(None, None))
        with patch.object(os, 'tcgetpgrp', create=True, return_value=123) as fg, \
                patch('vp_sessions.identity', return_value=(1, 2, 3)) as identity:
            local = p.command_target()
            self.assertTrue(local)
            fg.return_value = 456
            p.foreground.return_value = (False, None)
            self.assertIsNone(p.command_target())
            p.foreground.return_value = ('socket', 'alias')
            master = p.command_target()
            self.assertTrue(master)
            self.assertNotEqual(local, master)
            owner = SimpleNamespace(foreground=p.foreground)
            locked = p.app.ws.add(owner)
            p.app.ws.page = page
            locked.locked = True
            self.assertIsNone(p.command_target())
            locked.locked = False
            identity.return_value = (1, 2, 4)
            self.assertNotEqual(master, p.command_target())
            identity.side_effect = OSError
            self.assertIsNone(p.command_target())
            fg.return_value, p.foreground.return_value = 123, (None, None)
            page.locked = True
            self.assertIsNone(p.command_target())
            page.locked = False
            p.app.ws.lock_epoch += 1
            self.assertNotEqual(local, p.command_target())
            page.current = object()
            self.assertIsNone(p.command_target())
            page.current, p.ended = p, True
            self.assertIsNone(p.command_target())

    def test_returning_tab_borrows_without_unlink_or_replay(self):
        p = self.ui.Pane.__new__(self.ui.Pane)
        p.socket = '/tmp/borrowed'
        p.endpoint = object()
        p.mux = ('/tmp/borrowed', (1, 2, 3))
        p.panel = None
        p.program, p.cwd, p.ended = '/bin/bash', lambda: '/', False
        app = self.ui.Desktop.__new__(self.ui.Desktop)
        app.ws = self.ui.Workspace()
        app.ws.add(p)
        app.closed = app.quick = False
        app.new = Mock()
        with self.assertRaises(ValueError):
            self.ui.Desktop.new(app, join=object())
        app.run('clone')
        app.new.assert_called_once_with(p.endpoint, '/', '/bin/bash', adjacent=True)
        with patch.object(os, 'unlink') as unlink:
            p.release_transport()
            unlink.assert_not_called()
        self.assertIsNone(p.socket)

    def test_check_requires_deferred_imports(self):
        for name in ("vp_manager", "vp_shortcuts", "vp_paths", "vp_sftp", "vp_workspaces", "vp_spaces_ui",
                     "vp_sessions", "vp_sessions_ui", "vp_logs", "vp_commands", "vp_commands_ui",
                     "vp_import", "vp_import_ui", "vp_suggest", "vp_retry"):
            with self.subTest(name=name), patch.dict(sys.modules, {name: None}):
                with self.assertRaisesRegex(SystemExit, name):
                    self.check()
        with patch.dict(sys.modules, vp_sftp=SimpleNamespace()):
            with self.assertRaises(SystemExit):
                self.check()

    def test_check_rejects_missing_or_empty_resources(self):
        with tempfile.TemporaryDirectory() as home:
            root = Path(home)
            resources = ("jade.css", "jade.png", "suggestions.tsv")
            for name in resources:
                for other in resources:
                    (root / other).write_bytes((self.ui.HERE / other).read_bytes())
                item = root / name
                item.unlink(missing_ok=True)
                with self.subTest(name=name), patch.object(self.ui, "HERE", root):
                    with self.assertRaisesRegex(SystemExit, name):
                        self.check()
                    item.touch()
                    with self.assertRaisesRegex(SystemExit, name):
                        self.check()

    def test_check_loads_theme_and_icon_without_ssh_or_profiles(self):
        with patch.object(self.ui, "profile_file", side_effect=AssertionError):
            output = self.check()
        self.assertIn("0.0.56", output)
        self.assertIn("VTE", output)
        self.assertIs(output[output.index("SSH") + 1], False)
        css = self.adapter.Gtk.CssProvider.return_value
        css.load_from_path.assert_called_once_with(str(self.ui.HERE / "jade.css"))
        loader = self.adapter.GdkPixbuf.PixbufLoader.new_with_type.return_value
        loader.write.assert_called_once_with((self.ui.HERE / "jade.png").read_bytes())
        loader.get_pixbuf.return_value = None
        with self.assertRaisesRegex(SystemExit, "jade.png"):
            self.check()
        css.load_from_path.side_effect = RuntimeError("invalid CSS")
        with self.assertRaisesRegex(SystemExit, "jade.css"):
            self.check()

    def test_conflict_view_only_uses_regular_files(self):
        from vp_core import profile_file

        with tempfile.TemporaryDirectory() as home:
            path = profile_file(home)
            self.files.profile_file = Mock(return_value=path)
            self.assertFalse(self.files.compare_enabled())
            self.assertFalse(path.parent.exists())
            transfers = self.files.Transfers.__new__(self.files.Transfers)
            transfers.app, transfers.compare = SimpleNamespace(window=None), False
            toggle = Mock()
            setting = path.with_name("conflict-view")
            for value, data in ((True, b"compare"), (False, b"corner")):
                toggle.get_active.return_value = value
                transfers.toggle_compare(toggle)
                self.assertEqual(setting.read_bytes(), data)
                self.assertEqual(self.files.compare_enabled(), value)

            # Simulate unsupported file types even on hosts without mkfifo/symlinks.
            toggle.get_active.return_value = True
            for kind in (stat.S_IFIFO, stat.S_IFLNK, stat.S_IFDIR):
                with self.subTest(kind=kind):
                    setting.write_bytes(b"compare")
                    info = SimpleNamespace(st_mode=kind, st_size=7)
                    with patch.object(Path, "lstat", return_value=info):
                        self.assertFalse(self.files.compare_enabled())
                        transfers.toggle_compare(toggle)
                    self.assertFalse(transfers.compare)
                    toggle.set_active.assert_called_with(False)
                    self.assertEqual(setting.read_bytes(), b"compare")
            # The entry can also be swapped between lstat and open.
            with patch.object(os, "fstat", return_value=SimpleNamespace(st_mode=stat.S_IFIFO)):
                self.assertFalse(self.files.compare_enabled())

    def pane(self):
        p = self.ui.Pane.__new__(self.ui.Pane)
        p.pid, p.live, p.ended = 11, True, False
        p.app = SimpleNamespace(closed=False, window=None, ws=self.ui.Workspace())
        p.app.ws.add(p)
        p.title, p.socket, p.endpoint, p.control_dir = "bash", None, None, None
        p.term = Mock()
        p.term.get_pty.return_value.get_fd.return_value = 7
        self.group = p.pid
        get_group = patch.object(os, "tcgetpgrp", side_effect=lambda fd: self.group, create=True)
        get_group.start()
        self.addCleanup(get_group.stop)
        self.probe = Mock(return_value=(None, None))
        self.ui.inspect_foreground = self.probe
        self.clip = self.adapter.Gtk.Clipboard.get.return_value.wait_for_text
        self.clip.return_value = "simple"
        return p

    def test_paste_manual_exit_during_confirmation(self):
        from vp_core import Endpoint

        p = self.pane()
        self.group = 22
        self.probe.return_value = ("private-master", Endpoint.parse("box"))
        self.clip.return_value = "a\nb"

        def accept(*args):
            # SFTP has never been opened; p.socket stays None throughout.
            self.group = p.pid
            self.probe.return_value = (None, None)
            return True

        self.adapter.alert.side_effect = accept
        p.paste()
        self.adapter.alert.assert_called_once()
        p.term.paste_text.assert_not_called()
        p.term.feed_child.assert_not_called()
        self.assertIn("box", self.adapter.alert.call_args.args[2])

    def test_paste_foreground_changes_while_reading(self):
        from vp_core import Endpoint

        p = self.pane()
        for old, new, first, last in (
            (22, 11, ("master", Endpoint.parse("box")), (None, None)),
            (11, 22, (None, None), ("master", Endpoint.parse("box"))),
            (22, 22, ("first", Endpoint.parse("box")), ("second", Endpoint.parse("box"))),
            (22, 33, (False, None), (False, None)),
        ):
            with self.subTest(old=old, new=new):
                self.group = old
                self.probe.return_value = first
                p.term.reset_mock()

                def read():
                    self.group = new
                    self.probe.return_value = last
                    return "simple"

                self.clip.side_effect = read
                p.paste()
                self.assertEqual(self.group, new)
                p.term.paste_text.assert_not_called()
                p.term.feed_child.assert_not_called()

    def test_paste_menu_does_not_follow_a_new_job(self):
        p = self.pane()
        p.app.select = Mock()
        p.term.get_has_selection.return_value = False
        self.group = 22
        self.probe.return_value = (False, None)
        menu = Mock()
        menu.get_children.return_value = (Mock(), Mock(), Mock())
        event = SimpleNamespace(button=3, state=0, type=self.adapter.Gdk.EventType.BUTTON_PRESS)
        with patch.object(self.ui, "menu_for", return_value=menu) as popup:
            p.clicked(p.term, event)
        self.group = 33
        dict(popup.call_args.args[0])["Вставить"]()
        self.clip.assert_not_called()

    def test_legacy_paste_checks_after_encoding(self):
        p = self.pane()
        del p.term.paste_text
        self.group = 22
        self.probe.return_value = (False, None)

        fixture = self

        class Text(str):
            def encode(self, encoding="utf-8", errors="strict"):
                fixture.group = p.pid
                return super().encode(encoding, errors)

        self.clip.return_value = Text("текст")
        p.paste()
        self.assertEqual(self.group, p.pid)
        p.term.feed_child.assert_not_called()

    def test_paste_requires_real_foreground_but_not_sftp(self):
        from vp_core import Endpoint

        p = self.pane()
        self.clip.return_value = "текст"
        self.group = 0
        p.paste()
        self.clip.assert_not_called()
        p.term.paste_text.assert_not_called()
        for group, actual, managed in (
            (11, (None, None), None),
            (22, (False, None), None),  # editor, another local program or SSH before login
            (22, ("master", Endpoint.parse("box")), None),
            (11, (None, None), Endpoint.parse("managed")),
        ):
            with self.subTest(group=group, actual=actual, managed=managed):
                self.group = group
                self.probe.return_value = actual
                p.endpoint = managed
                p.socket = "connecting" if managed else False
                p.paste()
                p.term.paste_text.assert_called_once_with("текст")
                p.term.paste_text.reset_mock()
        del p.term.paste_text
        p.paste()
        p.term.feed_child.assert_called_once_with("текст".encode())


class Sessions(unittest.TestCase):
    def test_connection_summary_shows_target_not_private_metadata(self):
        import vp_core as v

        host = v.Endpoint.parse("Dev@[2001:db8::1]:2201")
        key = str(Path.cwd() / "private-identity")
        for mode, title in (
            ("auto", "Автоматически"),
            ("password", "Пароль"),
            ("key", "SSH-ключ"),
            ("agent", "SSH-агент"),
        ):
            target = v.SSHProfile(
                host, "nickname", "private-group", mode, key if mode == "key" else ""
            )
            text = v.ssh_details(target, ready=True, ended=False)
            self.assertIn(host.label, text)
            self.assertIn(title, text)
            self.assertIn("OpenSSH", text)
            self.assertIn("Сеанс открыт", text)
            for value in ("nickname", "private-group", "private-identity", "IdentityFile"):
                self.assertNotIn(value, text)
        direct = v.Endpoint.parse("box")
        pending = v.ssh_details(direct, ready=False, ended=False)
        self.assertIn("box:22", pending)
        self.assertIn("вход не подтверждён", pending)
        stopped = v.ssh_details(direct, ready=True, ended=True)
        self.assertIn("Сеанс завершён", stopped)
        self.assertNotIn("Сеанс открыт", stopped)

    def test_editor_layout(self):
        import vp_core as v

        with tempfile.TemporaryDirectory() as home:
            path = v.profile_file(home)
            self.assertTrue(hasattr(v, "editor_layout"), "No SSH editor preference")
            self.assertEqual(v.editor_layout(path), "inline")
            self.assertFalse(path.parent.exists())
            v.set_editor_layout(path, "wide")
            self.assertEqual(v.editor_layout(v.profile_file(home)), "wide")
            setting = path.with_name("ssh-editor-layout")
            self.assertEqual(list(path.parent.iterdir()), [setting])
            self.assertEqual(setting.read_bytes(), b"wide\n")
            with self.assertRaises(ValueError):
                v.set_editor_layout(path, "other")
            self.assertEqual(v.editor_layout(path), "wide")
            v.set_editor_layout(path, "inline")
            self.assertEqual(v.editor_layout(path), "inline")
            setting.write_bytes(b"corrupt")
            self.assertEqual(v.editor_layout(path), "inline")
            self.assertEqual(setting.read_bytes(), b"corrupt")
            setting.unlink()
            setting.mkdir()
            self.assertEqual(v.editor_layout(path), "inline")
            with self.assertRaises((ValueError, OSError)):
                v.set_editor_layout(path, "wide")
            self.assertTrue(setting.is_dir())

    def test_reconnect_setting(self):
        import vp_core as v

        with tempfile.TemporaryDirectory() as home:
            path = v.profile_file(home)
            pref = v.ReconnectPolicy(path)
            self.assertTrue(pref.enabled())
            self.assertFalse(path.parent.exists())
            pref.set_enabled(False)
            self.assertFalse(pref.enabled())
            other = v.ReconnectPolicy(path)
            self.assertFalse(other.enabled())
            self.assertEqual(list(path.parent.iterdir()), [pref.path])
            self.assertEqual(pref.path.read_bytes(), b"off\n")
            other.set_enabled(True)
            self.assertTrue(pref.enabled())
            pref.path.write_bytes(b"not a setting")
            self.assertFalse(pref.enabled())
            pref.path.unlink()
            pref.path.mkdir()
            self.assertFalse(pref.enabled())
            with self.assertRaises((ValueError, OSError)):
                pref.set_enabled(True)
            self.assertTrue(pref.path.is_dir())
            self.assertFalse(pref.enabled())

    def test_reconnect_only_after_transport_exit(self):
        import vp_core as v

        # VTE supplies waitpid status, not a decoded exit code.
        self.assertTrue(v.ssh_interrupted(255 << 8))
        self.assertTrue(v.ssh_interrupted(15))
        for normal in (0, 1 << 8, 42 << 8, 130 << 8):
            self.assertFalse(v.ssh_interrupted(normal))

    def test_legacy_case_and_user(self):
        import vp_core as v

        with tempfile.TemporaryDirectory() as home:
            path = v.profile_file(home)
            path.parent.mkdir()
            legacy = b"dev@oldhost\ndev@OLDHOST:22\nDev@oldhost\n"
            path.write_bytes(legacy)
            book = v.SSHBook(path)
            book.set_view("drawer")
            self.assertEqual(
                [p.label for p in v.SSHBook(path).items], ["dev@oldhost", "Dev@oldhost"]
            )
            self.assertEqual(path.read_bytes(), legacy)

    def test_quick_target_and_search(self):
        import vp_core as v

        with tempfile.TemporaryDirectory() as home:
            book = v.SSHBook(v.profile_file(home))
            a = v.SSHProfile(v.Endpoint.parse("dev@build:22"), "Сборка", "QA", "agent")
            b = v.SSHProfile(v.Endpoint.parse("dev@build:2200"), "Запасной", "", "auto", "", True)
            book.save(a)
            book.save(b)
            self.assertEqual(book.choices("dev@build:22")[0], a)
            self.assertEqual(book.choices("dev@build")[0], a)
            self.assertEqual(book.choices("QA"), [a])
            self.assertEqual(book.choices("2200"), [b])
            self.assertEqual(book.choices("dev@build", True), [])
            self.assertEqual(book.choices("dev@BUILD:22")[0], a)
            self.assertEqual(book.choices("dev@build:2", True), [])
            self.assertEqual(book.choices("dev@build:0"), [])
            self.assertEqual(book.choices("dev@build:2")[0].label, "dev@build:2")
            with self.assertRaises(ValueError):
                book.save(v.SSHProfile(v.Endpoint.parse("dev@BUILD")))
            self.assertEqual(book.choices("", True), [b])
            quick = book.choices("build:2200")[0]
            self.assertEqual(quick.label, "build:2200")
            self.assertEqual(quick.auth, "auto")
            self.assertNotIn(quick, book.items)
            self.assertFalse(book.choices("dev@build -o Test=yes"))
            self.assertEqual(book.choices("", group="QA"), [a])

    def test_group_choices_follow_saved_profiles(self):
        from dataclasses import replace

        import vp_core as v

        with tempfile.TemporaryDirectory() as home:
            path = v.profile_file(home)
            book = v.SSHBook(path)
            self.assertTrue(hasattr(book, "groups"), "No shared editor/filter group list")
            self.assertEqual(book.groups(), [])
            self.assertFalse(book.path.exists())
            for i, group in enumerate(("Работа", "qa", "", "QA", "Работа", "архив")):
                book.save(v.SSHProfile(v.Endpoint.parse(f"box{i}"), group=group))
            self.assertEqual(book.groups(), ["QA", "qa", "архив", "Работа"])
            old = book.find(group="qa")[0]
            self.assertEqual(old.label, "box1")
            book.save(replace(old, group="А" * 64), old)
            book.remove(book.find(group="Работа")[0])
            self.assertEqual(v.SSHBook(path).groups(), ["QA", "А" * 64, "архив", "Работа"])
            book.remove(book.find(group="Работа")[0])
            self.assertNotIn("Работа", book.groups())
            for bad in ("x" * 65, "tab\tname"):
                with self.assertRaises(ValueError):
                    replace(old, group=bad)

    def test_manager_row_window(self):
        # Exercise the actual window calculation without importing GTK on Windows.
        import runpy
        from types import SimpleNamespace
        from unittest.mock import patch

        gtk = SimpleNamespace(Orientation=SimpleNamespace(VERTICAL=1))
        adapter = SimpleNamespace(
            Gtk=gtk, GLib=None, Pango=None, alert=None, label=None, pack=None, style=None
        )
        with patch.dict("sys.modules", vp_gtk=adapter):
            manager = runpy.run_path(str(Path(__file__).with_name("vp_manager.py")))
        self.assertIn("row_window", manager.keys())
        window = manager["row_window"]
        self.assertEqual(window(0, 0, 12), (0, 0))
        self.assertEqual(window(3, 0, 12), (0, 3))
        for start in range(4096):
            first, stop = window(4096, start, 21)
            self.assertTrue(0 <= first <= start < stop <= 4096)
            self.assertGreaterEqual(stop, min(4096, start + 21))
            self.assertLess(stop - first, 128)

    def test_large_book_round_trip(self):
        import json
        from dataclasses import replace

        import vp_core as v

        with tempfile.TemporaryDirectory() as home:
            path = v.profile_file(home)
            path.parent.mkdir()
            rows = [
                dict(
                    address=f"dev@node-{i:04}",
                    name=f"Сервер {i:04}",
                    group=f"Группа {i % 80}",
                    auth="agent",
                    key="",
                    favorite=i == 3000,
                )
                for i in range(4096)
            ]
            target = v.SSHBook(path).path
            data = dict(version=1, view="drawer", items=rows)
            target.write_text(json.dumps(data), encoding="utf-8")
            book = v.SSHBook(path)
            self.assertEqual(len(book.choices()), 4096)
            self.assertEqual(book.choices()[0], book.items[3000])
            last = book.items[-1]
            self.assertEqual(book.choices("СЕРВЕР 4095"), [last])
            self.assertEqual(book.choices("dev@NODE-4095:22"), [last])
            self.assertIn(last, book.choices(group=last.group))
            self.assertEqual(book.choices(last.label, favorites=True), [])
            self.assertEqual(book.choices(last.label, group="Другая"), [])
            updated = replace(last, group="Архив", color="iris")
            book.save(updated, last)
            book.set_view("catalog")
            reopened = v.SSHBook(path)
            self.assertEqual(reopened.items, book.items)
            self.assertEqual(reopened.items[-1], updated)
            before = target.read_bytes()
            with self.assertRaisesRegex(ValueError, "4096"):
                reopened.save(v.SSHProfile(v.Endpoint.parse("overflow")))
            with self.assertRaisesRegex(ValueError, "адрес"):
                reopened.save(v.SSHProfile(v.Endpoint.parse("dev@NODE-4095:22")))
            self.assertEqual(target.read_bytes(), before)
            self.assertEqual(reopened.items, book.items)
            reopened.remove(updated)
            self.assertEqual(v.SSHBook(path).items, book.items[:-1])
            rows.append(dict(rows[0], address="overflow"))
            invalid = json.dumps(data).encode()
            target.write_bytes(invalid)
            with self.assertRaises(ValueError):
                v.SSHBook(path)
            self.assertEqual(target.read_bytes(), invalid)

    def test_book_size_limits_no_partial_migration(self):
        import vp_core as v

        with tempfile.TemporaryDirectory() as home:
            path = v.profile_file(home)
            path.parent.mkdir()
            legacy = b"".join(f"n{i}\n".encode() for i in range(4096))
            path.write_bytes(legacy + b"extra\n")
            with self.assertRaises(ValueError):
                v.SSHBook(path)
            self.assertEqual(path.read_bytes(), legacy + b"extra\n")
            path.write_bytes(legacy)
            book = v.SSHBook(path)
            self.assertFalse(book.path.exists())
            book.set_view("drawer")
            self.assertEqual(len(v.SSHBook(path).items), 4096)
            self.assertEqual(path.read_bytes(), legacy)
            before = book.path.read_bytes()
            self.assertEqual(book.limit, 8 * 1024 * 1024)
            book.limit = len(before)
            old = book.items[-1]
            with self.assertRaises(ValueError):
                book.save(v.SSHProfile(old.endpoint, name="Слишком длинно"), old)
            self.assertEqual(book.path.read_bytes(), before)
            self.assertEqual(book.items[-1], old)
            with book.path.open("wb") as f:
                f.truncate(v.SSHBook.limit + 1)
            with self.assertRaises(ValueError):
                v.SSHBook(path)
            self.assertEqual(book.path.stat().st_size, v.SSHBook.limit + 1)

    def test_private_book_validation(self):
        import vp_core as v

        with tempfile.TemporaryDirectory() as home:
            path = v.profile_file(home)
            endpoint = v.Endpoint.parse("lab@test")
            for entry in ("/tmp/%h", "/tmp/${HOME}/x", "/tmp/secret\nfoo", "relative"):
                with self.assertRaises(ValueError):
                    v.SSHProfile(endpoint, auth="key", key=entry)
            book = v.SSHBook(path)
            book.save(v.SSHProfile(endpoint))
            for content in [
                b"{}",
                b'{"version":1,"view":"palette","items":[{"address":"dev@test","password":"bad"}]}',
                b"[]",
            ]:
                book.path.write_bytes(content)
                with self.assertRaises(ValueError):
                    v.SSHBook(path)
                self.assertEqual(content, book.path.read_bytes())

    def test_profile_color(self):
        import json
        from dataclasses import replace

        import vp_core as v

        with tempfile.TemporaryDirectory() as home:
            path = v.profile_file(home)
            book = v.SSHBook(path)
            old = v.SSHProfile(v.Endpoint.parse("lab@host"), "Тест")
            book.save(old)
            raw = book.path.read_bytes()
            self.assertNotIn(b'"color"', raw)
            loaded = v.SSHBook(path).items[0]
            self.assertEqual(getattr(loaded, "color", None), "")
            self.assertEqual(len(v.PROFILE_COLORS), 6)
            for color in v.PROFILE_COLORS:
                current = replace(old, color=color)
                self.assertEqual(current.commands("/tmp/test"), old.commands("/tmp/test"))
                book.save(current, book.items[0])
                self.assertEqual(v.SSHBook(path).items, [current])
            book.save(old, book.items[0])
            self.assertEqual(book.path.read_bytes(), raw)
            for invalid in [True, 1, None, [], {}, "#fff", "jade; color: red"]:
                data = json.loads(raw)
                data["items"][0]["color"] = invalid
                bad = json.dumps(data).encode()
                book.path.write_bytes(bad)
                with self.assertRaises(ValueError):
                    v.SSHBook(path)
                self.assertEqual(book.path.read_bytes(), bad)

    def test_book(self):
        import vp_core as v

        with tempfile.TemporaryDirectory() as home:
            path = v.profile_file(home)
            old = v.Endpoint.parse("lab@server:2222")
            v.remember(path, old)
            original = path.read_bytes()
            book = v.SSHBook(path)
            self.assertEqual(book.view, "palette")
            self.assertEqual(book.items[0].endpoint, old)
            self.assertFalse(book.path.exists())
            record = v.SSHProfile(old, "Сборка", "Работа", "agent", "", True)
            book.save(record, book.items[0])
            book.set_view("drawer")
            other = v.SSHProfile(v.Endpoint.parse("dev@second"))
            book.save(other)
            reopened = v.SSHBook(path)
            self.assertEqual(reopened.view, "drawer")
            self.assertEqual(reopened.find("РАБОТ", True), [record])
            self.assertEqual(reopened.find("2222"), [record])
            self.assertEqual(path.read_bytes(), original)
            with self.assertRaises(ValueError):
                reopened.save(record)
            with self.assertRaises(ValueError):
                book.save(v.SSHProfile(old, "bad\nname"))
            reopened.remove(record)
            self.assertEqual(v.SSHBook(path).items, [other])
            with self.assertRaises(ValueError):
                book.set_view("catalog")
            book.path.write_bytes(b"bad data")
            with self.assertRaises(ValueError):
                v.SSHBook(path)
            self.assertEqual(book.path.read_bytes(), b"bad data")

    def test_ssh_modes(self):
        import vp_core as v

        endpoint = v.Endpoint.parse("lab@server:2222")
        with tempfile.TemporaryDirectory() as home:
            key = Path(home) / "тест key"
            key.write_text("fixture only")
            for mode in ("auto", "password", "key", "agent"):
                profile = v.SSHProfile(
                    endpoint, "Name", "G", mode, str(key) if mode == "key" else ""
                )
                master, files = profile.commands("/tmp/sock")
                self.assertEqual(files, endpoint.commands("/tmp/sock")[1])
                self.assertIn("ForwardAgent=no", master)
                self.assertIn("StrictHostKeyChecking=ask", master)
                if mode == "key":
                    self.assertEqual(master[master.index("-i") + 1], str(key))
                    self.assertIn("IdentitiesOnly=yes", master)
                    self.assertIn("IdentityAgent=none", master)
                if mode == "password":
                    self.assertIn("PreferredAuthentications=password", master)
                if mode == "agent":
                    self.assertIn("IdentityFile=none", master)
                if mode == "auto":
                    self.assertEqual(master, endpoint.commands("/tmp/sock")[0])
            with self.assertRaises(ValueError):
                v.SSHProfile(endpoint, auth="key", key="-x")
            with self.assertRaises(ValueError):
                v.SSHProfile(endpoint, auth="agent", key="secret")
            with self.assertRaises(ValueError):
                v.SSHProfile(endpoint, auth="unknown")

    def test_active_metrics(self):
        import vp_core as core

        self.assertTrue(hasattr(core, "transfer_metrics"))
        metrics = core.transfer_metrics
        self.assertEqual(metrics([(10, 100, 10), (250, 300, 5)]), (65, 51, 3))
        self.assertEqual(metrics([(10, 100, 10), (0, None, 0)]), (None, 1, None))
        self.assertEqual(metrics([(0, 0, 1)]), (None, 0, None))
        self.assertEqual(metrics([(0, 100, 1)]), (0, 0, None))
        self.assertEqual(metrics([(100, 100, 2)]), (99, 50, None))
        self.assertEqual(metrics([]), (None, 0, None))

    def test_file_clipboard(self):
        from vp_core import action

        self.assertEqual(action("v", False, False, True), "paste_files")
        from vp_core import local_uris

        self.assertIsNone(action("v", False, True, True))
        self.assertEqual(
            local_uris(["file:///tmp/%D0%AF%20x", "file://localhost/tmp/-test"]),
            ["/tmp/Я x", "/tmp/-test"],
        )
        for bad in [
            "https://example.org",
            "file://other/tmp/z",
            "file:///tmp/foo%0A",
            "file:///tmp/%FF",
            "file:///tmp/../x",
            "file:abc",
            "file:///tmp/x?q",
        ]:
            with self.assertRaises(ValueError):
                local_uris(["file:///tmp/ok", bad])

    def test_manual_retry(self):
        import vp_manual as m

        self.assertTrue(hasattr(m, "retry_target"))
        for args in (["box"], ["-p", "2202", "user@server"], ["-p22", "-l", "dev", "box"]):
            target = m.retry_target(args)
            self.assertEqual(target.label, m.interactive(args).label)
            first, files = target.commands("/tmp/test-one")
            self.assertEqual(first, [m.SSH, *m.OPTIONS, "/tmp/test-one", *args])
            self.assertIn("ProxyCommand=/bin/false", files)
            self.assertNotIn("/tmp/test-one", target.commands("/tmp/test-two")[0])
        for args in (
            ["-F", "custom", "lab"],
            ["-i", "key", "box"],
            ["box", "uptime"],
            ["-o", "anything", "box"],
            ["-p", "0", "x"],
            ["host;echo"],
            ["x\ny"],
        ):
            self.assertIsNone(m.retry_target(args))

    def test_manual(self):
        from vp_manual import interactive

        for args in (
            ["host", "ls"],
            ["-N", "host"],
            ["-S", "socket", "host"],
            ["-o", "Foo=x", "host"],
            ["-p", "65536", "a"],
            ["-V"],
            ["-t", "--", "-test"],
        ):
            self.assertIsNone(interactive(args))
        self.assertEqual(
            interactive(["-i", "/id file", "-p2222", "-l", "test", "rff"]).label, "test@rff:2222"
        )
        self.assertEqual(interactive(["test@::1"]).label, "test@[::1]")

    def test_connections(self):
        from vp_core import Endpoint, profile_file, profiles, remember

        with tempfile.TemporaryDirectory() as home:
            path = profile_file(Path(home))
            self.assertEqual(profiles(path), [])
            self.assertFalse(path.exists())
            host = Endpoint.parse("dev@[::1]:2200")
            self.assertEqual(host.label, "dev@[::1]:2200")
            for bad in [
                "user:password@hostname",
                "host command",
                "127.0.0.1:0",
                "x@y@z",
                "-oX",
                "x\n",
                "x:65536",
                "x:1 -t",
                "a;b",
                "user@[-o]",
                "",
            ]:
                with self.assertRaises(ValueError, msg=bad):
                    Endpoint.parse(bad)
            plain = Endpoint.parse("alice@my-host.local")
            self.assertEqual(plain.port, 22)
            remember(path, plain)
            remember(path, host)
            remember(path, plain)
            self.assertEqual(profiles(path), [plain, host])
            master, sub = host.commands("/tmp/vulp-123/a")
            self.assertIn("StrictHostKeyChecking=ask", master)
            self.assertEqual(master[-2:], ["--", "dev@::1"])
            self.assertNotIn("sftp", master)
            self.assertIn("BatchMode=yes", sub)
            self.assertIn("StrictHostKeyChecking=yes", sub)
            self.assertIn("ProxyCommand=/bin/false", sub)
            self.assertEqual(sub[-3:], ["--", "dev@::1", "sftp"])
            for argv in [master, sub]:
                self.assertIn("/tmp/vulp-123/a", argv)
                self.assertIn("2200", argv)
                self.assertIn("ClearAllForwardings=yes", argv)
                self.assertEqual(argv[:3], ["/usr/bin/ssh", "-F", "none"])

    def test_drop_path_text(self):
        import shlex
        import vp_core

        self.assertTrue(hasattr(vp_core, "drop_path_text"))
        files = ["/home/user/тест 1", "/tmp/some'file", "/tmp/a $(foo); $b"]
        text = vp_core.drop_path_text(files)
        self.assertEqual(shlex.split(text), files)
        self.assertNotIn("\n", text)
        for bad in (
            [],
            ["rel"],
            ["/tmp/../x"],
            ["/tmp/a\nb"],
            ["/tmp/a\rb"],
            ["/tmp/a\u202eb"],
            ["/tmp/\x1b[A"],
        ):
            with self.assertRaises(ValueError):
                vp_core.drop_path_text(bad)

    def test_file_ranges(self):
        from vp_core import MarkSet

        m = MarkSet(5)
        self.assertTrue(hasattr(m, "select_all"))
        m.select_all()
        self.assertEqual(m.indices(-1), [0, 1, 2, 3, 4])
        m.select_range(1, 3)
        self.assertEqual(m.indices(4), [1, 2, 3])
        m.select_range(4, 1)
        self.assertEqual(m.indices(0), [3, 4])
        m.toggle(0)
        m.select_range(1, 4, additive=True)
        self.assertEqual(m.indices(2), [0, 1, 3, 4])
        m.select_range(9, 0)
        self.assertEqual(m.indices(2), [0, 1, 3, 4])
        empty = MarkSet(0)
        empty.select_all()
        empty.select_range(0, -1)
        self.assertEqual(empty.indices(0), [])

    def test_mark(self):
        from vp_core import MarkSet

        m = MarkSet(3)
        self.assertEqual(m.toggle(0), 1)
        self.assertEqual(m.toggle(2), 2)
        self.assertEqual(m.indices(1), [0, 2])
        m.toggle(0)
        m.toggle(2)
        self.assertEqual(m.indices(1), [1])
        self.assertEqual(MarkSet(0).indices(-1), [])

    def test_shortcuts(self):
        from vp_core import action

        self.assertEqual(action("E", True, True, False), "horizontal")
        self.assertEqual(action("O", True, True, False), "vertical")
        self.assertEqual(action("K", True, False, False), "ssh")
        self.assertEqual(action("S", True, True, False), "ssh_catalog")
        self.assertEqual(action("Right", False, False, True), "Right")
        self.assertEqual(action("ISO_Left_Tab", True, True, False), "prev")
        self.assertEqual(action("2", False, False, True), "tab2")
        for key in ("F10", "Insert", "Tab", "a", "Right"):
            self.assertIsNone(action(key, False, False, False))
        self.assertIsNone(action("c", True, False, False))
        self.assertEqual(action("v", True, False, True), "quick_paste")
        self.assertEqual(action("v", True, False, False), "paste")

    def test_tab_order(self):
        from vp_core import Workspace

        w = Workspace()
        first, mid, last = (w.add(object()) for _ in range(3))
        split = object()
        w.go(1)
        w.split("vertical", lambda: split)
        self.assertTrue(hasattr(w, "reorder"), "No tab reordering")
        self.assertTrue(w.reorder(mid, first))
        self.assertEqual(w.pages, [mid, first, last])
        self.assertIs(w.focus, split)
        self.assertTrue(w.reorder(mid, last))
        self.assertEqual(w.pages, [first, last, mid])
        self.assertFalse(w.reorder(mid, mid))
        self.assertEqual(mid.axis, "vertical")
        self.assertIs(w.focus, split)
        w.go(0)
        duplicate = w.add(object(), adjacent=True)
        self.assertEqual(w.pages, [first, duplicate, last, mid])
        w.remove(last.current)
        self.assertFalse(w.reorder(mid, last))
        self.assertFalse(w.reorder(last, first))
        self.assertEqual(w.pages, [first, duplicate, mid])
        self.assertIs(w.page, duplicate)

    def test_workspace(self):
        from vp_core import Workspace

        w = Workspace()
        a, b, c = object(), object(), object()
        w.add(a)
        w.add(b)
        self.assertIs(w.focus, b)
        w.split("horizontal", lambda: c)
        self.assertIs(w.focus, c)
        w.move("Left")
        self.assertIs(w.focus, b)
        w.split("vertical", lambda: self.fail("split restarted a live session"))
        w.move("Down")
        self.assertIs(w.focus, c)
        w.move("Left")
        self.assertIs(w.focus, a)
        w.go(1)
        self.assertIs(w.focus, c)
        w.remove(b)
        self.assertIs(w.focus, c)
        w.remove(a)
        self.assertIs(w.focus, c)
        w.remove(c)
        self.assertIsNone(w.focus)


if __name__ == "__main__":
    unittest.main()
