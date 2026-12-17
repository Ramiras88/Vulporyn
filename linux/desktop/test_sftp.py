"""Offline transport tests; optional AsyncSSH + OpenSSH loopback, never a user host."""

import asyncio
import importlib
import io
import os
import shutil
import struct
import sys
import tempfile
import threading
import time
import unittest
import warnings
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import vp_sftp as sftp

try:
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", "DSA is deprecated", module="asyncssh.crypto.misc")
        _fixture = importlib.import_module("asyncssh")
except ModuleNotFoundError as error:
    if error.name != "asyncssh":
        raise
    _fixture = None


class Sandbox(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="vp-sftp-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.src, self.dst = self.root / "src", self.root / "dst"
        self.src.mkdir()
        self.dst.mkdir()
        self.cancel = threading.Event()
        self.progress = []

    def populate(self, base):
        (base / "Папка 1" / "Empty").mkdir(parents=True)
        # Cross more than two full transfer windows, including an unaligned tail.
        (base / "Папка 1" / ".data").write_bytes(bytes(range(256)) * 8291)
        (base / "zero").touch()
        (base / "a $;!.txt").write_bytes(b"1234")
        return ["Папка 1", "zero", "a $;!.txt"]

    def check_tree(self, path):
        self.assertTrue((path / "Папка 1" / "Empty").is_dir())
        self.assertEqual((path / "Папка 1" / ".data").read_bytes(), bytes(range(256)) * 8291)
        self.assertEqual((path / "zero").read_bytes(), b"")
        self.assertEqual((path / "a $;!.txt").read_bytes(), b"1234")
        self.assertEqual(self.progress, sorted(self.progress))
        self.assertGreater(len(self.progress), 2)
        self.assertEqual(self.progress[-1], 256 * 8291 + 4)


class Extensions(Sandbox):
    def test_only_limits_can_ignore_permission_or_unsupported(self):
        for code in (3, 8):
            with self.subTest(code=code):
                responses = b"".join(
                    sftp._string(struct.pack(">BII", 101, key, code) + bytes(8)) for key in (1, 2)
                )
                pipes = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(responses))
                remote = sftp._Remote(pipes, self.cancel)
                remote.has_limits = True
                self.assertEqual(remote.handle_limit(), 1)
                with self.assertRaisesRegex(OSError, f"SFTP {code}:"):
                    remote.call(sftp._EXTENDED, sftp._string(b"other"), sftp._EXTENDED_REPLY)

    def test_denied_posix_rename_preserves_original_and_discards_stage(self):
        # Single-file subsystem backed by real sandbox files. Decode the actual
        # requests and exercise the client's reply handling, including cleanup.
        (self.src / "x").write_bytes(b"new")

        def exchange(request=None):
            assert request is not None
            frame = sftp._Packet(request)
            self.assertEqual(frame.uint(), len(request) - 4)
            op, key = frame.take(1)[0], frame.take(4)

            def path():
                name = frame.string().decode()
                self.assertTrue(name.startswith("/") and sftp._safe(name[1:]))
                return folder / name[1:]

            def status(code):
                return sftp._Packet(bytes([sftp._STATUS]) + key + sftp._uint(code) + bytes(8))

            if op == sftp._LSTAT:
                info = path().lstat()
                attrs = struct.pack(">IQIII", 13, info.st_size, info.st_mode, 0, int(info.st_mtime))
                return sftp._Packet(bytes([sftp._ATTRS]) + key + attrs)
            if op == sftp._OPEN:
                stage = path()
                self.assertEqual(frame.uint(), 2 | 8 | 32)
                stage.touch(exist_ok=False)
                return sftp._Packet(bytes([sftp._HANDLE]) + key + sftp._string(stage.name))
            if op == sftp._WRITE:
                stage = folder / frame.string().decode()
                self.assertEqual(frame.take(8), bytes(8))
                stage.write_bytes(frame.string())
                return status(0)
            if op == sftp._CLOSE:
                return status(0)
            if op == sftp._EXTENDED:
                self.assertEqual(frame.string(), sftp._POSIX_RENAME)
                stage = path()
                self.assertEqual(stage.read_bytes(), b"new")
                self.assertEqual(path(), original)
                if not code:
                    stage.replace(original)
                return status(code)
            self.assertEqual(op, sftp._REMOVE)
            stage = path()
            self.assertTrue(stage.name.endswith(".part"))
            stage.unlink()
            return status(0)

        for code in (3, 8, 4, 0):
            with self.subTest(code=code):
                folder = self.dst / str(code)
                folder.mkdir()
                original = folder / "x"
                original.write_bytes(b"old")
                remote = sftp._Remote(None, self.cancel)
                remote.can_replace = True
                remote.realpath = lambda path: path
                remote.exchange = exchange
                completed = []
                sides = [nullcontext(sftp._Local()), nullcontext(remote)]
                error = PermissionError if code == 3 else OSError
                expected = self.assertRaisesRegex(error, f"SFTP {code}:") if code else nullcontext()
                with patch.object(sftp, "_side", side_effect=sides), expected:
                    completed.append(
                        sftp.copy_files(
                            None,
                            self.src,
                            ["x"],
                            ["fixture"],
                            "/",
                            self.cancel,
                            self.progress.append,
                            resolve=lambda *_: ("replace", False),
                        )
                    )
                self.assertEqual(completed, [] if code else [1])
                self.assertEqual(original.read_bytes(), b"old" if code else b"new")
                self.assertEqual(list(folder.iterdir()), [original])


