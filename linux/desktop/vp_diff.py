"""Read-only SFTP comparison. No GTK objects enter the worker."""
from __future__ import annotations
import os
import re
import stat
import threading
from collections import Counter
from contextlib import closing
from difflib import SequenceMatcher
from typing import NamedTuple

import vp_sftp as s
from vp_edit import LIMIT, File, _snapshot


def _local(name, cancel):
    # Pin every parent with O_NOFOLLOW; never resolve a symlink picked in a dialog.
    if not os.path.isabs(name) or not s._safe(os.path.basename(name)):
        raise ValueError('Expected absolute file path')
    with closing(s._LocalDestination()) as side:
        s._directory(side, os.path.dirname(name), cancel)
        before = side.info(name)
        if not stat.S_ISREG(s._attrs(before)[0]) or before.st_size > LIMIT:
            raise ValueError('Unsafe local file')

        def verify(info):
            if (not os.path.samestat(info, before) or info.st_size != before.st_size
                    or info.st_mtime_ns != before.st_mtime_ns or info.st_ctime_ns != before.st_ctime_ns):
                raise OSError('Local file changed')

        s._check(cancel)
        with side.open(name) as handle:
            verify(os.fstat(handle.fileno()))
            raw = handle.read(before.st_size + 1)
            if len(raw) != before.st_size:
                raise OSError('Local size changed')
            verify(os.fstat(handle.fileno()))
        side.recheck()
        verify(side.info(name))
        return raw


def read_pair(source: File, target: File | str, cancel):
    """Use exactly the two approved routes. No SFTP failure can become a local read."""
    routes = (source, target) if isinstance(target, File) else (source,)

    def check():
        s._check(cancel)
        for route in routes:
            route.check()

    def remote(route):
        check()
        with s._side(route.argv, cancel) as side:
            check()
            raw = _snapshot(side, route.name).raw
        check()
        return raw

    left = remote(source)
    right = remote(target) if isinstance(target, File) else _local(target, cancel)
    check()
    return compare(left, right, cancel)


class Cell(NamedTuple):
    number: int
    text: str
    highlight: tuple = ()


class Row(NamedTuple):
    left: Cell | None
    right: Cell | None
    change: int | None


class Result(NamedTuple):
    rows: list
    counts: tuple
    status: str = 'different'
    identical: bool = False


class TooComplex(Exception):
    pass


class _Matcher(SequenceMatcher):
    # Charge for every candidate index in each subproblem, not just input
    # bytes. Repeated lines can otherwise make even a small diff quadratic.
    budget = 2_000_000

    def __init__(self, a, b, cancel):
        super().__init__(None, a, b, autojunk=False)
        self.cancel = cancel
        self.left, self.right = a, b
        self.cost = Counter(b)

    def find_longest_match(self, alo=0, ahi=None, blo=0, bhi=None):
        ahi = len(self.left) if ahi is None else ahi
        bhi = len(self.right) if bhi is None else bhi
        s._check(self.cancel)
        self.budget -= bhi - blo
        for i in range(alo, ahi):
            self.budget -= 1 + self.cost[self.left[i]]
            if self.budget < 0:
                raise TooComplex
        return super().find_longest_match(alo, ahi, blo, bhi)


def _opcodes(a, b, cancel):
    start, end, stop = 0, len(a), len(b)
    while start < min(end, stop) and a[start] == b[start]:
        start += 1
    while start < min(end, stop) and a[end-1] == b[stop-1]:
        end -= 1
        stop -= 1
    matcher = _Matcher(a[start:end], b[start:stop], cancel)
    yield 'equal', 0, start, 0, start
    for tag, i, j, k, m in matcher.get_opcodes():
        yield tag, start+i, start+j, start+k, start+m
    yield 'equal', end, len(a), stop, len(b)


