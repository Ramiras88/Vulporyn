"""Offline workspace contracts. No GTK, shells, profiles or transport outside fixtures."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from vp_core import Workspace


class SavedSpaces(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ws-")
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "vulporyn" / "hosts"
        self.ws = Workspace()
        self.first = self.ws.add(self.local())
        self.first.title = "Разработка"
        self.ws.split("vertical", lambda: self.local("/bin/sh"))
        self.second = self.ws.add(self.local())
        self.ws.go(0)

    @staticmethod
    def local(program="/bin/bash"):
        return SimpleNamespace(
            endpoint=None, program=program, cwd=lambda: "/tmp", panel=None, manual=None,
            title="PRIVATE_OUTPUT", command="PRIVATE_COMMAND", socket="PRIVATE_SOCKET",
        )

    def capture(self, name="Дом", profiles=(), compact=None):
        from vp_workspaces import capture

        return capture(name, self.ws, lambda page: 370, profiles, compact)

    def test_round_trip(self):
        from vp_workspaces import Spaces

        store = Spaces(self.path)
        self.assertEqual(store.view, "list")
        self.assertFalse(self.path.parent.exists())
        store.save(self.capture())
        store.switch("layout")
        loaded = Spaces(self.path)
        self.assertEqual(loaded.view, "layout")
        item, = loaded.items
        self.assertEqual((item["name"], item["active"]), ("Дом", 0))
        tab, other = item["tabs"]
        self.assertEqual((tab["title"], tab["focus"], tab["axis"], tab["ratio"]),
                         ("Разработка", 1, "vertical", 370))
        self.assertEqual([p["shell"] for p in tab["panes"]], ["default", "sh"])
        self.assertEqual(other["panes"][0]["cwd"], "/tmp")
        self.assertNotIn(b"PRIVATE", store.path.read_bytes())
        if os.name == "posix":
            self.assertEqual(store.path.stat().st_mode & 0o777, 0o600)
        loaded.remove(item)
        self.assertEqual(Spaces(self.path).items, [])

    def test_bounds_and_conflicts(self):
        from vp_workspaces import Spaces

        a = Spaces(self.path)
        stale = Spaces(self.path)
        for bad in ("", "  ", "x" * 65, "a\nb"):
            with self.assertRaises(ValueError):
                a.save(self.capture(bad))
        a.save(self.capture("Ф" * 64))
        with self.assertRaises(ValueError):
            stale.switch("layout")
        with self.assertRaises(ValueError):
            a.save(self.capture("ф" * 64))
        for i in range(31):
            a.save(self.capture(str(i)))
        with self.assertRaises(ValueError):
            a.save(self.capture("лишнее"))
        self.assertEqual(len(Spaces(self.path).items), 32)
        for _ in range(30):
            self.ws.add(self.local())
        self.assertEqual(len(self.capture()["tabs"]), 32)
        self.ws.add(self.local())
        with self.assertRaises(ValueError):
            self.capture()

    def test_reject_untrusted_layout_and_failed_write(self):
        from vp_workspaces import Spaces

        a = Spaces(self.path)
        a.save(self.capture())
        original = a.path.read_bytes()
        with patch("os.replace", side_effect=OSError), self.assertRaises(OSError):
            a.remove(a.items[0])
        self.assertEqual(a.path.read_bytes(), original)
        self.assertEqual(len(a.items), 1)
        for where, key, bad in [(0, "version", True), (1, "active", -1), (2, "focus", False),
                                (2, "axis", "bad"), (2, "ratio", 1001), (2, "panes", []),
                                (3, "command", "id"), (3, "cwd", "relative"), (3, "shell", "/tmp/payload")]:
            doc = json.loads(original)
            item = doc["items"][0]
            tab = item["tabs"][0]
            [doc, item, tab, tab["panes"][0]][where][key] = bad
            a.path.write_text(json.dumps(doc))
            with self.subTest(key=key), self.assertRaises(ValueError):
                Spaces(self.path)

    def test_reference_not_nickname_or_manual_ssh(self):
        from vp_core import Endpoint, SSHProfile
        import vp_workspaces as work

        p = SSHProfile(Endpoint.parse("alice@test.invalid:2202"), "Прод", auth="agent", color="iris")
        wrong = SSHProfile(Endpoint.parse("bob@test.invalid:2202"), "Прод")
        self.first.current.endpoint = p
        self.second.current.manual = SimpleNamespace(label="PRIVATE_MANUAL")
        self.second.current.panel = SimpleNamespace(path="/PRIVATE_REMOTE")
        self.first.current.panel = SimpleNamespace(path="/folder", loading=False)
        with self.assertRaises(ValueError):
            self.capture(profiles=[wrong])
        from dataclasses import replace
        item = self.capture(profiles=[replace(p, last_seen=987654321, note="PRIVATE")])
        self.assertNotIn("987654321", json.dumps(item))
        a = work.Spaces(self.path)
        a.save(item)
        for value in ("PRIVATE", "alice", "test.invalid", "agent", "Прод"):
            self.assertNotIn(value, a.path.read_text("utf8"))
        self.assertEqual(item["tabs"][1]["panes"][0]["shell"], "default")
        target = item["tabs"][0]["panes"][1]
        self.assertEqual(target["files"], "/folder")
        self.assertEqual(target["color"], "iris")
        self.assertIs(work.resolve(item, [wrong, p])[target["profile"]], p)
        self.assertFalse(work.resolve(item, [wrong]))
        self.assertFalse(work.resolve(item, [SSHProfile(p.endpoint, p.name, auth="password")]))

    def test_missing_folder_and_profile_skip_only_the_affected_parts(self):
        from vp_core import Endpoint, SSHProfile
        import vp_workspaces as work

        p = SSHProfile(Endpoint.parse("test.invalid"))
        self.first.current.endpoint = p
        self.first.panes[0].cwd = lambda: "/gone"
        with patch("vp_workspaces.available", side_effect=lambda path: path != "/gone"):
            plan = work.prepare(self.capture(profiles=[p]), [])
        self.assertEqual(len(plan.skipped), 2)
        self.assertFalse(plan.targets)
        self.assertEqual(len(plan.tabs), 2)
        self.assertEqual(len(plan.tabs[0].panes), 1)
        self.assertIsNone(plan.tabs[0].panes[0].start)
        self.assertEqual(plan.tabs[0].focus, 0)
        self.assertEqual(plan.active, 0)

    def test_compact_never_retargets_missing_ssh_to_local(self):
        from vp_core import Endpoint, SSHProfile
        import vp_workspaces as work

        p = SSHProfile(Endpoint.parse("test.invalid"))
        self.first.current.endpoint = p
        compact = SimpleNamespace(sides=[
            SimpleNamespace(pane=None, path="/tmp", loading=False),
            SimpleNamespace(pane=self.first.current, path="/remote", loading=False),
        ])
        item = self.capture(profiles=[p], compact=compact)
        self.assertEqual(item["compact"][1]["pane"], 1)
        with patch("vp_workspaces.available", return_value=True):
            self.assertFalse(work.prepare(item, []).compact)
            plan = work.prepare(item, [p])
        self.assertEqual(plan.targets, [p])
        self.assertEqual(len(plan.compact), 2)
        self.assertEqual(plan.tabs[0].panes[1].endpoint, p)

    @unittest.skipUnless(os.name == "posix", "Linux mode and key paths")
    def test_exact_key_reference_omits_path_and_never_opens_key(self):
        from vp_core import Endpoint, SSHProfile
        import vp_workspaces as work

        key = self.path.parent.parent / "PRIVATE_KEY_PATH"
        profile = SSHProfile(Endpoint.parse("alice@test.invalid"), auth="key", key=str(key))
        self.first.current.endpoint = profile
        store = work.Spaces(self.path)
        item = self.capture(profiles=[profile])
        store.save(item)
        self.assertNotIn(b"PRIVATE", store.path.read_bytes())
        self.assertFalse(work.prepare(item, [profile]).targets)
        key.touch()
        with patch("builtins.open", side_effect=AssertionError), patch("io.open", side_effect=AssertionError):
            self.assertEqual(work.prepare(item, [profile]).targets, [profile])

    def test_oversized_and_duplicate_keys_do_not_get_rewritten(self):
        from vp_workspaces import Spaces

        store = Spaces(self.path)
        store.path.parent.mkdir()
        for raw in [b'{"version":1,"version":1,"view":"list","items":[]}', b"[]", b"\xff", b"{" * 2048]:
            store.path.write_bytes(raw)
            with self.assertRaises(ValueError):
                Spaces(self.path)
            self.assertEqual(store.path.read_bytes(), raw)
        with store.path.open("wb") as handle:
            handle.truncate(store.limit + 1)
        with self.assertRaises(ValueError):
            Spaces(self.path)
