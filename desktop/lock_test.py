"""Private desktop only. Two real loopback SSH PTYs, no global input or clipboard."""
from pathlib import Path
import asyncio
import ctypes
import sys
import time

from panels_test import command, connect_beside, close_sessions, listing, text, NEXT_PANE
from upload_test import UploadApp, drop, fixture, g, wait, wc, windows, UPLOAD
from workspaces_test import require_private

TOGGLE = 50024


def exercise(exe, a, b):
    with (a.app / 'known_hosts').open('ab') as pins:
        pins.write((b.app / 'known_hosts').read_bytes())
    received = [[], []]
    note = a.root / 'view-only.txt'
    note.write_bytes(b'original')
    writers = []
    a.key_probe = lambda process: writers.append((asyncio.get_running_loop(), process))
    a.key_input, b.key_input = (entry.append for entry in received)
    app = UploadApp(exe, a)
    h, pid = app.h, app.p.pid

    def type_text(text):
        for char in text:
            g.PostMessage(h, wc.WM_CHAR, ord(char), 1)

    def read():
        return [''.join(entry) for entry in received]

    scale = ctypes.windll.user32.GetDpiForWindow(h) / 96

    def pos(x, y):
        return (round(y * scale) << 16) | round(x * scale)

    def check_menu(caption, keyboard=False):
        if keyboard:
            g.PostMessage(h, wc.WM_KEYDOWN, wc.VK_APPS, 1)
        else:
            g.PostMessage(h, wc.WM_RBUTTONUP, 0, pos(243, 14))
        popup = wait(lambda: windows(pid, '#32768'), 'tab context menu')[0]
        try:
            menu = g.SendMessage(popup, 0x01E1, 0, 0)
            buf = ctypes.create_unicode_buffer(100)
            assert ctypes.windll.user32.GetMenuStringW(ctypes.c_void_p(menu), TOGGLE, buf, len(buf), 0)
            assert buf.value == caption, buf.value
        finally:
            g.PostMessage(h, wc.WM_CANCELMODE, 0, 0)
            wait(lambda: not windows(pid, '#32768'), 'menu dismissal')

    def blocked():
        type_text('discard-me\r\x03')
        for key in (wc.VK_UP, wc.VK_F10, wc.VK_INSERT):
            g.PostMessage(h, wc.WM_KEYDOWN, key, 1)
        time.sleep(.32)
        assert read() == ['left', 'right'], 'locked PTY received input: ' + repr(read())
        assert a.ready.is_set() and b.ready.is_set()

    try:
        app.connect(a)
        type_text('left')
        wait(lambda: read()[0] == 'left', 'left PTY')
        connect_beside(app, b)
        type_text('right')
        wait(lambda: read()[1] == 'right', 'right PTY')
        check_menu('Только просмотр')
        command(h, TOGGLE)
        blocked()

        check_menu('Снять блокировку', keyboard=True)
        command(h, NEXT_PANE)
        blocked()
        # Switch to an independent tab and return, without global mouse input.
        for x in (100, 243):
            for msg in (wc.WM_LBUTTONDOWN, wc.WM_LBUTTONUP):
                g.PostMessage(h, msg, 0, pos(x, 14))
        blocked()
        # Вторая панель того же сеанса: читать можно, передавать и править нельзя.
        command(h, 215)
        panel = wait(lambda: windows(pid, 'VulporynFiles'), 'две панели SFTP')[0]
        left = listing(panel, '/', 2)
        combo = g.GetDlgItem(panel, 425)
        assert g.SendMessage(combo, wc.CB_GETCOUNT, 0, 0) == 1, 'доступен только текущий сеанс'
        g.SendMessage(combo, wc.CB_SETCURSEL, 0, 0)
        g.SendMessage(panel, wc.WM_COMMAND, (wc.CBN_SELCHANGE << 16) | 425, combo)
        right = g.GetDlgItem(panel, 422)
        assert 'завершён' not in text(panel, 408), text(panel, 408)
        wait(lambda: g.IsWindowEnabled(right) and text(panel, 421) == '/'
             and g.SendMessage(right, 0x1004, 0, 0) == 2, 'корень справа')
        g.PostMessage(right, wc.WM_KEYDOWN, wc.VK_END, 1)
        wait(lambda: g.SendMessage(right, 0x100c, -1, 1) == 1, 'файл справа')
        g.PostMessage(right, wc.WM_KEYDOWN, wc.VK_F4, 1)
        wait(lambda: 'Только просмотр' in text(panel, 408), 'правки справа запрещены')
        assert not windows(pid, 'VulporynRemoteEdit')
        edit = g.GetDlgItem(panel, 421)
        g.SendMessage(edit, wc.WM_SETTEXT, 0, '/target')
        g.PostMessage(edit, wc.WM_KEYDOWN, wc.VK_RETURN, 1)
        wait(lambda: g.IsWindowEnabled(right) and text(panel, 421) == '/target'
             and g.SendMessage(right, 0x1004, 0, 0) == 0, 'переход справа')
        assert listing(panel, '/', 2) == left
        g.PostMessage(left, wc.WM_KEYDOWN, wc.VK_END, 1)
        wait(lambda: g.SendMessage(left, 0x100c, -1, 2) == 1, 'выделение слева')
        assert not any(g.IsWindowEnabled(g.GetDlgItem(panel, i)) for i in (406, 410))
        assert not a.written and not b.written and not list(a.target.iterdir())
        command(panel, 423)
        wait(lambda: g.IsWindowEnabled(right) and text(panel, 421) == '/'
             and g.SendMessage(right, 0x1004, 0, 0) == 2, 'возврат в корень справа')
        g.PostMessage(panel, wc.WM_CLOSE, 0, 0)
        wait(lambda: not g.IsWindow(panel), 'закрытие двух панелей')
        print('PASS: две панели одного сеанса, независимая навигация, без правок и передач')
        command(h, 213)
        panel = wait(lambda: windows(pid, 'VulporynFiles'), 'locked SFTP directory')[0]
        view = listing(panel, '/', 2)
        g.PostMessage(view, wc.WM_KEYDOWN, wc.VK_END, 1)
        wait(lambda: g.SendMessage(view, 0x100c, -1, 1) == 1, 'focus file')
        assert not g.IsWindowEnabled(g.GetDlgItem(panel, 406))
        g.PostMessage(view, wc.WM_KEYDOWN, wc.VK_F4, 1)
        wait(lambda: 'Только просмотр' in text(panel, 408), 'locked editor refused')
        assert not windows(pid, 'VulporynRemoteEdit') and note.read_bytes() == b'original'
        g.PostMessage(panel, wc.WM_CLOSE, 0, 0)
        wait(lambda: not g.IsWindow(panel), 'locked listing closed')
        for op in (207, 50016, 50017, 217, 205, 206):
            command(h, op)
        sample = a.app / 'drop.txt'
        sample.write_text('fixture', encoding='utf8')
        # A centered divider puts the legacy drop's center in the gutter.
        # Move the separator first so this targets the left PTY.
        _, _, width, height = g.GetClientRect(h)
        for msg, x in ((wc.WM_LBUTTONDOWN, width // 2), (wc.WM_MOUSEMOVE, width * 3 // 5),
                       (wc.WM_LBUTTONUP, width * 3 // 5)):
            g.PostMessage(h, msg, int(msg != wc.WM_LBUTTONUP), (height // 2 << 16) | x)
        drop(h, [sample])
        time.sleep(.35)
        for cls in ('#32770', 'VulporynSessions', 'VulporynFiles', UPLOAD):
            assert not windows(pid, cls), cls
        assert not a.written and not b.written
        loop, process = writers[0]
        loop.call_soon_threadsafe(process.stdout.write, 'LOCKED_LIVE_OUTPUT\r\n')
        time.sleep(.28)
        command(h, 50023)
        panel = wait(lambda: windows(pid, 'VulporynSearch'), 'locked search')[0]
        query = g.GetDlgItem(panel, 4301)
        g.SendMessage(query, wc.WM_SETTEXT, 0, 'LOCKED_LIVE_OUTPUT')
        wait(lambda: g.SendMessage(g.GetDlgItem(panel, 4310), wc.LB_GETCOUNT, 0, 0) > 0, 'output hit')
        g.PostMessage(query, wc.WM_KEYDOWN, wc.VK_ESCAPE, 1)
        wait(lambda: not g.IsWindow(panel), 'search close')
        blocked()
        command(h, TOGGLE)
        type_text('ok')
        wait(lambda: read() == ['leftok', 'right'], 'fresh left input only: ' + repr(read()))
        command(h, NEXT_PANE)
        type_text('ok')
        wait(lambda: read() == ['leftok', 'rightok'], 'fresh right input only')
        drop(h, [sample])
        review = wait(lambda: windows(pid, UPLOAD), 'unlocked drop control')[0]
        command(h, TOGGLE)
        warning = wait(lambda: windows(pid, '#32770'), 'pending review blocks lock')[0]
        assert g.GetWindowText(warning) == 'Блокировка не включена'
        command(warning, wc.IDOK)
        g.PostMessage(review, wc.WM_CLOSE, 0, 0)
        wait(lambda: not g.IsWindow(review), 'review close')
        type_text('!')
        wait(lambda: read() == ['leftok', 'rightok!'], 'no deferred lock')
        print('PASS: menus, split lock, tab switch, SSH, keys, drop, live search, explicit unlock without replay, pending review')
    finally:
        close_sessions(app, a, b)


if __name__ == '__main__':
    require_private()
    with fixture() as first, fixture() as second:
        exercise(Path(sys.argv[1]).resolve(strict=True), first, second)