class Destination(Sandbox):
    @staticmethod
    def redirect(path, target):
        if os.name == "nt":
            # A directory reparse point without a shell or symlink privileges.
            import _winapi

            _winapi.CreateJunction(str(target), str(path))
        else:
            path.symlink_to(target, target_is_directory=True)

    def test_conflict_rechecks_every_destination_parent_before_first_write(self):
        (self.src / "early").write_bytes(b"first")
        (self.src / "late").write_bytes(b"second")
        for change in ("replace", "ancestor", "redirect"):
            with self.subTest(change=change):
                parent = self.dst / change
                folder = parent / "folder"
                folder.mkdir(parents=True)
                (folder / "late").write_bytes(b"old")
                moved = self.root / change

                def decide(name, kind, pair):
                    self.assertEqual(name, "late")
                    parent.rename(moved)
                    if change == "redirect":
                        self.redirect(parent, moved)
                    elif change == "ancestor":
                        parent.mkdir()
                        (moved / "folder").rename(folder)  # Same leaf inode, different ancestor.
                    else:
                        folder.mkdir(parents=True)
                    return "both", False

                with self.assertRaises((ValueError, OSError)):
                    sftp.copy_files(
                        None,
                        self.src,
                        ["early", "late"],
                        None,
                        folder,
                        self.cancel,
                        self.progress.append,
                        resolve=decide,
                        compare=True,
                    )
                self.assertEqual(self.progress, [])
                original = folder if change == "ancestor" else moved / "folder"
                self.assertEqual(list(original.iterdir()), [original / "late"])
                self.assertEqual((original / "late").read_bytes(), b"old")
                if change == "replace":
                    self.assertEqual(list(folder.iterdir()), [])

    def test_merge_requires_the_directory_that_triggered_the_prompt(self):
        (self.src / "docs").mkdir()
        (self.src / "docs" / "new").write_bytes(b"data")
        (self.src / "early").write_bytes(b"first")
        docs = self.dst / "docs"
        docs.mkdir()

        def decide(name, kind):
            self.assertEqual((name, kind), ("docs", ("folder", "folder")))
            docs.rename(self.root / "original")
            docs.mkdir()
            return "merge", False

        with self.assertRaises(OSError):
            sftp.copy_files(
                None,
                self.src,
                ["early", "docs"],
                None,
                self.dst,
                self.cancel,
                self.progress.append,
                resolve=decide,
            )
        self.assertEqual(self.progress, [])
        self.assertEqual(list(self.dst.iterdir()), [docs])
        self.assertEqual(list(docs.iterdir()), [])

    def test_planned_callback_cannot_swap_a_later_merge_before_writes(self):
        (self.src / "early").write_bytes(b"first")
        (self.src / "docs").mkdir()
        (self.src / "docs" / "file").write_bytes(b"file")
        docs = self.dst / "docs"
        docs.mkdir()

        def swap(_):
            docs.rename(self.root / "original")
            docs.mkdir()

        with self.assertRaises(OSError):
            sftp.copy_files(
                None,
                self.src,
                ["early", "docs"],
                None,
                self.dst,
                self.cancel,
                self.progress.append,
                resolve=lambda *_: ("merge", False),
                planned=swap,
            )
        self.assertEqual(self.progress, [])
        self.assertEqual(list(self.dst.iterdir()), [docs])
        self.assertEqual(list(docs.iterdir()), [])

    def test_parent_swap_before_publication_cannot_publish_or_remove_decoys(self):
        (self.src / "x").write_bytes(b"new")
        (self.src / "y").write_bytes(b"two")
        verify = sftp._verify
        for action in ("create", "replace", "batch", "cancel"):
            with self.subTest(action=action):
                folder = self.dst / action
                moved = self.root / (action + "-moved")
                other = self.root / (action + "-other")
                folder.mkdir()
                other.mkdir()
                if action == "replace":
                    (folder / "x").write_bytes(b"old")
                    os.link(folder / "x", other / "x")  # Even the original file ID matches.
                batch = action in ("batch", "cancel")
                names = ["x", "y"] if batch else ["x"]
                stages = []

                def swap(attrs, size, path):
                    verify(attrs, size, path)
                    if not path.endswith(".part") or stages:
                        return
                    # Writers have closed, but publication and cleanup are pending.
                    stages.extend(p.name for p in folder.glob("*.part"))
                    self.assertEqual(len(stages), len(names))
                    folder.rename(moved)
                    self.redirect(folder, other)
                    for name in stages:
                        (other / name).write_bytes(b"bad")
                    if action == "cancel":
                        raise InterruptedError("stop")

                # Exercise the download window with local readers and no SSH process.
                with (
                    patch.object(sftp, "_next_group", lambda p, i, w: p[i:]),
                    patch.object(sftp, "_verify", swap),
                    self.assertRaises(InterruptedError if action == "cancel" else OSError),
                ):
                    sftp.copy_files(
                        None,
                        self.src,
                        names,
                        None,
                        folder,
                        self.cancel,
                        self.progress.append,
                        resolve=lambda *_: ("replace", False),
                    )
                self.assertEqual(len(stages), len(names))
                expected = {name: b"bad" for name in stages}
                if action == "replace":
                    expected["x"] = b"old"
                    self.assertEqual((moved / "x").read_bytes(), b"old")
                else:
                    self.assertFalse((moved / "x").exists())
                self.assertEqual({p.name: p.read_bytes() for p in other.iterdir()}, expected)
                if os.name == "posix":
                    self.assertEqual(list(moved.glob("*.part")), [])

    def test_cleanup_keeps_replaced_empty_directory(self):
        (self.src / "empty").mkdir()
        (self.src / "file").write_bytes(b"data")
        empty = self.dst / "empty"

        def cancel(_):
            empty.rename(self.root / "ours")
            empty.mkdir()
            self.cancel.set()

        with self.assertRaises(InterruptedError):
            sftp.copy_files(None, self.src, ["empty", "file"], None, self.dst, self.cancel, cancel)
        self.assertEqual(list(self.dst.iterdir()), [empty])
        self.assertTrue((self.root / "ours").is_dir())

    def test_last_mkdir_cannot_report_success_for_a_moved_parent(self):
        (self.src / "empty").mkdir()
        mkdir = os.mkdir
        moved = self.root / "moved"

        def swap(path, *args, **kwargs):
            mkdir(path, *args, **kwargs)
            self.dst.rename(moved)
            mkdir(self.dst)
            mkdir(self.dst / "empty")

        with patch.object(sftp.os, "mkdir", swap), self.assertRaises(OSError):
            sftp.copy_files(
                None, self.src, ["empty"], None, self.dst, self.cancel, self.progress.append
            )
        self.assertTrue((self.dst / "empty").is_dir())
        if os.name == "posix":
            self.assertEqual(list(moved.iterdir()), [])

    def test_stage_replacement_is_neither_published_nor_deleted(self):
        (self.src / "x").write_bytes(b"new")
        verify = sftp._verify

        def swap(attrs, size, path):
            verify(attrs, size, path)
            if path.endswith(".part"):
                Path(path).rename(self.root / "ours")
                Path(path).write_bytes(b"bad")

        with patch.object(sftp, "_verify", swap), self.assertRaises(OSError):
            sftp.copy_files(
                None, self.src, ["x"], None, self.dst, self.cancel, self.progress.append
            )
        self.assertEqual((self.root / "ours").read_bytes(), b"new")
        self.assertFalse((self.dst / "x").exists())
        self.assertEqual([p.read_bytes() for p in self.dst.glob("*.part")], [b"bad"])

    @unittest.skipUnless(os.name == "posix", "rename with open writers and dir_fd cleanup")
    def test_redirect_while_writing_cleans_only_original_stages(self):
        (self.src / "x").write_bytes(b"x" * (sftp._CHUNK + 1))
        moved, other = self.root / "moved", self.root / "other"
        other.mkdir()

        def redirect(amount):
            if amount == sftp._CHUNK:
                self.dst.rename(moved)
                self.redirect(self.dst, other)
                (stage,) = moved.glob("*.part")
                (other / stage.name).write_bytes(b"decoy")

        with self.assertRaises(OSError):
            sftp.copy_files(None, self.src, ["x"], None, self.dst, self.cancel, redirect)
        self.assertEqual(list(moved.iterdir()), [])
        self.assertEqual([p.read_bytes() for p in other.glob("*.part")], [b"decoy"])

    @unittest.skipUnless(os.name == "posix", "relative syscalls and O_NOFOLLOW")
    def test_swap_at_link_syscall_still_uses_original_parent(self):
        (self.src / "x").write_bytes(b"new")
        moved, other = self.root / "moved", self.root / "other"
        other.mkdir()
        link = os.link

        def swap(stage, out, **kwargs):
            self.dst.rename(moved)
            self.redirect(self.dst, other)
            (other / os.path.basename(stage)).write_bytes(b"bad")
            return link(stage, out, **kwargs)

        with patch.object(sftp.os, "link", swap), self.assertRaises(OSError):
            sftp.copy_files(
                None, self.src, ["x"], None, self.dst, self.cancel, self.progress.append
            )
        self.assertEqual({p.name: p.read_bytes() for p in moved.iterdir()}, {"x": b"new"})
        self.assertFalse((other / "x").exists())
        self.assertEqual([p.read_bytes() for p in other.glob("*.part")], [b"bad"])

    @unittest.skipUnless(sys.platform == "linux", "Linux PATH_MAX and O_PATH")
    def test_long_destination_reuses_directory_pins_and_closes_them(self):
        names = ["x", "y", "z"]
        for name in names:
            (self.src / name).write_bytes(name.encode())
        path = self.dst
        directory = getattr(os, "O_DIRECTORY")
        nofollow = getattr(os, "O_NOFOLLOW")
        fd = os.open(path, os.O_RDONLY | directory)
        try:
            for i in range(17):
                part = str(i) + "d" * 245
                os.mkdir(part, dir_fd=fd)
                child = os.open(part, os.O_RDONLY | directory, dir_fd=fd)
                os.close(fd)
                path, fd = path / part, child
            self.assertGreater(len(os.fsencode(path)), 4096)
            real_open = os.open
            dirs = []

            def observe(name, flags, *args, **kwargs):
                opened = real_open(name, flags, *args, **kwargs)
                if flags & directory:
                    self.assertTrue(flags & nofollow)
                    dirs.append(opened)
                return opened

            with patch.object(sftp.os, "open", observe):
                count = sftp.copy_files(
                    None, self.src, names, None, path, self.cancel, self.progress.append
                )
            self.assertEqual(count, len(names))
            self.assertLessEqual(len(dirs), len(path.parts), "reopened the root per file")
            for opened in set(dirs):
                with self.assertRaises(OSError):
                    os.fstat(opened)
            for name in names:
                with os.fdopen(os.open(name, os.O_RDONLY, dir_fd=fd), "rb") as f:
                    self.assertEqual(f.read(), name.encode())
        finally:
            os.close(fd)


