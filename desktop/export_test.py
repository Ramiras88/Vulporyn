"""Private Win32 runner only: probe, then export_test with the resolver diagnostic.

The only Explorer stand-in is a Python-owned STATIC window. SysListView32 must
send LVN_BEGINDRAG itself: WM_NOTIFY carries a pointer and cannot be posted
across processes. Never fall back to physical input or a download command.
"""
import ctypes as C
import hashlib
import os
from pathlib import Path
import subprocess
import sys

import psutil

from panels_test import FILES, UploadApp, command, fixture, g, listing, navigate, text, tree, wc, windows
from ssh_manager_test import children
from upload_test import win32api
from workspaces_test import Gui, require_private, wait, wp

TITLE = 'VulporynFixtureDrop'
EXPORT = 'VULPORYN_TEST_EXPORT'
FOLDER, GAP, FILE = 'Пакет файлов', 'a-skip.txt', 'b selected.bin'


class ExportApp(UploadApp):
    def __init__(self, exe, server, dest):
        # Keep the diagnostic resolver's destination out of the Python environment.
        env = os.environ.copy()
        for name in ('VULPORYN_TEST_DIR', 'USERPROFILE', 'HOME', 'APPDATA', 'LOCALAPPDATA',
                     'TEMP', 'TMP', 'TMPDIR'):
            env[name] = str(server.app)
        env.pop('SSH_AUTH_SOCK', None)
        env[EXPORT] = str(dest)
        self.p = subprocess.Popen([str(exe), '--cmd'], env=env, cwd=server.app,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            self.h, = wait(lambda: windows(self.p.pid, 'VulporynWindow'), 'diagnostic terminal')
        except BaseException:
            self.close()
            raise

    def close(self):
        # App.close() generically answers Yes: never use it on a pending export.
        if self.p.poll() is None:
            clients = psutil.Process(self.p.pid).children(recursive=True)
            self.p.terminate()
            self.p.wait(5)
            _, live = psutil.wait_procs(clients, timeout=5)
            assert not live, 'diagnostic descendants still running'


def gui(hwnd):
    info = Gui(C.sizeof(Gui))
    assert C.windll.user32.GetGUIThreadInfo(wp.GetWindowThreadProcessId(hwnd)[0], C.byref(info))
    return info


def point(x, y):
    assert -32768 <= x <= 32767 and -32768 <= y <= 32767
    return (x & 0xffff) | ((y & 0xffff) << 16)


def target_at(x, y):
    assert not g.FindWindow('STATIC', TITLE), 'fixture title already in use'
    # SS_NOTIFY makes an otherwise transparent static participate in hit testing.
    hwnd = g.CreateWindowEx(wc.WS_EX_NOACTIVATE | wc.WS_EX_TOOLWINDOW, 'STATIC', TITLE,
                            wc.WS_POPUP | wc.WS_BORDER | wc.SS_NOTIFY,
                            x, y, 150, 100, 0, 0, win32api.GetModuleHandle(None), None)
    try:
        g.ShowWindow(hwnd, wc.SW_SHOWNOACTIVATE)
        g.PumpWaitingMessages()
        assert wp.GetWindowThreadProcessId(hwnd)[1] == os.getpid()
        assert g.IsWindowVisible(hwnd) and g.FindWindow('STATIC', TITLE) == hwnd
        assert g.GetWindowText(hwnd) == TITLE and g.GetClassName(hwnd).upper() == 'STATIC'
        assert g.WindowFromPoint((x + 75, y + 50)) == hwnd, 'fixture is not hit-testable'
        return hwnd
    except BaseException:
        g.DestroyWindow(hwnd)
        raise


def marks(view):
    return [i for i in range(3) if g.SendMessage(view, 0x102C, i, 2)]  # LVM_GETITEMSTATE


def select_rows(panel, view):
    wait(lambda: gui(panel).focus == view, 'list focus before Insert')
    assert not marks(view)
    # Directory first; mark it and the last file, leaving focus in the gap.
    for key, focus, selected in ((wc.VK_INSERT, 1, [0]), (wc.VK_DOWN, 2, [0]),
                                 (wc.VK_INSERT, 2, [0, 2]), (wc.VK_UP, 1, [0, 2])):
        g.PostMessage(view, wc.WM_KEYDOWN, key, 1)
        wait(lambda: marks(view) == selected and g.SendMessage(view, 0x100C, -1, 1) == focus,
             f'expected marks {selected}, focus {focus}')


def drag(app, panel, view, target, screen):
    pid = app.p.pid
    assert app.p.poll() is None and not windows(pid, '#32770')
    assert wp.GetWindowThreadProcessId(panel)[1] == wp.GetWindowThreadProcessId(view)[1] == pid
    assert g.GetDlgItem(panel, 402) == view and g.IsWindowEnabled(view) and marks(view) == [0, 2]
    assert g.WindowFromPoint(screen) == target and not gui(panel).rest[0]
    g.SendMessage(view, 0x1013, 0, 0)  # LVM_ENSUREVISIBLE: start on marked row zero
    assert g.SendMessage(view, 0x1027, 0, 0) == 0  # LVM_GETTOPINDEX
    assert g.WindowFromPoint(g.ClientToScreen(view, (32, 12))) == view
    # Queue the threshold crossing with the down event: the native list can
    # run a nested drag-detection loop inside its button-down handler.
    g.PostMessage(view, wc.WM_LBUTTONDOWN, wc.MK_LBUTTON, point(32, 12))
    g.PostMessage(view, wc.WM_MOUSEMOVE, wc.MK_LBUTTON, point(112, 12))
    wait(lambda: gui(panel).rest[0] == panel, 'no LVN_BEGINDRAG: panel never took capture', 3)
    assert marks(view) == [0, 2]
    lp = point(*g.ScreenToClient(panel, screen))
    assert g.WindowFromPoint(screen) == target, 'fixture obscured before hover'
    g.PostMessage(panel, wc.WM_MOUSEMOVE, wc.MK_LBUTTON, lp)

    static_class = g.GetClassName(g.GetDlgItem(panel, 414))

    def hovering():
        g.PumpWaitingMessages()
        return any(g.GetWindow(w, wc.GW_OWNER) == panel and
                   g.GetWindowText(w).strip() == 'Проводник · копировать на ПК: 2'
                   for w in windows(pid, static_class))

    wait(hovering, 'native two-object Explorer hover missing')
    assert gui(panel).rest[0] == panel and not windows(pid, '#32770')
    assert g.WindowFromPoint(screen) == target, 'fixture obscured before drop'
    g.PostMessage(panel, wc.WM_LBUTTONUP, 0, lp)

    def confirmation():
        g.PumpWaitingMessages()  # service the fixture HWND during resolver calls
        assert app.p.poll() is None, 'diagnostic exited on drop'
        return windows(pid, '#32770')

    box, = wait(confirmation, 'no review after release over fixture')
    assert not gui(panel).rest[0] and g.GetWindow(box, wc.GW_OWNER) == panel
    return box


def check_message(message, label, dest):
    lines = message.splitlines()
    assert lines and lines[0].endswith('Объектов: 2') and GAP not in message, lines
    assert lines[2:8] == [f'Из: {label}', '/source', f'В: {dest}', '', FOLDER, FILE], lines


def review(box, label, dest):
    buttons = {g.GetDlgCtrlID(w) for w in children(box) if g.GetClassName(w).lower() == 'button'}
    assert buttons == {wc.IDYES, wc.IDNO}, buttons
    default = g.SendMessage(box, wc.DM_GETDEFID, 0, 0)
    assert default == (wc.DC_HASDEFID << 16) | wc.IDNO, 'default not No'
    check_message(text(box, 65535), label, dest)


def exercise(exe, server):
    src = server.root / 'source'
    nested = src / FOLDER / 'nested'
    (nested / 'empty').mkdir(parents=True)
    (nested / 'данные.bin').write_bytes(bytes(range(256)) * 1025 + b'!')
    (src / FOLDER / 'zero').touch()
    (src / GAP).write_bytes(b'unmarked')
    (src / FILE).write_bytes(b'\x00\xffselected\r\n')
    original = tree(server.root)
    expected = tree(src)
    del expected[GAP]
    dest = server.tmp / 'Local export'
    dest.mkdir()
    reads = []
    server.interrupt_read = lambda channel, offset, size: reads.append(offset)  # observe, never interrupt
    app = ExportApp(exe, server, dest)
    target = None
    try:
        app.connect(server)
        width = win32api.GetSystemMetrics(wc.SM_CXSCREEN)
        height = win32api.GetSystemMetrics(wc.SM_CYSCREEN)
        g.SetWindowPos(app.h, 0, 0, 0, width - 190, height - 48, wc.SWP_NOACTIVATE | wc.SWP_NOZORDER)
        command(app.h, FILES)
        panel, = wait(lambda: windows(app.p.pid, 'VulporynFiles'), 'source panel')
        assert g.GetWindow(panel, wc.GW_OWNER) == app.h
        listing(panel, '/', 2)
        view = navigate(panel, '/source', 3)
        label = text(panel, 414)
        assert label == f'{server.user}@127.0.0.1:{server.port}', label
        select_rows(panel, view)
        lookups = server.lookups.copy()
        assert lookups
        x, y = width - 170, 60
        assert all(g.GetWindowRect(w)[2] <= x for w in (app.h, panel)), 'no free target strip'

        def pristine():
            assert server.ready.is_set() and not reads and server.lookups == lookups, 'premature SFTP activity'
            assert not server.written and tree(server.root) == original, 'remote source changed'
            assert dest.is_dir() and not list(dest.iterdir()), 'unexpected local write'

        def idle():
            g.PumpWaitingMessages()
            assert app.p.poll() is None and not windows(app.p.pid, '#32770'), 'unexpected dialog or exit'
            return g.IsWindowEnabled(panel) and g.IsWindowEnabled(view) and not g.IsWindowEnabled(g.GetDlgItem(panel, 409))

        for action in ('decline', 'stale', 'accept'):
            target = target_at(x, y)
            box = drag(app, panel, view, target, (x + 75, y + 50))
            review(box, label, dest)
            pristine()
            if action == 'stale':
                g.DestroyWindow(target)
                assert not g.IsWindow(target)
                target = None
            assert windows(app.p.pid, '#32770') == [box]
            command(box, wc.IDNO if action == 'decline' else wc.IDYES)
            wait(lambda: not g.IsWindow(box), 'review did not close')
            if action == 'accept':
                wait(lambda: idle() and reads and (dest / FILE).is_file(), 'export did not complete', 20)
                assert tree(dest) == expected, 'wrong paths, bytes, empty directories or leftover stages'
                assert not server.written and tree(server.root) == original and server.ready.is_set()
                print('PASS: confirmed native drag, exact selected tree, unchanged remote bytes')
            else:
                result = 'Копирование отменено' if action == 'decline' else 'Источник или папка изменились'
                wait(lambda: idle() and result in text(panel, 408), 'no refusal status after ' + action)
                pristine()
                print('PASS:', action, 'default No, exact review, no new lookups, reads or output')
            if target:
                g.DestroyWindow(target)
                target = None
    finally:
        if target and g.IsWindow(target):
            g.DestroyWindow(target)
        app.close()
        wait(lambda: not server.ready.is_set(), 'loopback SSH disconnect')


if __name__ == '__main__':
    require_private()
    exe = Path(sys.argv[1]).resolve(strict=True)
    assert exe.drive.upper() in ('D:', 'F:') and exe.name.lower() == 'vulporyn.exe'
    assert EXPORT not in os.environ, 'resolver variable must be child-only'
    binary = exe.read_bytes()
    for marker in (TITLE, EXPORT):
        assert marker.encode('utf-16le') in binary or marker.encode('ascii') in binary, 'resolver diagnostic required'
    print('private resolver diagnostic sha256', hashlib.sha256(binary).hexdigest())
    with fixture() as server:
        exercise(exe, server)
    assert not server.tmp.exists(), 'fixture cleanup incomplete'
