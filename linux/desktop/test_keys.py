import tempfile
import unittest
from pathlib import Path


class KeyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "vulporyn" / "shortcuts.v1"

    def test_suggest_existing_owner_and_remap(self):
        from vp_core import Shortcuts, action

        self.assertEqual(action("space", True), "suggest")
        self.file.parent.mkdir()
        original = b'{"overrides":{"new":"Ctrl+Space"},"view":"palette"}'
        self.file.write_bytes(original)
        old = Shortcuts(self.file)
        self.assertEqual(old.lookup("space", True), "new")
        self.assertEqual(old.mapping["suggest"], "")
        self.assertEqual(self.file.read_bytes(), original)
        old.assign("suggest", "F9")
        self.assertEqual(Shortcuts(self.file).lookup("F9"), "suggest")

    def test_fix_existing_owner_and_remap(self):
        from vp_core import Shortcuts, action

        self.assertEqual(action("y", True, True), "fix")
        self.file.parent.mkdir()
        original = b'{"overrides":{"new":"Ctrl+Shift+Y"},"view":"palette"}'
        self.file.write_bytes(original)
        old = Shortcuts(self.file)
        self.assertEqual(old.lookup("y", True, True), "new")
        self.assertEqual(old.mapping["fix"], "")
        self.assertEqual(self.file.read_bytes(), original)
        old.assign("fix", "F8")
        self.assertEqual(Shortcuts(self.file).lookup("F8"), "fix")
        self.assertEqual(Shortcuts(self.file).view, "palette")

    def test_commands(self):
        from vp_core import Shortcuts, action

        self.assertEqual(action("b", True, True), "commands")
        self.file.parent.mkdir()
        original = b'{"overrides":{"new":"Ctrl+Shift+B"},"view":"palette"}'
        self.file.write_bytes(original)
        old = Shortcuts(self.file)
        self.assertEqual(old.lookup("b", True, True), "new")
        self.assertEqual(old.mapping["commands"], "")
        self.assertEqual(self.file.read_bytes(), original)
        old.assign("commands", "F8")
        self.assertEqual(Shortcuts(self.file).lookup("F8"), "commands")

    def test_output_search(self):
        from vp_core import Shortcuts, action

        keys = Shortcuts(self.file)
        self.assertEqual(action("l", True, True, bindings=keys), "search")
        self.file.parent.mkdir()
        original = b'{"overrides":{"new":"Ctrl+Shift+L"},"view":"palette"}'
        self.file.write_bytes(original)
        old = Shortcuts(self.file)
        self.assertEqual(old.lookup("l", True, True), "new")
        self.assertEqual(old.mapping["search"], "")
        self.assertEqual(self.file.read_bytes(), original)
        old.assign("search", "F8")
        self.assertEqual(Shortcuts(self.file).lookup("F8"), "search")
        self.assertEqual(Shortcuts(self.file).view, "palette")

    def test_compact_files(self):
        from vp_core import Shortcuts

        keys = Shortcuts(self.file)
        self.assertEqual(keys.lookup("g", True, True), "compact")
        self.assertEqual(keys.lookup("f", True, True), "files")
        self.file.parent.mkdir()
        self.file.write_bytes(b'{"overrides":{"new":"Ctrl+Shift+G"},"view":"drawer"}')
        upgraded = Shortcuts(self.file)
        self.assertEqual(upgraded.lookup("g", True, True), "new")
        self.assertEqual(upgraded.mapping["compact"], "")

    def test_quick_keys(self):
        from vp_core import Shortcuts, action

        keys = Shortcuts(self.file)
        self.assertEqual(action("c", True, alt=True, selected=True), "quick_copy")
        self.assertEqual(action("v", True, alt=True), "quick_paste")
        self.assertEqual(action("v", alt=True), "paste_files")
        keys.assign("quick_copy", "F9")
        self.assertEqual(Shortcuts(self.file).lookup("F9"), "quick_copy")
        self.file.write_bytes(b'{"overrides":{"new":"Ctrl+Alt+C"},"view":"palette"}')
        old = Shortcuts(self.file)
        self.assertEqual(old.mapping["quick_copy"], "")
        self.assertEqual(old.lookup("c", True, False, True), "new")
        self.assertEqual(old.view, "palette")

    def test_edit_reload_and_reset(self):
        import vp_core

        self.assertTrue(hasattr(vp_core, "Shortcuts"), "No editable shortcut map")
        keys = vp_core.Shortcuts(self.file)
        self.assertFalse(self.file.exists())
        self.assertEqual(keys.view, "drawer")
        self.assertEqual(len(keys.mapping), 48)
        self.assertEqual(keys.lookup("less", True, True), "keys")
        keys.assign("new", "F8")
        keys.prefer("palette")
        keys = vp_core.Shortcuts(self.file)
        self.assertEqual(keys.lookup("F8"), "new")
        self.assertIsNone(keys.lookup("T", True, True))
        self.assertEqual(keys.view, "palette")
        keys.assign("new", "")
        self.assertIsNone(vp_core.Shortcuts(self.file).lookup("F8"))
        keys.reset()
        self.assertEqual(keys.lookup("T", True, True), "new")
        self.assertEqual(keys.view, "palette")

    def test_conflict_safety_and_stale_window(self):
        from vp_core import Shortcuts, action

        a, b = Shortcuts(self.file), Shortcuts(self.file)
        a.assign("new", "F8")
        with self.assertRaisesRegex(ValueError, "Новая вкладка"):
            a.assign("clone", "F8")
        for bad in ("Ctrl+C", "Alt+F4", "A", "Space", "Ctrl+Alt+F3", "Ctrl+Shift+Ctrl+T"):
            with self.assertRaises(ValueError):
                a.assign("clone", bad)
        self.assertIsNone(action("c", True, bindings=a))
        self.assertEqual(action("c", True, selected=True, bindings=a), "copy")
        self.assertIsNone(action("F2", bindings=a))
        with self.assertRaises(ValueError):
            b.reset()
        self.assertEqual(Shortcuts(self.file).lookup("F8"), "new")
        a.assign("selection", "")
        with self.assertRaises(ValueError):
            a.assign("clone", "Ctrl+C")
        self.assertIsNone(action("c", True, selected=True, bindings=a))

    def test_untrusted_config(self):
        from vp_core import Shortcuts

        self.file.parent.mkdir()
        for raw in (
            b"{}",
            b"[]",
            b"x" * 8193,
            b'{"view":"drawer","overrides":{"new":"A"}}',
            b'{"view":"drawer","overrides":{"unknown":"F8"}}',
            b'{"view":"drawer","overrides":{"new":"Ctrl+K"}}',
        ):
            self.file.write_bytes(raw)
            with self.assertRaises(ValueError):
                Shortcuts(self.file)
            self.assertEqual(self.file.read_bytes(), raw)

    def test_ctrl_alt_letter_is_not_a_function_key(self):
        from vp_core import Shortcuts

        keys = Shortcuts(self.file)
        keys.assign("files", "Ctrl+Alt+F")
        self.assertEqual(keys.lookup("f", True, False, True), "files")
