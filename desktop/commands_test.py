"""Private Win32 desktop only: vp_private probe, then vp_private commands_test.

Only the disposable SSH PTY receives input. It records text and executes nothing.
"""
import ctypes as c
from pathlib import Path
import sys
import time
from unittest.mock import patch

import psutil
import upload_fixture
from upload_test import UploadApp, children, g, wait, wc, windows
from workspaces_test import require_private, wp

PANEL = 'VulporynCommands'
LOCK, OPEN = 50024, 50025
QUERY, LIST, FOLDER, FAVORITES, STAR, ADD, EDIT, INSERT, PREVIEW, FIRST, SECOND, STATUS, CANCEL = range(4601, 4614)
TITLE, GROUP, PATTERN, SAVE, DELETE = range(4620, 4625)
LOGS = 'Логи контейнера'
TEMPLATE = 'docker logs --tail {lines} {container}'
CONTAINER, LINES = 'vp-worker-51', '57421'
CUSTOM, RENAMED = 'Проба палитры', 'Проверка палитры'


def exercise(exe, f, restart=False):
    store = f.app / 'commands.v1'
    received, expected = bytearray(), bytearray()
    f.key_input = lambda data: received.extend(data.encode('utf-8'))
    app = UploadApp(exe, f)
    main, pid = app.h, app.p.pid

    def owned(hwnd):
        assert app.p.poll() is None and hwnd and wp.GetWindowThreadProcessId(hwnd)[1] == pid, 'stale or foreign HWND'
        return hwnd

    def post(hwnd, msg, w=0, l=0):
        g.PostMessage(owned(hwnd), msg, w, l)

    def barrier(payload=b''):
        # Compare the entire stream, including interleaved chunks, CR/LF and late duplicates.
        expected.extend(payload + b'|')
        post(main, wc.WM_CHAR, ord('|'), 1)
        wait(lambda: received.count(b'|') >= expected.count(b'|'), 'SSH PTY barrier')
        assert received == expected, (bytes(received), bytes(expected))

    def palette():
        owned(main)
        found = windows(pid, PANEL)
        assert len(found) <= 1, 'duplicate command palette'
        if found:
            assert g.GetWindow(owned(found[0]), wc.GW_OWNER) == main, 'wrong popup owner'
            return found[0]

    def show():
        assert not palette()
        post(main, wc.WM_COMMAND, OPEN)
        return wait(palette, 'WM_COMMAND 50025: no owned VulporynCommands palette')

    def ctrl(number):
        return owned(g.GetDlgItem(owned(panel), number))

    def text(hwnd):
        buf = c.create_unicode_buffer(2048)
        g.SendMessage(owned(hwnd), wc.WM_GETTEXT, len(buf), c.addressof(buf))
        return buf.value

    def fill(number, value):
        h = ctrl(number)
        assert g.IsWindowVisible(h) and g.IsWindowEnabled(h), number
        assert g.SendMessage(h, wc.WM_SETTEXT, 0, value), number
        assert text(h) == value, number

    def click(number):
        h = ctrl(number)
        assert g.IsWindowVisible(h) and g.IsWindowEnabled(h), number
        post(h, wc.BM_CLICK)

    def count():
        return g.SendMessage(ctrl(LIST), wc.LB_GETCOUNT, 0, 0)

    def search(query, total=1):
        fill(QUERY, query)
        wait(lambda: count() == total, f'{query!r}: expected {total} result(s)')

    def preview(value):
        wait(lambda: text(ctrl(PREVIEW)).strip() == value and g.IsWindowEnabled(ctrl(INSERT)), value)

    def geometry():
        x, y = g.ClientToScreen(main, (0, 0))
        _, _, width, height = g.GetClientRect(main)
        left, top, right, bottom = g.GetWindowRect(panel)
        assert x <= left < right <= x + width and y <= top < bottom <= y + height
        assert right - left < width and bottom - top < height, 'expected overlay, not a full pane'
        rects = {}
        for number in (QUERY, LIST, FOLDER, FAVORITES, STAR, ADD, EDIT, INSERT, PREVIEW, FIRST, SECOND, CANCEL):
            h = ctrl(number)
            l, t, r, b = rects[number] = g.GetWindowRect(h)
            assert g.IsWindowVisible(h) and left <= l < r <= right and top <= t < b <= bottom, (number, rects[number])
        assert rects[QUERY][3] <= rects[LIST][1] and rects[FIRST][2] <= rects[SECOND][0]
        for n in (FIRST, SECOND):
            assert rects[LIST][3] <= rects[n][1] and rects[n][3] <= rects[PREVIEW][1]
        print('PASS owned compact palette and control geometry', right - left, bottom - top)

    def edit(action):
        click(action)
        wait(lambda: any(g.GetDlgCtrlID(h) == TITLE for h in children(panel)), 'snippet editor')
        return tuple(text(ctrl(n)) for n in (TITLE, GROUP, PATTERN))

    def catalog():
        wait(lambda: any(g.GetDlgCtrlID(h) == QUERY for h in children(panel)), 'back to catalog')

    def rows():
        raw = store.read_bytes().decode('utf-8-sig')
        assert CONTAINER not in raw and LINES not in raw, 'runtime parameters persisted'
        return [line.split('\t') for line in raw.splitlines()]

    def save(title, pattern):
        fill(TITLE, title)
        fill(GROUP, 'Стенд')
        fill(PATTERN, pattern)
        click(SAVE)
        catalog()
        records = rows()
        assert any({title, 'Стенд', pattern}.issubset(row) for row in records), title
        assert any({LOGS, 'Docker', TEMPLATE}.issubset(row) for row in records), 'lost template'
        search(title)

    try:
        if restart:
            # Reuse only the profile created by UploadApp.connect in this fixture.
            manager = owned(app.manager(2))
            wait(lambda: g.SendMessage(owned(g.GetDlgItem(manager, 104)), wc.LB_GETCOUNT, 0, 0) == 1,
                 'saved fixture profile')
            post(g.GetDlgItem(manager, 101), wc.WM_KEYDOWN, wc.VK_RETURN, 1)
            wait(lambda: f.ready.is_set() and not windows(pid, 'VulporynSSH'), 'reconnected fixture PTY', 15)
        else:
            app.connect(f)
        barrier()
        print('PASS disposable SSH PTY ready, exact input barrier', 'restart' if restart else 'initial')
        panel = show()
        if restart:
            search(RENAMED)
            assert edit(EDIT) == (RENAMED, 'Стенд', 'echo revised {container}')
            click(DELETE)
            wait(lambda: windows(pid, '#32770') or not any(RENAMED in row for row in rows()), 'delete or confirm')
            for box in windows(pid, '#32770'):
                assert g.GetWindow(owned(box), wc.GW_OWNER) == panel
                labels = ' '.join(text(h) for h in children(box) if g.GetClassName(h) == 'Static')
                assert 'удал' in labels.casefold() and g.GetDlgItem(box, wc.IDYES), 'unexpected confirmation'
                post(box, wc.WM_COMMAND, wc.IDYES)
                wait(lambda: not g.IsWindow(box), 'delete confirmation still open')
            catalog()
            search(RENAMED, 0)
            records = rows()
            assert not any(CUSTOM in row or RENAMED in row for row in records)
            assert any(LOGS in row for row in records)
            click(CANCEL)
            wait(lambda: not palette(), 'cancel palette')
            barrier()
            print('PASS restart, edit readback and deletion without PTY input')
            return

        preview('docker logs --tail 50 api')
        assert (text(ctrl(FIRST)), text(ctrl(SECOND))) == ('api', '50')
        geometry()
        from ssh_manager_test import capture
        capture(panel, 'commands-catalog')
        assert g.SendMessage(ctrl(LIST), wc.LB_GETCURSEL, 0, 0) == 0
        assert g.SendMessage(ctrl(LIST), wc.LB_GETTOPINDEX, 0, 0) == 0, 'selected first command offscreen'
        post(ctrl(QUERY), wc.WM_KEYDOWN, wc.VK_RETURN, 1)
        post(ctrl(QUERY), wc.WM_KEYUP, wc.VK_RETURN, 1 << 30)
        wait(lambda: palette() and g.IsWindowEnabled(ctrl(INSERT)), 'Enter on query must not submit')
        total = count()
        assert total >= 3
        search('Статус службы')
        search('vp-no-such-title', 0)
        search('Свободное место')
        click(FAVORITES)
        wait(lambda: count() == 0, 'non-favorite still visible')
        click(FAVORITES)
        wait(lambda: count() == 1, 'clear favorites')
        search('', total)
        folder = ctrl(FOLDER)
        docker = g.SendMessage(folder, wc.CB_FINDSTRINGEXACT, -1, 'Docker')
        assert docker >= 0
        for index in (docker, 0):
            assert g.SendMessage(owned(folder), wc.CB_SETCURSEL, index, 0) == index
            post(panel, wc.WM_COMMAND, FOLDER | (wc.CBN_SELCHANGE << 16), folder)
            wait(lambda: 0 < count() < total if index else count() == total, 'folder filter')
        search('docker logs')
        preview('docker logs --tail 50 api')
        print('PASS query by title and command, favorites and folder filters')

        for number, bad, good in ((FIRST, 'bad;name', CONTAINER), (SECOND, 'xyz', LINES)):
            fill(number, bad)
            wait(lambda: not g.IsWindowEnabled(ctrl(INSERT)), f'invalid parameter accepted: {number}')
            fill(number, good)
            wait(lambda: g.IsWindowEnabled(ctrl(INSERT)), f'valid parameter rejected: {number}')
        command = f'docker logs --tail {LINES} {CONTAINER}'
        preview(command)
        post(ctrl(QUERY), wc.WM_KEYDOWN, wc.VK_ESCAPE, 1)
        wait(lambda: not palette(), 'Escape did not dismiss palette')
        barrier()
        print('PASS live preview, invalid input rejection, Esc without transmission')

        panel = show()
        search(LOGS)
        fill(FIRST, CONTAINER)
        fill(SECOND, LINES)
        preview(command)
        assert received == expected, 'sent before Insert'
        click(INSERT)
        wait(lambda: not palette(), 'Insert did not dismiss palette')
        barrier(command.encode('ascii'))
        print('PASS exact insertion once, no CR or LF')

        post(main, wc.WM_COMMAND, LOCK)
        post(main, wc.WM_COMMAND, OPEN)
        post(main, wc.WM_CHAR, ord('!'), 1)
        until = time.monotonic() + .4
        while time.monotonic() < until:
            assert not palette() and received == expected, 'locked palette or input'
            time.sleep(.025)
        post(main, wc.WM_COMMAND, LOCK)
        barrier()
        assert not palette(), 'open replayed on unlock'
        print('PASS locked palette denied, no replay on unlock')

        panel = show()
        edit(ADD)
        save(CUSTOM, 'echo {container}')
        assert edit(EDIT) == (CUSTOM, 'Стенд', 'echo {container}')
        save(RENAMED, 'echo revised {container}')
        assert not any(CUSTOM in row for row in rows()), 'edit appended a duplicate'
        click(CANCEL)
        wait(lambda: not palette(), 'close after edit')
        barrier()
        print('PASS UTF-8 TSV create and update, no saved input values')
    finally:
        if app.p.poll() is None:
            clients = psutil.Process(pid).children(recursive=True)
            try:
                for popup in windows(pid, PANEL):
                    post(popup, wc.WM_CLOSE)
                # Never let the shared closer accept a pending editor prompt.
                if not windows(pid, '#32770') and not windows(pid, PANEL):
                    app.close()
            finally:
                if app.p.poll() is None:
                    app.p.terminate()
                    app.p.wait(5)
                assert not psutil.wait_procs(clients, timeout=5)[1], 'fixture descendants still running'
        wait(lambda: not f.ready.is_set(), 'SSH disconnect')
        print('PASS fixture process and SSH shutdown')
        if sys.exc_info()[0] is None:
            assert received == expected, 'unexpected late PTY input'


