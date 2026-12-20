"""Local, opt-in layout snapshots. No terminals, subprocesses or GTK here."""

import hashlib
import json
import os
import re
from dataclasses import dataclass
from typing import Optional

from vp_core import PROFILE_COLORS, SSHProfile, _atomic_setting, _lock_directory, _read_book


def reference(profile):
    # SSHBook has no immutable IDs. Bind *all* fields, including auth and key path,
    # without duplicating those fields or ever reading the contents of a key.
    fields = [profile.label, profile.name, profile.group, profile.auth, profile.key,
              profile.favorite, profile.color]
    return hashlib.sha256(json.dumps(fields).encode("ascii")).hexdigest()


def resolve(item, profiles):
    refs = {p["profile"] for tab in item["tabs"] for p in tab["panes"] if "profile" in p}
    return {ref: p for p in profiles if (ref := reference(p)) in refs}


def _require(condition):
    if not condition:
        raise ValueError("Проверьте формат рабочих пространств.")


def _keys(obj, fields):
    _require(isinstance(obj, dict) and set(obj) == set(fields.split()))


def _text(value, limit=64):
    return isinstance(value, str) and len(value) <= limit and value.isprintable()


def _folder(value):
    return _text(value, 4096) and value.startswith("/")


def _index(value, count):
    return type(value) is int and 0 <= value < count


def _validate(item):
    _keys(item, "name tabs active compact")
    name, tabs = item["name"], item["tabs"]
    if not _text(name) or not name or name != name.strip():
        raise ValueError("Введите название от 1 до 64 символов.")
    if not isinstance(tabs, list) or not 1 <= len(tabs) <= 32:
        raise ValueError("Можно сохранить от 1 до 32 вкладок.")
    _require(_index(item["active"], len(tabs)))
    flat = []
    for tab in tabs:
        _keys(tab, "title focus panes axis ratio")
        panes = tab["panes"]
        _require(isinstance(panes, list) and 1 <= len(panes) <= 2)
        _require(_index(tab["focus"], len(panes)) and _text(tab["title"]))
        _require(tab["axis"] in ("horizontal", "vertical") and _index(tab["ratio"], 1001))
        for p in panes:
            _require(isinstance(p, dict))
            if "profile" in p:
                _keys(p, "profile color files")
                _require(_text(p["profile"]) and re.fullmatch("[0-9a-f]{64}", p["profile"]))
                _require(p["color"] in ("", *PROFILE_COLORS))
            else:
                _keys(p, "shell cwd files")
                _require(p["shell"] in ("sh", "default") and _folder(p["cwd"]))
            _require(p["files"] is None or _folder(p["files"]))
            flat.append(p)
    sides = item["compact"]
    _require(isinstance(sides, list) and len(sides) in (0, 2))
    for side in sides:
        _keys(side, "pane path")
        index = side["pane"]
        _require(index is None or (_index(index, len(flat)) and "profile" in flat[index]))
        _require(_folder(side["path"]))


def _validate_document(doc):
    _keys(doc, "version view items")
    _require(type(doc["version"]) is int and doc["version"] == 1 and doc["view"] in ("list", "layout"))
    items = doc["items"]
    if not isinstance(items, list) or len(items) > 32:
        raise ValueError("Можно сохранить до 32 пространств.")
    for item in items:
        _validate(item)
    if len({s["name"].casefold() for s in items}) != len(items):
        raise ValueError("Такое название уже есть. Введите другое.")


def _unique(pairs):
    row = dict(pairs)
    _require(len(row) == len(pairs))
    return row


def capture(name, ws, position, profiles, compact=None):
    if len(ws.pages) > 32:
        raise ValueError("Можно сохранить до 32 вкладок.")
    tabs, sides, indices = [], [], {}
    for page in ws.pages:
        panes = []
        for pane in page.panes:
            indices[id(pane)] = len(indices)
            target = pane.endpoint
            if target:
                if not isinstance(target, SSHProfile) or not any(
                        p.endpoint == target.endpoint and p.for_session() == target.for_session()
                        for p in profiles):
                    raise ValueError("Профиль SSH не сохранён или изменился. Проверьте вкладки.")
                spec = {"profile": reference(target), "color": target.color}
            else:
                spec = {"shell": "sh" if pane.program == "/bin/sh" else "default", "cwd": pane.cwd()}
            # Never turn manual SSH, the address editor or terminal output into a path.
            panel = pane.panel
            path = panel.path if panel and not pane.manual and not panel.loading else None
            if not panel and not pane.manual:
                path = getattr(pane, "pending_files", None)
            spec["files"] = path if _folder(path) else None
            panes.append(spec)
        tabs.append({
            "title": page.title, "focus": page.panes.index(page.current), "panes": panes,
            "axis": page.axis, "ratio": position(page) if len(panes) == 2 else 500,
        })
    if compact:
        for side in compact.sides:
            if side.loading or not _folder(side.path) or (side.pane and not side.pane.endpoint):
                sides.clear()
                break
            sides.append({"pane": indices[id(side.pane)] if side.pane else None, "path": side.path})
    item = {"name": name.strip(), "tabs": tabs, "active": ws.pages.index(ws.page), "compact": sides}
    _validate(item)
    return item