class Local(Sandbox):
    def test_multi_source_tree_and_total_after_skip(self):
        other = self.root / "Другая"
        (other / "docs" / "nested").mkdir(parents=True)
        (other / "docs" / "nested" / "x").write_bytes(b"abc")
        (self.src / "first").write_bytes(b"12")
        (other / "old").write_bytes(b"ignore")
        (self.dst / "old").write_bytes(b"keep")
        skipped, totals = [], []
        count = sftp.copy_files(
            None,
            self.src,
            ("first", "docs", "old"),
            None,
            self.dst,
            self.cancel,
            self.progress.append,
            source_dirs=(self.src, other, other),
            resolve=lambda *_: ("skip", True),
            planned=totals.append,
            skipped=skipped,
        )
        self.assertEqual(count, 2)
        self.assertEqual(totals, [5])
        self.assertEqual(self.progress, [2, 5])
        self.assertEqual(skipped, ["old"])
        self.assertEqual((self.dst / "first").read_bytes(), b"12")
        self.assertEqual((self.dst / "docs" / "nested" / "x").read_bytes(), b"abc")
        self.assertEqual((self.dst / "old").read_bytes(), b"keep")

    def test_multi_source_preflight_rejects_invalid_selection(self):
        other = self.root / "other"
        other.mkdir()
        for parent in (self.src, other):
            for name in ("a", "b"):
                (parent / name).write_bytes(b"data")
        totals = []
        for parents, last in (
            ((), "b"),
            ((self.src,), "b"),
            ((self.src, other, other), "b"),
            ([self.src, other], "b"),
            ((other, self.src), "b"),
            ((self.src, "relative"), "b"),
            ((self.src, other / ".."), "b"),
            ((self.src, other / "a"), "b"),
            ((self.src, other / "missing"), "b"),
            ((self.src, other), "missing"),
            ((self.src, other), "a"),
            ((self.src, other), "../b"),
        ):
            with self.subTest(parents=parents, last=last), self.assertRaises((ValueError, OSError)):
                sftp.copy_files(
                    None,
                    self.src,
                    ("a", last),
                    None,
                    self.dst,
                    self.cancel,
                    self.progress.append,
                    source_dirs=parents,
                    planned=totals.append,
                )
            self.assertEqual(list(self.dst.iterdir()), [])
        with patch.object(sftp.subprocess, "Popen") as launch, self.assertRaises(ValueError):
            sftp.copy_files(
                ["fixture"],
                "/",
                ("a", "b"),
                None,
                self.dst,
                self.cancel,
                self.progress.append,
                source_dirs=(self.src, other),
            )
        launch.assert_not_called()
        self.assertEqual(totals, [])
        self.assertEqual(self.progress, [])

    def test_multi_source_refuses_overlapping_roots_and_destination(self):
        tree = self.src / "tree"
        nested = tree / "nested"
        nested.mkdir(parents=True)
        (nested / "leaf").write_bytes(b"data")
        (self.root / "first").touch()
        for names, parents, dest in (
            (("leaf", "tree"), (nested, self.src), self.dst),
            (("tree", "leaf"), (self.src, nested), self.dst),
            (("first", "tree"), (self.root, self.src), nested),
        ):
            with self.subTest(names=names), self.assertRaises(ValueError):
                sftp.copy_files(
                    None,
                    parents[0],
                    names,
                    None,
                    dest,
                    self.cancel,
                    self.progress.append,
                    source_dirs=parents,
                )
        self.assertEqual(self.progress, [])
        self.assertEqual(list(self.dst.iterdir()), [])
        self.assertEqual(list(nested.iterdir()), [nested / "leaf"])

    def test_multi_source_merge_cannot_replace_another_selection(self):
        selected = self.dst / "docs" / "nested"
        incoming = self.src / "docs" / "nested"
        selected.mkdir(parents=True)
        incoming.mkdir(parents=True)
        (selected / "x").write_bytes(b"old")
        (incoming / "x").write_bytes(b"new")
        (self.src / "early").write_bytes(b"first")
        totals = []
        with self.assertRaises(ValueError):
            sftp.copy_files(
                None,
                self.src,
                ("early", "docs", "x"),
                None,
                self.dst,
                self.cancel,
                self.progress.append,
                source_dirs=(self.src, self.src, selected),
                resolve=lambda _, kind: ("merge" if kind[0] == "folder" else "replace", True),
                planned=totals.append,
            )
        self.assertEqual(totals, [])
        self.assertEqual(self.progress, [])
        self.assertEqual(list(self.dst.iterdir()), [self.dst / "docs"])
        self.assertEqual((selected / "x").read_bytes(), b"old")

    @unittest.skipUnless(os.name == "nt", "Win32 filename aliases")
    def test_multi_source_refuses_win32_alias_before_writes(self):
        other = self.root / "other"
        other.mkdir()
        (self.src / "x").write_bytes(b"first")
        (other / "x").write_bytes(b"second")
        with self.assertRaises(ValueError):
            sftp.copy_files(
                None,
                self.src,
                ("x", "x."),
                None,
                self.dst,
                self.cancel,
                self.progress.append,
                source_dirs=(self.src, other),
            )
        self.assertEqual(self.progress, [])
        self.assertEqual(list(self.dst.iterdir()), [])

    def test_multi_source_rechecks_parents_after_conflict_prompt(self):
        other = self.root / "other"
        other.mkdir()
        (self.src / "early").write_bytes(b"first")
        (other / "late").write_bytes(b"second")
        (self.dst / "late").write_bytes(b"keep")

        def decide(name, kind, pair):
            self.assertEqual(name, "late")
            self.assertEqual((pair[0][1], pair[1][1]), (6, 4))
            other.rename(self.root / "moved")
            return "replace", False

        with self.assertRaises(OSError):
            sftp.copy_files(
                None,
                self.src,
                ("early", "late"),
                None,
                self.dst,
                self.cancel,
                self.progress.append,
                source_dirs=(self.src, other),
                resolve=decide,
                compare=True,
            )
        self.assertEqual(self.progress, [])
        self.assertEqual(list(self.dst.iterdir()), [self.dst / "late"])
        self.assertEqual((self.dst / "late").read_bytes(), b"keep")

    def test_selected_file_cannot_turn_into_tree_before_paste(self):
        name = "chosen"
        path = self.src / name
        path.write_bytes(b"selected file")
        base, selected = sftp.selected_entry(None, self.src, name, self.cancel)
        path.unlink()
        path.mkdir()
        (path / "unselected").write_bytes(b"never send")
        with self.assertRaisesRegex(ValueError, "Тип выбранного"):
            sftp.copy_files(None, base, selected, None, self.dst, self.cancel, self.progress.append)
        self.assertEqual(list(self.dst.iterdir()), [])
        self.assertEqual(self.progress, [])

    def test_late_changed_folder_aborts_entire_selection(self):
        (self.src / "early").touch()
        folder = self.src / "late"
        folder.mkdir()
        base, rows = sftp.entries(None, self.src, self.cancel)
        selection = sftp.Selection(reversed(rows))
        self.assertEqual(selection, ("early", "late"))
        folder.rmdir()
        folder.write_bytes(b"not a folder")
        with self.assertRaisesRegex(ValueError, "Тип выбранного"):
            sftp.copy_files(None, base, selection, None, self.dst, self.cancel, self.progress.append)
        self.assertFalse(list(self.dst.iterdir()))
        self.assertFalse(self.progress)

    def test_exact_terminal_name(self):
        self.assertTrue(hasattr(sftp, "selected_entry"))
        folder = "Новая папка"
        (self.src / folder).mkdir()
        (self.src / "a $;!.txt").touch()
        for name in (folder, "a $;!.txt"):
            self.assertEqual(
                sftp.selected_entry(None, str(self.src), name, self.cancel),
                (str(self.src), (name,)),
            )
        for name in ("", ".", "..", "../dst", "a", "a $;!.txt ", "/tmp", "a\nb", "a\u202eb"):
            with self.subTest(name=name), self.assertRaises((ValueError, OSError)):
                sftp.selected_entry(None, str(self.src), name, self.cancel)

    def test_planned_total_after_skip(self):
        names = self.populate(self.src)
        (self.dst / "Папка 1").mkdir()
        events = []
        sftp.copy_files(
            None,
            self.src,
            names,
            None,
            self.dst,
            self.cancel,
            lambda n: events.append(("written", n)),
            resolve=lambda *_: ("skip", True),
            planned=lambda n: events.append(("total", n)),
        )
        self.assertEqual(events[0], ("total", 4))
        self.assertEqual(events[-1], ("written", 4))
        self.assertEqual(sum(kind == "total" for kind, n in events), 1)

    def test_merge_into_ancestor_cannot_overwrite_source(self):
        nested = self.src / "dir"
        (nested / "dir").mkdir(parents=True)
        (nested / "x").write_bytes(b"original")
        (nested / "dir" / "x").write_bytes(b"other")
        with self.assertRaises(ValueError):
            sftp.copy_files(
                None,
                nested,
                ["dir"],
                None,
                self.src,
                self.cancel,
                self.progress.append,
                resolve=lambda name, kind: ("merge" if kind[0] == "folder" else "replace", True),
            )
        self.assertEqual((nested / "x").read_bytes(), b"original")

    def test_refuse_self_and_mismatched_replace(self):
        (self.src / "x").write_bytes(b"old")
        (self.dst / "x").mkdir()
        for dest in (self.src, self.dst):
            with self.assertRaises(ValueError):
                sftp.copy_files(
                    None,
                    self.src,
                    ["x"],
                    None,
                    dest,
                    self.cancel,
                    self.progress.append,
                    resolve=lambda *_: ("replace", True),
                )
        self.assertTrue((self.dst / "x").is_dir())
        self.assertEqual((self.src / "x").read_bytes(), b"old")

    def test_merge_independent_decisions(self):
        for root in (self.src, self.dst):
            (root / "dir" / "sub").mkdir(parents=True)
            (root / "dir" / "sub" / "x.txt").write_bytes(root.name.encode())
        (self.dst / "dir" / "old").touch()
        (self.src / "dir" / "new").touch()
        asked = []

        def decide(name, kind):
            asked.append(name)
            return ("merge" if kind == ("folder", "folder") else "both"), True

        n = sftp.copy_files(
            None,
            self.src,
            ["dir"],
            None,
            self.dst,
            self.cancel,
            self.progress.append,
            resolve=decide,
        )
        self.assertEqual(asked, ["dir", "dir/sub/x.txt"])
        self.assertEqual(n, 2)
        self.assertEqual((self.dst / "dir" / "sub" / "x (1).txt").read_bytes(), b"src")
        self.assertEqual((self.dst / "dir" / "sub" / "x.txt").read_bytes(), b"dst")
        for name in ("new", "old"):
            self.assertTrue((self.dst / "dir" / name).exists())

    def test_replace_rechecks_original(self):
        old = self.dst / "x"
        old.write_bytes(b"old")
        (self.src / "x").write_bytes(b"new")

        def copy(progress):
            return sftp.copy_files(
                None,
                self.src,
                ["x"],
                None,
                self.dst,
                self.cancel,
                progress,
                resolve=lambda *_: ("replace", False),
            )

        with self.assertRaisesRegex(OSError, "changed"):
            copy(lambda _: old.write_bytes(b"other writer"))
        self.assertEqual(old.read_bytes(), b"other writer")
        self.assertEqual(list(self.dst.iterdir()), [old])
        self.assertEqual(copy(self.progress.append), 1)
        self.assertEqual(old.read_bytes(), b"new")

    def test_skip_conflicts_in_job(self):
        names = ["a", "b", "c"]
        for name in names:
            (self.src / name).write_bytes(b"new")
        for name in names[:2]:
            (self.dst / name).write_bytes(b"old")
        asked = []

        def decide(name, kind):
            asked.append((name, kind))
            return "skip", True

        n = sftp.copy_files(
            None, self.src, names, None, self.dst, self.cancel, self.progress.append, resolve=decide
        )
        self.assertEqual(asked, [("a", ("file", "file"))])
        self.assertEqual(n, 1)
        self.assertEqual(
            [(self.dst / name).read_bytes() for name in names], [b"old", b"old", b"new"]
        )
        self.assertEqual(self.progress[-1], 3)

    def test_write_window_drains_error_before_cleanup(self):
        # A late error for the middle block must not be treated as a successful write.
        frames = io.BytesIO()

        def status(key, code=0):
            return sftp._string(
                struct.pack(">BII", 101, key, code) + sftp._string(b"no space") + bytes(4)
            )

        answers = io.BytesIO(status(1) + status(3) + status(2, 4) + status(4))
        remote = sftp._Remote(SimpleNamespace(stdin=frames, stdout=answers), self.cancel)
        handle = sftp._string(b"fixture")
        with self.assertRaisesRegex(OSError, "no space"):
            remote.write(handle, 11, bytes(65537))
        remote.call(sftp._CLOSE, handle)
        frames.seek(0)
        offsets = []
        while raw := frames.read(4):
            frame = frames.read(int.from_bytes(raw, "big"))
            if frame[0] == 6:
                offsets.append(struct.unpack_from(">QI", frame, 5 + len(handle)))
        self.assertEqual(offsets, [(11, 32768), (32779, 32768), (65547, 1)])
        self.assertEqual(answers.read(), b"")

    def test_pipelined_read_reordered_short_block(self):
        # A subsystem can reply out of order or return a short, non-final DATA.
        # No wall-clock assertions. The first read must queue multiple offsets.
        wire = io.BytesIO()
        chunks = [b"a" * 32768, b"b" * 32768, b"c" * 31]

        def packet(key, data):
            return sftp._string(struct.pack(">BI", 103, key) + sftp._string(data))

        class Replies(io.BytesIO):
            def read(inner, size=-1):
                if not inner.tell():
                    buf = io.BytesIO(wire.getvalue())
                    offsets = []
                    while prefix := buf.read(4):
                        frame = buf.read(int.from_bytes(prefix, "big"))
                        self.assertEqual(frame[0], 5)
                        offsets.append(struct.unpack(">QI", frame[-12:]))
                    self.assertEqual(offsets, [(0, 32768), (32768, 32768), (65536, 31)])
                return super().read(size)

        answers = (
            packet(3, chunks[2])
            + packet(2, chunks[1][:20])
            + packet(1, chunks[0])
            + packet(4, chunks[1][20:])
        )
        remote = sftp._Remote(SimpleNamespace(stdin=wire, stdout=Replies(answers)), self.cancel)
        data = b"".join(chunks)
        got = bytearray()
        while len(got) < len(data):
            got += remote.read(sftp._string(b"h"), len(got), len(data) - len(got))
        self.assertEqual(got, data)

    def test_listing(self):
        (self.src / "Я пуст").mkdir()
        (self.src / ".hidden").write_bytes(b"123")
        (self.src / "bad\u202ename").touch()
        (self.src / "a").touch()
        self.assertEqual(
            sftp.entries(None, str(self.src), self.cancel),
            (str(self.src), [("Я пуст", True, 0), (".hidden", False, 3), ("a", False, 0)]),
        )
        with self.assertRaises(ValueError):
            sftp.entries(None, str(self.src / ".."), self.cancel)

    def test_local_preflight(self):
        (self.src / "a").write_bytes(b"new")
        (self.src / "b").write_bytes(b"next")
        (self.dst / "b").write_bytes(b"old")
        for bad in [".", "..", "../out", "/abs", "d\\f", "a:b", "", "a\n", "x\0", "a"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                sftp.copy_files(
                    None, self.src, ["a", bad], None, self.dst, self.cancel, self.progress.append
                )
        with self.assertRaises(FileExistsError):
            sftp.copy_files(
                None, self.src, ["a", "b"], None, self.dst, self.cancel, self.progress.append
            )
        self.assertEqual(self.progress, [])
        self.assertEqual(list(self.dst.iterdir()), [self.dst / "b"])
        self.assertEqual((self.dst / "b").read_bytes(), b"old")
        with self.assertRaises(ValueError):
            sftp.copy_files(
                None, self.root, ["src"], None, self.src, self.cancel, self.progress.append
            )

    def test_local_cancel_and_race(self):
        data = b"x" * 100000
        (self.src / "a").write_bytes(data)
        with self.assertRaises(InterruptedError):
            sftp.copy_files(
                None, self.src, ["a"], None, self.dst, self.cancel, lambda _: self.cancel.set()
            )
        self.assertEqual(list(self.dst.iterdir()), [])
        self.cancel.clear()
        with self.assertRaises(FileExistsError):
            sftp.copy_files(
                None,
                self.src,
                ["a"],
                None,
                self.dst,
                self.cancel,
                lambda _: (self.dst / "a").write_bytes(b"other writer"),
            )
        self.assertEqual((self.src / "a").read_bytes(), data)
        self.assertEqual((self.dst / "a").read_bytes(), b"other writer")
        self.assertEqual(list(self.dst.iterdir()), [self.dst / "a"])

    def test_copy_local(self):
        names = self.populate(self.src)
        self.assertEqual(
            sftp.copy_files(
                None, self.src, names, None, self.dst, self.cancel, self.progress.append
            ),
            3,
        )
        self.check_tree(self.src)
        self.check_tree(self.dst)

    def test_bad_frame_and_stalled_child(self):
        junk = [sys.executable, "-B", "-c", 'import sys; sys.stdout.buffer.write(b"\\xff"*4)']
        with self.assertRaisesRegex(OSError, "packet"):
            sftp.entries(junk, "/", self.cancel)
        timer = threading.Timer(0.25, self.cancel.set)
        timer.start()
        self.addCleanup(timer.cancel)
        start = time.monotonic()
        with self.assertRaises(InterruptedError):
            sftp.entries(
                [sys.executable, "-B", "-c", "import time; time.sleep(8)"], "/", self.cancel
            )
        self.assertLess(time.monotonic() - start, 3)

    def test_timeout(self):
        with patch.object(sftp, "_TIMEOUT", 0.2), self.assertRaises(TimeoutError):
            sftp.entries(
                [sys.executable, "-B", "-c", "import time; time.sleep(8)"], "/", self.cancel
            )

    def test_bad_reply_and_exit_status(self):
        # A minimal, deliberately broken subsystem. No network or SSH config.
        script = """
import struct, sys
def exchange(reply):
    n = int.from_bytes(sys.stdin.buffer.read(4), 'big')
    sys.stdin.buffer.read(n)
    sys.stdout.buffer.write(struct.pack('>I', len(reply)) + reply)
    sys.stdout.buffer.flush()
exchange(struct.pack('>BI', 2, 3))
exchange(struct.pack('>BIII', 104, int(sys.argv[1]), 1, 1) + b'/' + bytes(8))
exchange(struct.pack('>BII', 102, 2, 1) + b'h')
exchange(struct.pack('>BII', 101, 3, 1) + bytes(8))
exchange(struct.pack('>BII', 101, 4, 0) + bytes(8))
sys.exit(19)
"""
        for request_id, message in [("10", "ID mismatch"), ("1", "19")]:
            with self.subTest(request_id=request_id), self.assertRaisesRegex(OSError, message):
                sftp.entries([sys.executable, "-B", "-c", script, request_id], "/", self.cancel)


@unittest.skipIf(_fixture is None, "Optional AsyncSSH fixture not installed")
class Loopback(Sandbox, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncssh = _fixture
        assert asyncssh is not None
        ssh = (
            str(Path(os.environ["SystemRoot"]) / "System32/OpenSSH/ssh.exe")
            if os.name == "nt"
            else shutil.which("ssh")
        )
        if not ssh or not Path(ssh).is_file():
            self.skipTest("OpenSSH client not available")

        class Server(asyncssh.SSHServer):
            def begin_auth(self, username):
                return False

        fixture = self
        self.write_fails = False
        self.fail_phase = None
        self.open_limit = {}
        self.rejections = []
        self.live_files = set()
        self.links = {b"/link"}

        class Files(asyncssh.SFTPServer):
            def open(self, path, pflags, attrs):
                writing = bool(pflags & 2)
                if fixture.fail_phase == "denied" and len(fixture.rejections) == 1:
                    raise asyncssh.SFTPPermissionDenied("fixture denied")
                if sum(w == writing for _, w in fixture.live_files) >= fixture.open_limit.get(
                    writing, 128
                ):
                    fixture.rejections.append(writing)
                    raise asyncssh.SFTPFailure("Too many open files")
                f = super().open(path, pflags, attrs)
                fixture.live_files.add((f, writing))
                return f

            def close(self, file_obj):
                super().close(file_obj)
                fixture.live_files.discard((file_obj, True))
                fixture.live_files.discard((file_obj, False))
                if fixture.fail_phase == "close" and os.fsdecode(file_obj.name).endswith("b.part"):
                    raise asyncssh.SFTPFailure("fixture close failed")

            def rename(self, oldpath, newpath):
                if fixture.fail_phase == "rename" and newpath == b"/b":
                    (fixture.dst / "b").write_bytes(b"other writer")
                return super().rename(oldpath, newpath)

            def lstat(self, path):
                if fixture.fail_phase == "lookup" and path == b"/b":
                    raise asyncssh.SFTPPermissionDenied("cannot verify stage")
                if path in fixture.links:
                    return asyncssh.SFTPAttrs(permissions=0o120777, size=1)
                return super().lstat(path)

            def read(self, file_obj, offset, size):
                return super().read(file_obj, offset, min(size, 15000))

            def write(self, file_obj, offset, data):
                if (fixture.write_fails and offset) or (
                    fixture.fail_phase == "write" and data == b"b"
                ):
                    raise asyncssh.SFTPFailure("fixture disk full")
                return super().write(file_obj, offset, data)

            def realpath(self, path):
                if path == b"/alias":
                    return b"/actual"
                return super().realpath(path)

            async def scandir(self, path):
                async for item in super().scandir(path):
                    yield item
                if path == b"/":
                    for name, mode in [
                        (b"link", 0o120777),
                        (b"../bad", 0o100600),
                        (b"bad\xff", 0o100600),
                    ]:
                        attrs = asyncssh.SFTPAttrs(permissions=mode, size=1)
                        yield asyncssh.SFTPName(name, attrs=attrs)

        async def endpoint(path):
            key = asyncssh.generate_private_key("ssh-ed25519")
            server = await asyncssh.listen(
                "127.0.0.1",
                0,
                server_factory=Server,
                server_host_keys=[key],
                sftp_version=3,
                sftp_factory=lambda ch: Files(ch, chroot=os.fsencode(path)),
            )
            self.addAsyncCleanup(server.wait_closed)
            self.addCleanup(server.close)
            port = server.get_port()
            pins = self.root / ("known hosts " + str(port))
            pins.write_bytes(f"[127.0.0.1]:{port} ".encode() + key.export_public_key())
            return [
                ssh,
                "-F",
                "none",
                "-T",
                "-p",
                str(port),
                "-o",
                "BatchMode=yes",
                "-o",
                "IdentityAgent=none",
                "-o",
                "IdentityFile=none",
                "-o",
                "GlobalKnownHostsFile=none",
                "-o",
                "UpdateHostKeys=no",
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                "ConnectTimeout=3",
                "-o",
                f'UserKnownHostsFile="{pins.as_posix()}"',
                "-s",
                "--",
                "fixture@127.0.0.1",
                "sftp",
            ]

        self.a = await endpoint(self.src)
        self.b = await endpoint(self.dst)

    async def test_multi_source_upload_one_window_with_reserved_names(self):
        other = self.root / "other"
        other.mkdir()
        (self.src / "a.txt").write_bytes(b"new")
        (other / "a (1).txt").write_bytes(b"selected")
        (other / "b.txt").write_bytes(b"next")
        for name in ("a.txt", "b.txt"):
            (self.dst / name).write_bytes(b"old")
        calls, totals = [], []

        def decide(name, kind):
            calls.append(name)
            return "both", True

        count = await asyncio.to_thread(
            sftp.copy_files,
            None,
            self.src,
            ("a.txt", "a (1).txt", "b.txt"),
            self.b,
            "/",
            self.cancel,
            self.progress.append,
            source_dirs=(self.src, other, other),
            resolve=decide,
            planned=totals.append,
        )
        self.assertEqual(count, 3)
        self.assertEqual(calls, ["a.txt"])
        self.assertEqual(totals, [15])
        self.assertEqual(self.progress, [15])
        self.assertEqual(
            {p.name: p.read_bytes() for p in self.dst.iterdir()},
            {
                "a.txt": b"old",
                "a (1).txt": b"selected",
                "a (2).txt": b"new",
                "b.txt": b"old",
                "b (1).txt": b"next",
            },
        )

    async def test_distinct_ssh_sessions_cannot_replace_their_own_source(self):
        item = self.src / "chosen"
        item.write_bytes(b"selected")
        initial = item.stat()
        # Distinct client command lines, same pinned loopback server and root.
        other = self.a[:1] + ["-o", "Compression=no"] + self.a[1:]
        with self.assertRaisesRegex(ValueError, "совпадают|пересекаются"):
            await asyncio.to_thread(
                sftp.copy_files, self.a, "/", [item.name], other, "/", self.cancel,
                self.progress.append, resolve=lambda *_: ("replace", False),
            )
        self.assertEqual(list(self.src.iterdir()), [item])
        self.assertTrue(os.path.samestat(item.stat(), initial))
        self.assertEqual(self.progress, [])
        dest = self.dst / item.name
        dest.write_bytes(b"original")
        os.utime(dest, (initial.st_atime, initial.st_mtime))
        count = await asyncio.to_thread(
            sftp.copy_files, self.a, "/", [item.name], self.b, "/", self.cancel,
            self.progress.append, resolve=lambda *_: ("replace", False),
        )
        self.assertEqual(count, 1)
        self.assertEqual(dest.read_bytes(), item.read_bytes())
        self.assertEqual(list(self.dst.iterdir()), [dest])

    async def test_distinct_ssh_sessions_cannot_copy_tree_inside_source(self):
        source = self.src / "source"
        sub = source / "nested"
        sub.mkdir(parents=True)
        (source / "item").write_bytes(b"avoid recursion")
        other = self.a[:1] + ["-o", "Compression=no"] + self.a[1:]
        with self.assertRaisesRegex(ValueError, "пересекаются|itself"):
            await asyncio.to_thread(
                sftp.copy_files, self.a, "/", [source.name], other, "/source/nested",
                self.cancel, self.progress.append,
            )
        self.assertFalse(list(sub.iterdir()))
        self.assertEqual(self.progress, [])

    async def test_many_small_files_bounded_round_trips(self):
        # Real SSH + SFTP, deterministic round-trip budget instead of timing a CI host.
        items = {f"тест {i:03}.bin": bytes([i]) * (i * 521) for i in range(63)}
        items[".last"] = os.urandom(32768)
        for name, data in items.items():
            (self.src / name).write_bytes(data)
        windows = []
        original = sftp._Remote.batch

        def capture(side, op, requests, *args, **kwargs):
            windows.append((op, len(requests)))
            return original(side, op, requests, *args, **kwargs)

        with patch.object(sftp._Remote, "batch", capture):
            count = await asyncio.to_thread(
                sftp.copy_files,
                self.a,
                "/",
                list(items),
                self.b,
                "/",
                self.cancel,
                self.progress.append,
            )
        self.assertEqual(count, len(items))
        self.assertEqual({p.name: p.read_bytes() for p in self.dst.iterdir()}, items)
        self.assertEqual(self.progress, sorted(self.progress))
        self.assertEqual(self.progress[-1], sum(map(len, items.values())))
        self.assertLessEqual(len(windows), 64, "too many sequential waits for 64 small files")
        self.assertLessEqual(max(n for _, n in windows), 32)
        for op in (
            sftp._LSTAT,
            sftp._FSTAT,
            sftp._OPEN,
            sftp._READ,
            sftp._WRITE,
            sftp._CLOSE,
            sftp._RENAME,
        ):
            self.assertTrue(any(code == op and n > 1 for code, n in windows), op)

    async def test_cancel_cleanup_round_trips(self):
        names = [f"f{i:02}" for i in range(32)]
        for name in names:
            (self.src / name).write_bytes(name.encode())
        cleanup = []
        original = sftp._Remote.batch

        def capture(side, op, requests, *args, **kwargs):
            if self.cancel.is_set() and op in (sftp._LSTAT, sftp._REMOVE):
                cleanup.append((op, len(requests)))
            return original(side, op, requests, *args, **kwargs)

        with patch.object(sftp._Remote, "batch", capture), self.assertRaises(InterruptedError):
            await asyncio.to_thread(
                sftp.copy_files,
                None,
                self.src,
                names,
                self.b,
                "/",
                self.cancel,
                lambda _: self.cancel.set(),
            )
        self.assertEqual(list(self.dst.iterdir()), [])
        self.assertEqual(len(cleanup), 2)
        self.assertEqual(cleanup, [(sftp._LSTAT, 32), (sftp._REMOVE, 32)])

    async def test_small_group_partial_failures(self):
        names = ["a", "b", "c"]
        for name in names:
            (self.src / name).write_bytes(name.encode())

        # Pin the random names to trigger a genuine exclusive-create collision in slot 2.
        def fixed_stage(side, target):
            return f"/.vp-{target[1:]}.part"

        for phase in ("open", "write", "close", "rename"):
            with self.subTest(phase=phase), patch.object(sftp, "_stage", fixed_stage):
                self.fail_phase = phase
                expected = {}
                if phase == "open":
                    (self.dst / ".vp-b.part").write_bytes(b"foreign")
                    expected = {".vp-b.part": b"foreign"}
                elif phase == "rename":
                    expected = {"a": b"a", "b": b"other writer", "c": b"c"}
                with self.assertRaises(OSError):
                    await asyncio.to_thread(
                        sftp.copy_files,
                        None,
                        self.src,
                        names,
                        self.b,
                        "/",
                        self.cancel,
                        self.progress.append,
                    )
                self.assertEqual({p.name: p.read_bytes() for p in self.dst.iterdir()}, expected)
                for path in self.dst.iterdir():
                    path.unlink()

    async def test_small_group_preflight_and_cancel(self):
        names = [f"f{i:02}" for i in range(40)]
        for name in names:
            (self.src / name).write_bytes(name.encode())
        last = self.dst / names[-1]
        last.write_bytes(b"original")
        with self.assertRaises(FileExistsError):
            await asyncio.to_thread(
                sftp.copy_files, self.a, "/", names, self.b, "/", self.cancel, self.progress.append
            )
        self.assertEqual(self.progress, [])
        self.assertEqual(list(self.dst.iterdir()), [last])
        self.assertEqual(last.read_bytes(), b"original")
        last.unlink()

        def cancel_next(amount):
            if amount > sum(len(n) for n in names[:32]):
                self.cancel.set()

        for endpoint, directory in [(self.b, "/"), (None, self.dst)]:
            with self.subTest(local=endpoint is None):
                self.cancel.clear()
                with self.assertRaises(InterruptedError):
                    await asyncio.to_thread(
                        sftp.copy_files,
                        self.a,
                        "/",
                        names,
                        endpoint,
                        directory,
                        self.cancel,
                        cancel_next,
                    )
                self.assertEqual(
                    {p.name: p.read_bytes() for p in self.dst.iterdir()},
                    {n: n.encode() for n in names[:32]},
                )
                for path in self.dst.iterdir():
                    path.unlink()

    async def test_early_scan_failure_closes_directory_before_disconnect(self):
        # A retained traceback keeps the suspended generator alive past the SSH session.
        folder = self.src / "folder"
        folder.mkdir()
        for i in range(40):
            (folder / str(i)).touch()
            self.links.add(f"/folder/{i}".encode())
        events = []
        original = sftp._Remote.batch

        def capture(side, op, requests, *args, **kwargs):
            result = original(side, op, requests, *args, **kwargs)
            if op in (sftp._OPENDIR, sftp._CLOSE):
                events.append((op, side.done.is_set()))
            return result

        def visit():
            with sftp._side(self.a, self.cancel) as src:
                try:
                    sftp._plan(
                        src, "/", ["folder"], sftp._Local(), str(self.dst), False, self.cancel
                    )
                except ValueError as exc:
                    self.assertIn("Link, special file", str(exc))
                    self.assertEqual(events, [(sftp._OPENDIR, False), (sftp._CLOSE, False)])
                else:
                    self.fail("link accepted")

        with patch.object(sftp._Remote, "batch", capture):
            await asyncio.to_thread(visit)
        self.assertEqual(list(self.dst.iterdir()), [])

    async def test_handle_limits_on_both_servers(self):
        items = {f"doc{i:02}": os.urandom(i * 3) for i in range(39)}
        for name, data in items.items():
            (self.src / name).write_bytes(data)
        self.open_limit = {False: 5, True: 2}
        count = await asyncio.to_thread(
            sftp.copy_files,
            self.a,
            "/",
            list(items),
            self.b,
            "/",
            self.cancel,
            self.progress.append,
        )
        self.assertEqual(count, len(items))
        self.assertEqual(set(self.rejections), {False, True})
        self.assertFalse(self.live_files)
        self.assertEqual({p.name: p.read_bytes() for p in self.dst.iterdir()}, items)
        self.assertEqual(self.progress, sorted(self.progress))
        self.assertEqual(self.progress[-1], sum(map(len, items.values())))

    async def test_advertised_limit_caps_open_without_failing_first(self):
        # A server may disconnect on a violation: use a declared cap proactively.
        protocol = importlib.import_module("asyncssh.sftp")

        async def small_limit(handler, packet):
            packet.check_end()
            return protocol.SFTPLimits(262144, 32768, 32768, 3)

        self.open_limit = {True: 3}
        items = {str(i): bytes([i]) for i in range(13)}
        for name, data in items.items():
            (self.src / name).write_bytes(data)
        with patch.dict(
            protocol.SFTPServerHandler._packet_handlers, {b"limits@openssh.com": small_limit}
        ):
            await asyncio.to_thread(
                sftp.copy_files,
                None,
                self.src,
                list(items),
                self.b,
                "/",
                self.cancel,
                self.progress.append,
            )
        self.assertEqual(self.rejections, [])
        self.assertEqual({p.name: p.read_bytes() for p in self.dst.iterdir()}, items)

    async def test_nested_scan_uses_one_handle(self):
        # Processing the first page of a wide directory must not pin its handle in a child.
        root = self.src / "root"
        root.mkdir()
        for i in range(33):
            (root / str(i)).mkdir()
        opened = 0
        peak = 0
        original = sftp._Remote.batch

        def capture(side, op, requests, *args, **kwargs):
            nonlocal opened, peak
            result = original(side, op, requests, *args, **kwargs)
            if op == sftp._OPENDIR:
                opened += 1
                peak = max(peak, opened)
            elif op == sftp._CLOSE:
                opened -= len(requests)
            return result

        with patch.object(sftp._Remote, "batch", capture):
            await asyncio.to_thread(
                sftp.copy_files,
                self.a,
                "/",
                ["root"],
                None,
                self.dst,
                self.cancel,
                self.progress.append,
            )
        self.assertEqual(opened, 0)
        self.assertEqual(peak, 1)
        self.assertEqual(len(list((self.dst / "root").iterdir())), 33)

    async def test_mixed_open_error_stops_without_retry(self):
        names = ["first", "limit", "denied", "last"]
        for name in names:
            (self.src / name).write_bytes(b"source")
        self.open_limit = {True: 1}
        self.fail_phase = "denied"
        with self.assertRaises(PermissionError):
            await asyncio.to_thread(
                sftp.copy_files,
                None,
                self.src,
                names,
                self.b,
                "/",
                self.cancel,
                self.progress.append,
            )
        self.assertEqual(self.progress, [])
        self.assertEqual(list(self.dst.iterdir()), [])
        self.assertFalse(self.live_files)

    async def test_cleanup_skips_unverified_stage_not_its_neighbors(self):
        paths = ["/a", "/b", "/c", "/link", "/gone"]
        for path in paths[:-1]:
            (self.dst / path[1:]).write_bytes(b"data")
        self.fail_phase = "lookup"

        def cleanup():
            with sftp._side(self.b, self.cancel) as side:
                return sftp._discard_files(side, paths)

        self.assertFalse(await asyncio.to_thread(cleanup))
        self.assertEqual({p.name for p in self.dst.iterdir()}, {"b", "link"})

    async def test_open_limit_never_retries_incomplete_cleanup(self):
        for n in ("a", "b", "c"):
            (self.src / n).write_bytes(b"input")
        self.open_limit = {True: 1}
        self.links.add(b"/.vp-a.part")
        with (
            patch.object(sftp, "_stage", lambda side, target: f"/.vp-{target[1:]}.part"),
            self.assertRaisesRegex(OSError, "incomplete temporary file cleanup"),
        ):
            await asyncio.to_thread(
                sftp.copy_files,
                None,
                self.src,
                ["a", "b", "c"],
                self.b,
                "/",
                self.cancel,
                self.progress.append,
            )
        self.assertEqual(self.progress, [])
        self.assertEqual([p.name for p in self.dst.iterdir()], [".vp-a.part"])

    async def test_limit_one_keeps_progress_and_stage_ownership(self):
        # A partial exclusive OPEN succeeds before the server reports its limit.
        self.open_limit = {True: 1}
        items = {"first": b"a", "second": b"bc", "third": b"def"}
        for name, data in items.items():
            (self.src / name).write_bytes(data)
        count = await asyncio.to_thread(
            sftp.copy_files,
            None,
            self.src,
            list(items),
            self.b,
            "/",
            self.cancel,
            self.progress.append,
        )
        self.assertEqual(self.progress, [1, 3, 6])
        self.assertEqual(count, 3)
        self.assertEqual(self.rejections, [True, True])
        self.assertEqual({p.name: p.read_bytes() for p in self.dst.iterdir()}, items)
        self.assertFalse(self.live_files)

    async def test_keep_both_reserved_and_tree(self):
        names = ["a.txt", "a (1).txt", "docs"]
        (self.src / "a.txt").write_bytes(b"new")
        (self.src / "a (1).txt").write_bytes(b"selected")
        (self.src / "docs").mkdir()
        (self.src / "docs" / "file").write_bytes(b"content")
        (self.dst / "docs").mkdir()
        (self.dst / "a.txt").write_bytes(b"old")
        (self.dst / "a (2).txt").write_bytes(b"other")
        calls = []

        def decide(name, kind):
            calls.append(name)
            return "both", True

        n = await asyncio.to_thread(
            sftp.copy_files,
            None,
            self.src,
            names,
            self.b,
            "/",
            self.cancel,
            self.progress.append,
            resolve=decide,
        )
        self.assertEqual(n, 3)
        self.assertEqual(calls, ["a.txt", "docs"])
        self.assertEqual((self.dst / "a (3).txt").read_bytes(), b"new")
        self.assertEqual((self.dst / "a (1).txt").read_bytes(), b"selected")
        self.assertEqual((self.dst / "a (2).txt").read_bytes(), b"other")
        self.assertEqual((self.dst / "a.txt").read_bytes(), b"old")
        self.assertEqual((self.dst / "docs (1)" / "file").read_bytes(), b"content")
        self.assertFalse(list((self.dst / "docs").iterdir()))

    async def test_real_listing(self):
        (self.src / "Тест").mkdir()
        (self.src / ".secret").write_bytes(b"123")
        self.assertEqual(
            await asyncio.to_thread(sftp.entries, self.a, ".", self.cancel),
            ("/", [("Тест", True, 0), (".secret", False, 3)]),
        )
        self.assertEqual(
            await asyncio.to_thread(sftp.entries, self.a, "/Тест", self.cancel), ("/Тест", [])
        )

    async def test_reject_redirect_and_links(self):
        (self.src / "alias").mkdir()
        (self.src / "alias" / "a").touch()
        with self.assertRaises(ValueError):
            await asyncio.to_thread(
                sftp.copy_files,
                self.a,
                "/alias",
                ["a"],
                None,
                self.dst,
                self.cancel,
                self.progress.append,
            )
        with self.assertRaises(NotADirectoryError):
            await asyncio.to_thread(sftp.entries, self.a, "/link/other", self.cancel)
        (self.src / "nested").mkdir()
        (self.src / "nested" / "ref").touch()
        self.links.add(b"/nested/ref")
        with self.assertRaises(ValueError):
            await asyncio.to_thread(
                sftp.copy_files,
                self.a,
                "/",
                ["nested"],
                None,
                self.dst,
                self.cancel,
                self.progress.append,
            )
        self.assertEqual(list(self.dst.iterdir()), [])

    async def test_upload_cleanup(self):
        data = bytes(range(256)) * 1500
        (self.src / "file").write_bytes(data)

        async def upload(callback):
            await asyncio.to_thread(
                sftp.copy_files, None, self.src, ["file"], self.b, "/", self.cancel, callback
            )

        with self.assertRaises(InterruptedError):
            await upload(lambda _: self.cancel.set())
        self.assertEqual(list(self.dst.iterdir()), [])
        self.cancel.clear()
        self.write_fails = True
        with self.assertRaisesRegex(OSError, "fixture disk full"):
            await upload(self.progress.append)
        self.assertEqual(list(self.dst.iterdir()), [])
        (self.dst / "file").write_bytes(b"original")
        with self.assertRaises(FileExistsError):
            await upload(self.progress.append)
        self.assertEqual((self.dst / "file").read_bytes(), b"original")
        self.assertEqual((self.src / "file").read_bytes(), data)

    async def test_wrong_host_key(self):
        for pin in self.root.glob("known hosts *"):
            pin.write_bytes(b"")
        with self.assertRaisesRegex(OSError, "SSH"):
            await asyncio.to_thread(sftp.entries, self.a, "/", self.cancel)

    async def test_upload_relay_download(self):
        local = self.root / "local"
        downloaded = self.root / "download"
        downloaded.mkdir()
        names = self.populate(local)
        for src, start, dst, end, result in [
            (None, local, self.a, "/", self.src),
            (self.a, "/", self.b, "/", self.dst),
            (self.b, "/", None, downloaded, downloaded),
        ]:
            self.progress.clear()
            count = await asyncio.to_thread(
                sftp.copy_files, src, start, names, dst, end, self.cancel, self.progress.append
            )
            self.assertEqual(count, 3)
            self.check_tree(result)
        self.check_tree(local)
        self.check_tree(self.src)
        self.check_tree(self.dst)


if __name__ == "__main__":
    unittest.main()