def _highlight(a, b):
    start = end = 0
    length = min(len(a), len(b))
    while start < length and a[start] == b[start]:
        start += 1
    while end < length - start and a[-1-end] == b[-1-end]:
        end += 1
    return (start, len(a) - end), (start, len(b) - end)


def compare(left, right, cancel=None):
    cancel = cancel or threading.Event()
    s._check(cancel)
    if max(len(left), len(right)) > LIMIT:
        raise ValueError('File too large')
    try:
        a, b = left.decode(), right.decode()
    except UnicodeDecodeError:
        return Result([], (0, 0, 0), 'binary', left == right)
    if any(re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]', text) for text in (a, b)):
        return Result([], (0, 0, 0), 'binary', left == right)
    if left == right:
        return Result([], (0, 0, 0), 'equal', True)
    try:
        for text in (a, b):
            if text.count('\n') + text.count('\r') > 40000:
                raise TooComplex
        return _align(a.splitlines(True), b.splitlines(True), cancel)
    except TooComplex:
        return Result([], (0, 0, 0), 'complex')


def _display(line):
    # Preserve byte-level differences even for BOM, CRLF and absent final LF.
    ending = '' if line.endswith('\n') else ' ⟨EOF⟩'
    return (line.removesuffix('\n').replace('\r', '␍').replace('\ufeff', '⟨BOM⟩')
            .replace('\u2028', '⟨LS⟩').replace('\u2029', '⟨PS⟩') + ending)


def _align(a, b, cancel):
    if any(len(lines) > 20000 or any(len(line) > 2048 for line in lines) for lines in (a, b)):
        raise TooComplex
    rows = []
    counts = [0, 0, 0]
    block = -1
    for tag, i, j, k, m in _opcodes(a, b, cancel):
        if tag != 'equal':
            block += 1
        for offset in range(max(j - i, m - k)):
            if offset % 256 == 0:
                s._check(cancel)
            x, y = i + offset, k + offset
            old = Cell(x + 1, _display(a[x])) if x < j else None
            new = Cell(y + 1, _display(b[y])) if y < m else None
            change = None
            if tag != 'equal':
                change = block
                if old and new:
                    counts[0] += 1
                    before, after = _highlight(old.text, new.text)
                    old = old._replace(highlight=before)
                    new = new._replace(highlight=after)
                else:
                    counts[1 if old else 2] += 1
            rows.append(Row(old, new, change))
    return Result(rows, tuple(counts))


class Fold(NamedTuple):
    start: int
    count: int
    title: str


class View:
    """One change index for both layouts. Fold identity is independent of scrolling."""

    def __init__(self, result):
        self.result = result
        self.current = 0
        self.expanded = set()
        self.switch(False)

    @property
    def anchor(self):
        return self.positions[self.current] if self.positions else 0

    def move(self, step):
        if self.positions:
            self.current = (self.current + step) % len(self.positions)

    def click(self, index):
        if not 0 <= index < len(self.lines):
            return
        line = self.lines[index]
        if isinstance(line, Fold):
            self.expanded.symmetric_difference_update({line.start})
            self.switch(False)
        elif line.change is not None:
            self.current = line.change

    def switch(self, split):
        self.split = split
        self.lines, self.positions = [], []
        rows = self.result.rows
        i = 0
        while i < len(rows):
            row = rows[i]
            if row.change == len(self.positions):
                self.positions.append(len(self.lines))
            if split:
                self.lines.append(row)
            elif row.change is not None:
                if row.left:
                    self.lines.append(Row(row.left, None, row.change))
                if row.right:
                    self.lines.append(Row(None, row.right, row.change))
            else:
                start = i
                title = '…'
                while i < len(rows) and rows[i].change is None:
                    text = rows[i].left.text.strip()
                    if text.startswith('[') and text.endswith(']'):
                        title = text
                    i += 1
                self.lines.append(Fold(start, i - start, title))
                if start in self.expanded:
                    self.lines.extend(rows[start:i])
                continue
            i += 1