def routes(exe, a, b):
    import struct
    from panels_test import command, connect_beside, close_sessions, NEXT_PANE
    from manual_ssh_test import connect, command as ssh_command, text

    with (a.app / 'known_hosts').open('ab') as pins:
        pins.write((b.app / 'known_hosts').read_bytes())
    (a.app / 'keys-v1.bin').write_bytes(struct.pack('<46i', *([0]*45 + [wc.VK_F7])))
    streams = [[], []]
    a.key_input, b.key_input = (entry.append for entry in streams)
    app = UploadApp(exe, a)
    main, pid = app.h, app.p.pid

    def received():
        return [''.join(entry) for entry in streams]

    def show():
        g.PostMessage(main, wc.WM_KEYDOWN, wc.VK_F7, 1)
        g.PostMessage(main, wc.WM_KEYUP, wc.VK_F7, 1 << 30)
        popup = wait(lambda: windows(pid, PANEL), 'remapped palette shortcut')[0]
        wait(lambda: text(popup, PREVIEW) == 'docker logs --tail 50 api', 'default preview')
        return popup

    try:
        app.connect(a)
        connect_beside(app, b)
        popup = show()
        command(main, LOCK)
        wait(lambda: not g.IsWindow(popup), 'lock while palette open')
        g.PostMessage(main, wc.WM_CHAR, ord('!'), 1)
        command(main, LOCK)
        popup = show()
        g.PostMessage(g.GetDlgItem(popup, INSERT), wc.WM_KEYDOWN, wc.VK_RETURN, 1)
        wait(lambda: not g.IsWindow(popup), 'insert via keyboard')
        g.PostMessage(main, wc.WM_KEYDOWN, wc.VK_RETURN, (1 << 30) | 1)
        g.PostMessage(main, wc.WM_KEYUP, wc.VK_RETURN, 1 << 30)
        g.PostMessage(main, wc.WM_CHAR, ord('|'), 1)
        command(main, NEXT_PANE)
        g.PostMessage(main, wc.WM_CHAR, ord('A'), 1)
        wait(lambda: received()[0].endswith('A') and received()[1].endswith('|'), 'split barriers')
        assert received() == ['A', 'docker logs --tail 50 api|'], received()
        print('PASS remap, lock while open, right split only, no Enter repeat or replay')
    finally:
        for popup in windows(pid, PANEL):
            g.SendMessage(popup, wc.WM_CLOSE, 0, 0)
        close_sessions(app, a, b)

    app = UploadApp(exe, a)
    main, pid = app.h, app.p.pid
    try:
        ssh = connect(app, a, ssh_command(a, True))
        popup = show()
        ssh.terminate()
        ssh.wait(5)
        wait(lambda: not a.ready.is_set(), 'manual SSH still connected')
        g.PostMessage(g.GetDlgItem(popup, INSERT), wc.BM_CLICK, 0, 0)
        wait(lambda: g.IsWindow(popup) and 'сеанс' in text(popup, STATUS), 'must refuse local fallback')
        assert received() == ['A', 'docker logs --tail 50 api|']
        print('PASS disconnected manual SSH refused, CMD remains alive')
    finally:
        for popup in windows(pid, PANEL):
            g.SendMessage(popup, wc.WM_CLOSE, 0, 0)
        close_sessions(app, a, b)


if __name__ == '__main__':
    require_private()
    exe = Path(sys.argv[1]).resolve(strict=True)
    scratch = Path.cwd().resolve()
    assert scratch.is_relative_to(upload_fixture.SCRATCH.resolve()) and scratch != upload_fixture.SCRATCH
    with patch.object(upload_fixture, 'SCRATCH', scratch), upload_fixture.fixture() as server:
        exercise(exe, server)
        exercise(exe, server, restart=True)
    assert not server.tmp.exists()
    with patch.object(upload_fixture, 'SCRATCH', scratch), upload_fixture.fixture() as a, upload_fixture.fixture() as b:
        routes(exe, a, b)
    assert not a.tmp.exists() and not b.tmp.exists()
    print('PASS disposable profile and SSH fixture removed')