@dataclass(frozen=True)
class Session:
    index: int
    endpoint: Optional[SSHProfile]
    start: Optional[str]
    program: Optional[str]
    files: Optional[str]


@dataclass(frozen=True)
class Tab:
    title: str
    axis: str
    ratio: int
    focus: int
    panes: list


@dataclass(frozen=True)
class Plan:
    tabs: list
    active: int
    compact: list
    targets: list
    skipped: list


def available(path):
    return os.path.isdir(path) and os.access(path, os.X_OK)


def prepare(item, profiles):
    """Resolve references without touching live tabs or probing remote paths."""
    _validate(item)
    targets, skipped, tabs = [], [], []
    known = resolve(item, profiles)
    active, index = 0, -1
    for i, tab in enumerate(item["tabs"]):
        panes = []
        for j, spec in enumerate(tab["panes"]):
            index += 1
            which = f"Вкладка {i + 1}, область {j + 1}: "
            files = spec["files"]
            profile = start = program = None
            if "profile" in spec:
                profile = known.get(spec["profile"])
                if not profile:
                    skipped.append(which + "профиль SSH удалён или изменён")
                    continue
                if profile.auth == "key" and not (
                    os.path.isfile(profile.key) and os.access(profile.key, os.R_OK)
                ):
                    skipped.append(which + "недоступен ключ профиля SSH")
                    continue
                targets.append(profile)
            else:
                if spec["shell"] == "sh":
                    program = "/bin/sh"
                if available(spec["cwd"]):
                    start = spec["cwd"]
                else:
                    skipped.append(which + "недоступна папка «" + spec["cwd"] + "»")
                if files and not available(files):
                    skipped.append(which + "недоступна папка панели «" + files + "»")
                    files = None
            panes.append(Session(index, profile, start, program, files))
        if panes:
            if i == item["active"]:
                active = len(tabs)
            focus = tab["focus"] if len(panes) == 2 else 0
            tabs.append(Tab(tab["title"], tab["axis"], tab["ratio"], focus, panes))
    compact = []
    live = {p.index for tab in tabs for p in tab.panes}
    for side in item["compact"]:
        idx, path = side["pane"], side["path"]
        if (idx is None and not available(path)) or (idx is not None and idx not in live):
            skipped.append("Две панели: недоступна папка или профиль — «" + path + "»")
            compact.clear()
            break
        compact.append((idx, path))
    return Plan(tabs, active, compact, targets, skipped)


class Spaces:
    limit = 8 * 1024 * 1024

    def __init__(self, path, *, session=None):
        self.session = session
        self.path = None if session is not None else path.with_name("workspaces.v1")
        self.snapshot = self._read()
        self.view, self.items = "list", []
        if self.snapshot is not None:
            try:
                data = json.loads(self.snapshot.decode("utf8"), object_pairs_hook=_unique)
                _validate_document(data)
            except (ValueError, RecursionError) as exc:
                raise ValueError("Не удалось прочитать workspaces.v1. Файл не изменён.") from exc
            self.view, self.items = data["view"], data["items"]

    def switch(self, view):
        self._commit(self.items, view)

    def save(self, item):
        self._commit([*self.items, item], self.view)

    def remove(self, item):
        items = self.items.copy()
        items.remove(item)
        self._commit(items, self.view)

    def _read(self):
        if self.session is not None:
            return self.session.temporary('spaces')
        return _read_book(self.path, self.limit)

    def check_current(self):
        if self.snapshot != self._read():
            raise ValueError("Список изменился в другом окне. Откройте его заново.")

    def _commit(self, items, view):
        document = {"version": 1, "view": view, "items": items}
        _validate_document(document)
        data = json.dumps(document, ensure_ascii=False).encode("utf8")
        if len(data) > self.limit:
            raise ValueError("Слишком большой файл рабочих пространств.")
        if self.session is not None:
            self.session.remember('spaces', self.snapshot, data)
        else:
            if self.path is None:
                raise ValueError("Не выбрано хранилище рабочих пространств.")
            folder = self.path.parent
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            with _lock_directory(folder):
                self.check_current()
                _atomic_setting(self.path, data)
        self.items, self.view, self.snapshot = items, view, data
