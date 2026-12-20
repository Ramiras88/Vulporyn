"""Synthetic 0.0.65 policy and controller checks; no GI, sessions or home files."""
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from vp_core import Endpoint, SSHProfile, Workspace
import vp_suggest as s


class Settings(unittest.TestCase):
    def test_existing_master_defaults_and_private_roundtrip(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'suggestions'
            self.assertFalse(s.enabled(path))
            s.set_enabled(path, True)
            opts = s.Options.load(path)
            self.assertEqual((opts.popular, opts.history, opts.count, opts.history_first, opts.minimum,
                              opts.muted), (True, False, False, True, 2, frozenset()))
            profile = SSHProfile(Endpoint.parse('lab@127.0.0.1:22101'), 'fixture')
            pane = SimpleNamespace(catalog_saved=True, endpoint=profile)
            ref = s.profile_id(pane)
            self.assertEqual(len(ref), 64)
            pane.catalog_saved = False
            self.assertIsNone(s.profile_id(pane))
            saved = replace(opts, history=True, count=True, popular=False, history_first=False,
                            minimum=4, muted=frozenset([ref]))
            saved.save(path)
            self.assertTrue(s.enabled(path))
            self.assertEqual(s.Options.load(path), saved)
            data = path.with_name('hints.v1').read_bytes()
            for private in (b'fixture', b'127.0.0.1', b'lab@'):
                self.assertNotIn(private, data)
            for bad in (dict(muted={'fixture'}), dict(minimum=1), dict(history=1)):
                with self.assertRaises(ValueError):
                    replace(opts, **bad).save(path)
            path.with_name('hints.v1').write_bytes(b'{"history":true}')
            self.assertEqual(s.Options.load(path), opts)
            with patch('vp_core._read_book', side_effect=AssertionError), patch('vp_core._atomic_setting', side_effect=AssertionError):
                saved.save(None)
                self.assertEqual(s.Options.load(None), opts)


class Decisions(unittest.TestCase):
    def test_one_filtered_frame_two_orders_and_priority(self):
        from vp_history import parse
        data = (b'VPH1\ngit show\ngit show\ngit status\ngit diff\ngit status\ngit remote\n'
                b'git login\ngit login\ncat <<EOF\ngit remote\ngit remote\n')
        self.assertEqual(parse(data), ('git remote', 'git status', 'git diff', 'git show'))
        ranked = parse(data, ranked=True)
        self.assertEqual(ranked, ('git status', 'git show', 'git remote', 'git diff'))
        many = b'VPH1\nls /srv\nls /srv\n' + b''.join(f'ls /srv/{i}\n'.encode() for i in range(300))
        self.assertEqual(len(parse(many, ranked=True)), 256)
        self.assertEqual(parse(many, ranked=True)[0], 'ls /srv')
        opts = s.Options(history=True)
        rows = opts.rows(ranked)
        self.assertEqual(tuple(cmd for cmd, _ in rows[:4]), ranked)
        self.assertEqual(len(set(cmd for cmd, _ in rows)), len(rows))
        self.assertEqual(rows[0][1], 'История')
        self.assertEqual(replace(opts, history_first=False).rows(ranked)[:len(s.CATALOGUE)], s.CATALOGUE)
        self.assertEqual(s.Options().rows(ranked), s.CATALOGUE)
        self.assertEqual(s.Options(popular=False).rows(ranked), ())
        self.assertFalse(opts.matches(rows, 'g'))
        self.assertFalse(opts.matches(rows, 'Gi'))
        self.assertEqual(opts.matches(rows, 'git s')[0][0], 'git status')
        self.assertEqual(opts.matches(rows, 'TAT', details=True)[0][0], 'git status')
        self.assertNotIn('git status', dict(opts.matches(rows, 'git status')))

    def test_threshold_tab_profile_and_button_edges(self):
        app = SimpleNamespace(suggestions=False, hints=s.Options(minimum=4), ws=Workspace())
        p = SimpleNamespace(app=app, catalog_saved=True,
                            endpoint=SSHProfile(Endpoint.parse('lab@127.0.0.1:22101')))
        tab = app.ws.add(p)
        self.assertFalse(s.allowed(p))
        app.suggestions = True
        self.assertTrue(s.allowed(p))
        tab.hints_muted = True
        self.assertFalse(s.allowed(p))
        tab.hints_muted = False
        app.hints = replace(app.hints, muted=frozenset([s.profile_id(p)]))
        self.assertFalse(s.allowed(p))
        app.hints = s.Options(popular=False, history=True)
        self.assertFalse(s.allowed(p, local=True))
        self.assertTrue(s.allowed(p))
        app.hints = s.Options(popular=False)
        self.assertFalse(s.allowed(p))
        prefix = s.Prefix(4)
        for c in 'git':
            prefix.advance(c)
            self.assertFalse(prefix.matches)
        prefix.advance(' ')
        self.assertTrue(prefix.matches)
        obj = s.Suggestions.__new__(s.Suggestions)
        obj.pane, obj.prefix, obj.index, obj.expanded, obj.visible = Mock(), prefix, 0, False, True
        obj.anchor = lambda: (10, 5, 9, 20)
        obj.pane.term.get_allocated_width.return_value = 200
        obj.pane.app.hints = s.Options()
        self.assertIsNone(obj.badge())
        obj.pane.app.hints = s.Options(count=True)
        obj.badge_box = obj.badge()
        x, y, w, h = obj.badge_box
        self.assertEqual(obj.hit(SimpleNamespace(x=x+1, y=y+1)), 'list')
        obj.pane.term.get_allocated_width.return_value = x + w - 1
        self.assertIsNone(obj.badge())
        self.assertIsNone(obj.hit(SimpleNamespace(x=x+1, y=y+1)))


class Draft(unittest.TestCase):
    def setUp(self):
        import sys
        from vp_core import Shortcuts
        gtk = Mock(CTRL=4, SHIFT=1, ALT=8)
        gtk.pack.side_effect = lambda box, item, *args: item
        gtk.style.side_effect = lambda widget, *args: widget
        gtk.label.side_effect = lambda *a, **k: Mock()
        gtk.Gdk.keyval_name.side_effect = str
        gtk.shortcut_key.side_effect = lambda _, e: e.keyval
        gtk.Gtk.Button.side_effect = lambda *args, **kwargs: Mock()
        manager = Mock()
        manager.control.side_effect = lambda *args: Mock()
        with patch.dict(sys.modules, vp_gtk=gtk, vp_manager=manager, vp_commands_ui=Mock()):
            sys.modules.pop('vp_history_ui', None)
            import vp_history_ui as ui
        self.ui = ui
        self.p = p = Mock(catalog_saved=True, endpoint=SSHProfile(Endpoint.parse('lab@127.0.0.1:22101')))
        self.app = p.app = Mock(ws=Workspace(), closed=False, suggestions=True, keys=Shortcuts(None))
        self.app.ws.add(p)
        self.route = ('/master', (1, 2, 3), 91, 91, 22, p.endpoint)
        p.monitor_route.return_value = self.route
        reader = patch.object(ui, 'Reader')
        self.reader = reader.start()
        self.addCleanup(reader.stop)
        self.worker = self.reader.return_value
        self.worker.is_alive.return_value = False
        self.worker.result = ('git show --stat', 'git status')

    def open(self, **kw):
        self.app.hints = s.Options(**kw)
        self.h = self.app.history = self.ui.InlineDraft(self.p, self.route)
        return self.h

    def type(self, text):
        self.h.draft.get_text.return_value = text
        self.h.draft.get_position.return_value = len(text)
        self.h.refresh()

    def press(self, key, mods=0):
        self.assertTrue(self.h.keyboard(self.h.draft, Mock(keyval=key, state=mods)))

    def test_default_popular_only_decline_and_off(self):
        h = self.open()
        self.assertEqual(h.state, 'ready')
        self.type('git s')
        self.assertEqual(h.hits[0], ('git status', 'Состояние'))
        self.press('Escape')
        self.assertIsNone(self.app.history)
        h = self.open(history=True)
        self.assertEqual(h.state, 'ask')
        self.assertEqual(h.host, 'lab@127.0.0.1:22101')
        h.cancel_action()
        self.type('git s')
        self.assertEqual(h.hits[0], ('git status', 'Состояние'))
        h.allow()
        self.app.suggestions = False
        self.assertFalse(h.tick())
        self.app.suggestions = True
        h = self.open(popular=False, history=True)
        h.cancel_action()
        self.assertIsNone(self.app.history)
        self.reader.assert_not_called()

    def test_one_consent_remap_list_detail_and_wipe(self):
        h = self.open(history=True)
        h.allow()
        h.allow()
        self.assertTrue(h.tick())
        self.assertEqual(h.state, 'ready')
        self.type('git s')
        self.assertEqual(h.hits[0], ('git show --stat', 'История'))
        self.press('Tab')
        self.press('Return')
        self.h.draft.set_text.assert_not_called()
        self.press('space', 4)
        self.assertTrue(h.expanded)
        self.press('Escape')
        self.assertFalse(h.expanded)
        with tempfile.TemporaryDirectory() as root:
            self.app.keys.path = Path(root) / 'shortcuts.v1'
            self.app.keys.assign('suggest', 'F9')
        self.press('space', 4)
        self.assertFalse(h.expanded)
        self.press('F9')
        self.press('Down')
        self.press('Tab')
        h.draft.set_text.assert_called_with('git status')
        self.type('STAT')
        self.press('F9')
        h.toggle_details()
        self.assertEqual(h.hits[0][0], 'git show --stat')
        h.insert(0)
        h.draft.set_text.assert_called_with('git show --stat')
        self.reader.assert_called_once_with(self.route[:3], ranked=True)
        self.worker.start.assert_called_once()
        self.app.hints = s.Options()
        self.assertFalse(h.tick())
        self.assertEqual((h.items, h.hits, h.state), ((), (), 'off'))
        h.draft.set_text.assert_called_with('')
        for row in h.labels:
            row.set_text.assert_called_with('')
        self.p.term.feed_child.assert_not_called()

    def test_late_response_after_replacement(self):
        h = self.open(history=True)
        h.allow()
        self.p.monitor_route.return_value = ('/master', (1, 2, 4), *self.route[2:])
        self.assertFalse(h.tick())
        self.worker.close.assert_called_once()
        self.assertFalse(h.items)
        self.assertIsNone(self.app.history)

    def test_explicit_status_and_replacement_while_loading(self):
        for result, expected in ((None, 'История недоступна'), ((), 'История пуста')):
            h = self.open(history=True, popular=False)
            self.worker.result = result
            h.allow()
            self.assertTrue(h.tick())
            self.assertFalse(h.items)
            self.assertEqual(h.source, expected)
            h.hint.set_text.assert_called_with(expected + ' · без отправки')
            self.press('Escape')
        h = self.open(history=True)
        h.allow()
        self.worker.is_alive.return_value = True
        self.app.hints = s.Options(history=True)
        self.assertFalse(h.tick())
        self.assertEqual(h.state, 'off')
        self.assertIsNone(self.app.history)

    def test_geometry_flips_clamps_and_stays_within_split(self):
        for w, height, cursor in ((235, 248, 210), (543, 305, 0), (245, 215, 90), (640, 130, 100)):
            x, y, width, top, rows = self.ui.draft_layout(w, height, w-10, cursor, 18, 38, 36, 28)
            self.assertTrue(0 <= x < x+width <= w)
            self.assertTrue(0 <= y <= height-38)
            self.assertTrue(0 <= top <= height-36-28*rows)
            self.assertTrue(0 < rows <= 5)
            self.assertTrue(top+36+28*rows <= y or top >= y+38)
        _, y, _, top, rows = self.ui.draft_layout(450, 480, 320, 450, 18, 38, 38, 28, 1)
        self.assertEqual(rows, 1)
        self.assertEqual(top + 38 + 28 + 2, y)

    def test_right_visible_at_end_not_midline_or_too_wide(self):
        h = self.open(count=True)
        self.type('git s')
        field = h.draft
        field.get_layout_offsets.return_value = (4, 3)
        field.get_layout.return_value.get_pixel_size.return_value = (40, 16)
        field.create_pango_layout.return_value.get_pixel_size.return_value = (40, 16)
        field.get_allocated_width.return_value = 220
        h.show_suffix()
        h.ghost.set_text.assert_called_with('tatus')
        h.badge.set_visible.assert_called_with(True)
        field.get_position.return_value = 1
        key = Mock(keyval='Right', state=0)
        self.assertFalse(h.keyboard(field, key))
        field.get_position.return_value = 5
        field.get_allocated_width.return_value = 80
        self.assertFalse(h.keyboard(field, key))
        field.set_text.assert_not_called()
        field.get_allocated_width.return_value = 220
        self.press('Right')
        field.set_text.assert_called_once_with('git status')
        self.p.term.feed_child.assert_not_called()


class Integration(unittest.TestCase):
    def setUp(self):
        import sys
        from vp_core import Shortcuts
        gtk = Mock(CTRL=4, SHIFT=1, ALT=8)
        modules = patch.dict(sys.modules, vp_gtk=gtk, vp_history_ui=Mock())
        modules.start()
        self.addCleanup(modules.stop)
        sys.modules.pop('vulporyn', None)
        import vulporyn as ui
        self.ui = ui
        self.app = a = ui.Desktop.__new__(ui.Desktop)
        a.ws, a.closed, a.keys, a.window = Workspace(), False, Shortcuts(None), Mock()
        a.manager = a.editor = a.spaces = a.sessions = a.search = a.file_editor = a.quick = a.compact = None
        a.hints, a.portable = s.Options(), True
        self.p = p = ui.Pane.__new__(ui.Pane)
        p.app, p.term, p.live, p.ended, p.panel = a, Mock(), True, False, None
        p.endpoint = SSHProfile(Endpoint.parse('lab@127.0.0.1:22101'))
        p.catalog_saved = True
        p.mux = p.tmux = False
        a.ws.add(p)
        a.window.get_focus.return_value = p.term
        self.route = ('/master', (1, 2, 3), 91, 91, 22, p.endpoint)
        p.monitor_route = Mock(return_value=self.route)
        self.panel = sys.modules['vp_history_ui']

    def test_dispatch_master_tab_and_profile_no_store(self):
        app, p = self.app, self.p
        app.run('suggest')
        self.panel.InlineDraft.assert_not_called()
        with patch('vp_core._atomic_setting', side_effect=AssertionError):
            app.toggle_suggestions(Mock(get_active=lambda: True))
            app.change_hints(history=True)
            app.run('suggest')
            self.panel.InlineDraft.assert_called_once_with(p, self.route)
            app.change_hints(muted=frozenset([s.profile_id(p)]))
            app.history.close.assert_called_once()
            app.history = None
            app.run('suggest')
            app.change_hints(muted=frozenset())
            app.ws.page.hints_muted = True
            app.run('suggest')
            app.ws.page.hints_muted = False
            app.window.get_focus.return_value = Mock()
            app.run('suggest')
            app.window.get_focus.return_value = p.term
            app.change_hints(popular=False, history=False)
            app.run('suggest')
            self.panel.InlineDraft.assert_called_once()
            p.open_history(self.route)
            self.panel.BashHistory.assert_called_once_with(p, self.route)

    def test_local_count_click_opens_not_accepts(self):
        p = self.p
        p.suggest = Mock()
        p.suggest.hit.return_value = 'list'
        event = Mock(button=1, type=self.ui.Gdk.EventType.BUTTON_PRESS, state=0)
        self.assertTrue(p.clicked(p.term, event))
        p.suggest.expand.assert_called_once()
        p.suggest.accept.assert_not_called()
