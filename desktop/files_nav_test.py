"""python -B files_nav_test.py target/nav15/release/vulporyn.exe (loopback only)."""
import ctypes as C
from ctypes import wintypes as W
from pathlib import Path
import sys
import struct
import time
from ssh_manager_test import wp
from panels_test import (command, connect_beside, listing, NEXT_PANE, FILES, STACKED,
                         SIDE_BY_SIDE, UploadApp, fixture, g, wc, windows, wait)
from pane_tabs_test import connect, command as ssh_command


class Gui(C.Structure):
    _fields_ = [('size', W.DWORD), ('flags', W.DWORD), ('active', W.HWND),
                ('focus', W.HWND), ('rest', W.HWND * 4), ('rect', W.RECT)]


def focused(h):
    info = Gui(C.sizeof(Gui))
    assert C.windll.user32.GetGUIThreadInfo(wp.GetWindowThreadProcessId(h)[0], C.byref(info))
    return info.focus


def alt(src, key, dst, label, repeat=False):
    assert focused(src) == src, (label, 'source', focused(src), src)
    g.PostMessage(src, wc.WM_SYSKEYDOWN, key, (1 << 29) | (repeat << 30) | 1)
    g.PostMessage(src, wc.WM_SYSKEYUP, key, -536870911)
    time.sleep(.12)
    wait(lambda: focused(src) == dst, f'{label}: got {focused(src)}, expected {dst}', 2)


def panel(app):
    def visible():
        return set(windows(app.p.pid, 'VulporynFiles'))
    before = visible()
    command(app.h, FILES)
    h = wait(lambda: visible() - before, 'new panel').pop()
    view = listing(h, '/', 1)
    wait(lambda: focused(h) == view, 'initial list focus')
    return view


def run(exe, a, b, split=False):
    with (a.app / 'known_hosts').open('ab') as pins:
        pins.write((b.app / 'known_hosts').read_bytes())
    received = []
    a.key_input = lambda data: received.append(('a', data))
    b.key_input = lambda data: received.append(('b', data))
    if split:
        # Only the four directional actions are bound; Up is remapped to Alt+U.
        keys = [512 + k for k in (wc.VK_LEFT, wc.VK_RIGHT, ord('U'), wc.VK_DOWN)]
        (a.app / 'keys-v1.bin').write_bytes(struct.pack('<40i', *(keys + [0] * 36)))
    app = UploadApp(exe, a)
    try:
        if split:
            app.connect(a)
            connect_beside(app, b)
            command(app.h, SIDE_BY_SIDE)
            command(app.h, NEXT_PANE)
            first = panel(app)
            command(app.h, NEXT_PANE)
            second = panel(app)
            command(app.h, NEXT_PANE)  # Deliberately stale: focus remains on second.
            alt(second, wc.VK_RIGHT, second, 'sync on boundary')
            assert not received, received
            g.PostMessage(app.h, wc.WM_CHAR, ord('z'), 0)
            wait(lambda: received, 'probe active pane')
            assert received == [('b', 'z')], received
            received.clear()
            command(app.h, NEXT_PANE)
            alt(second, wc.VK_LEFT, first, 'stale pane')
            alt(first, wc.VK_RIGHT, first, 'repeat', True)
            alt(first, wc.VK_RIGHT, second, 'horizontal split')
            alt(second, wc.VK_RIGHT, second, 'split boundary')
            command(app.h, STACKED)
            time.sleep(.2)
            alt(second, wc.VK_UP, second, 'old chord disabled')
            alt(second, ord('U'), first, 'custom up')
            alt(first, wc.VK_DOWN, second, 'stacked split')
            root = g.GetParent(second)
            command(root, 405)
            combo = g.GetDlgItem(root, 425)
            wait(lambda: g.IsWindowVisible(combo), 'twin panel')
            g.SendMessage(combo, wc.CB_SETCURSEL, 0, 0)
            g.PostMessage(root, wc.WM_COMMAND, (wc.CBN_SELCHANGE << 16) | 425, combo)
            twin = g.GetDlgItem(root, 422)
            wait(lambda: focused(root) == twin, 'twin listing')
            alt(twin, wc.VK_LEFT, second, 'twin left')
            alt(second, wc.VK_RIGHT, twin, 'twin right')
            assert not received, received
            print('PASS: stale focus, split axes, boundaries, repeat, remap, twins, no PTY input')
            return
        connect(app, a, ssh_command(a, False))
        app.connect(b)
        right = panel(app)
        g.PostMessage(right, wc.WM_KEYDOWN, wc.VK_DOWN, 1)
        wait(lambda: g.SendMessage(right, 0x100C, -1, 2) == 0, 'unmodified list navigation')
        alt(right, wc.VK_LEFT, app.h, 'tab without a panel')
        assert not g.IsWindowVisible(right)
        left = panel(app)
        alt(left, wc.VK_RIGHT, right, 'next tab')
        assert not g.IsWindowVisible(left)
        alt(right, wc.VK_RIGHT, left, 'wrap')
        alt(left, ord('2'), right, 'direct tab')
        alt(right, ord('1'), left, 'first tab')
        assert not received, received
        print('PASS: tabs, fallback, wrap, digits, no PTY input')
    finally:
        import psutil
        clients = psutil.Process(app.p.pid).children(recursive=True) if app.p.poll() is None else []
        app.close()
        app.p.wait(5)
        _, live = psutil.wait_procs(clients, timeout=5)
        assert not live, live
        wait(lambda: not a.ready.is_set() and not b.ready.is_set(), 'SSH release')


if __name__ == '__main__':
    for split in (False, True):
        with fixture() as a, fixture() as b:
            run(Path(sys.argv[1]).resolve(strict=True), a, b, split)
