"""Windows loopback integration. From desktop, run with the upload_test.py dependencies:
    python -B panels_test.py ../releases/0.0.17/vulporyn.exe Panels.test_insert_marks  # RED
    python -B panels_test.py target/framefix/release/vulporyn.exe  # candidate
Only message the disposable app's HWNDs; no global hotkeys or system clipboard.
"""
from pathlib import Path
import sys
import unittest

import psutil

from manual_ssh_test import text
from ssh_manager_test import capture
from upload_test import UploadApp, children, fixture, g, tree, wait, wc, windows

SIDE_BY_SIDE, STACKED, NEXT_PANE, BESIDE, FILES = 202, 203, 204, 209, 213
COPY, PASTE = 430, 431
SOURCE, TARGET = '/source', '/target'


def command(hwnd, action):
    g.PostMessage(hwnd, wc.WM_COMMAND, action, 0)


def connect_beside(app, server):
    # Open via Beside, not app.manager(): the latter would create another tab.
    command(app.h, BESIDE)
    manager = wait(lambda: windows(app.p.pid, 'VulporynSSH'), 'split manager')[0]
    wait(lambda: any(g.GetDlgCtrlID(w) == 101 for w in children(manager)), 'manager ready')
    g.SendMessage(manager, wc.WM_COMMAND, 102, 0)
    auth = g.GetDlgItem(manager, 204)
    g.SendMessage(auth, wc.CB_SETCURSEL, 2, 0)
    g.SendMessage(manager, wc.WM_COMMAND, (wc.CBN_SELCHANGE << 16) | 204, auth)
    name = 'Panel destination'
    for control, value in [(201, name), (202, f'{server.user}@127.0.0.1:{server.port}'),
                           (203, 'Local'), (205, server.key)]:
        g.SendMessage(g.GetDlgItem(manager, control), wc.WM_SETTEXT, 0, value)
    g.SendMessage(manager, wc.WM_COMMAND, 208, 0)
    search = g.GetDlgItem(manager, 101)
    g.SendMessage(search, wc.WM_SETTEXT, 0, name)
    wait(lambda: g.SendMessage(g.GetDlgItem(manager, 104), wc.LB_GETCOUNT, 0, 0) == 1,
         'unique second profile')
    g.PostMessage(search, wc.WM_KEYDOWN, wc.VK_RETURN, 1)
    wait(lambda: server.ready.is_set() and not windows(app.p.pid, 'VulporynSSH'),
         'second SSH PTY', 15)


def terminal(app, active, inactive):
    active.typed.clear()
    inactive.typed.clear()
    for char in 'test-input\r':
        g.PostMessage(app.h, wc.WM_CHAR, ord(char), 0)
    wait(active.typed.is_set, 'input not received by active SSH pane')
    assert inactive.ready.is_set() and not inactive.typed.is_set(), 'input leaked or peer closed'


def listing(panel, path, count):
    view = g.GetDlgItem(panel, 402)
    assert g.GetClassName(view) == 'SysListView32' and g.IsWindowVisible(view)
    wait(lambda: g.IsWindowEnabled(view) and text(panel, 401) == path
         and g.SendMessage(view, 0x1004, 0, 0) == count,
         f'expected {count} entries in {path}', 12)
    return view


def navigate(panel, path, count):
    edit = g.GetDlgItem(panel, 401)
    assert g.GetClassName(edit).lower() == 'edit'
    g.SendMessage(edit, wc.WM_SETTEXT, 0, path)
    g.PostMessage(edit, wc.WM_KEYDOWN, wc.VK_RETURN, 1)
    return listing(panel, path, count)


def owned_windows(owner):
    found=[]
    g.EnumWindows(lambda w,_:found.append(w) if g.GetWindow(w,4)==owner else None,None)
    return found

def exercise(exe, axis, a, b):
    folder = a.root / SOURCE[1:] / 'Пакет файлов'
    (folder / 'nested' / 'empty').mkdir(parents=True)
    (folder / 'nested' / 'данные.bin').write_bytes(bytes(range(256)) * 4097 + b'!')
    (folder / '.hidden').write_bytes(b'')
    (folder / 'note.txt').write_bytes(b'keep original\r\n')
    # Distinct listing sizes before/after navigation, including the refreshed destination.
    for i in range(3):
        (b.target / f'keep{i}').write_bytes(b'unchanged')
    original, untouched = tree(a.root), tree(b.root)
    expected = untouched.copy()
    expected.update({'target/' + name: value for name, value in tree(folder.parent).items()})
    with (a.app / 'known_hosts').open('ab') as pins:
        pins.write((b.app / 'known_hosts').read_bytes())
    app = UploadApp(exe, a)

    def panels():
        return set(windows(app.p.pid, 'VulporynFiles'))

    def open_panel(peer=None):
        before = {peer} if peer else set()
        assert panels() == before
        command(app.h, FILES)
        panel = wait(lambda: panels() - before, 'missing new VulporynFiles window').pop()
        assert panels() == before | {panel}, 'opening Files replaced the other SSH pane window'
        return panel

    def close_panel(panel, peer):
        g.PostMessage(panel, wc.WM_CLOSE, 0, 0)
        wait(lambda: panels() == {peer}, 'closing one browser must leave the other visible')

    def pristine():
        assert not a.written and tree(a.root) == original, 'source modified'
        assert not b.written and tree(b.root) == untouched, 'destination changed without consent'

    try:
        app.connect(a)
        connect_beside(app, b)
        command(app.h, axis)
        command(app.h, NEXT_PANE)
        terminal(app, a, b)
        source = open_panel()
        listing(source, '/', 2)
        view = navigate(source, SOURCE, 1)
        assert a.lookups and not b.lookups, 'wrong SFTP session opened'
        command(app.h, NEXT_PANE)
        terminal(app, b, a)
        dest = open_panel(source)
        listing(dest, '/', 1)
        navigate(dest, TARGET, 3)
        assert b.lookups and panels() == {source, dest}
        listing(source, SOURCE, 1)

        for answer in (wc.IDNO, wc.IDYES):
            # The only row is the recursive folder, independent of locale/sort order.
            g.PostMessage(view, wc.WM_KEYDOWN, wc.VK_HOME, 1)
            wait(lambda: g.SendMessage(view, 0x100C, -1, 2) == 0, 'source selection')
            assert not windows(app.p.pid, '#32770')
            command(source, COPY)
            command(dest, PASTE)
            box = wait(lambda: windows(app.p.pid, '#32770'), 'missing paste confirmation')[0]
            assert {wc.IDYES, wc.IDNO} <= {g.GetDlgCtrlID(w) for w in children(box)}, 'not Yes/No'
            pristine()
            command(box, answer)
            wait(lambda: not g.IsWindow(box), 'confirmation still open')
            if answer == wc.IDNO:
                listing(dest, TARGET, 3)
                pristine()

        listing(dest, TARGET, 4)
        assert any(g.GetClassName(w)=='VulporynTransfers' for w in owned_windows(app.h)), 'SFTP relay not registered in transfer center'
        assert b.written and tree(b.root) == expected, 'recursive destination bytes or paths differ'
        assert not a.written and tree(a.root) == original, 'copy changed original'
        close_panel(dest, source)
        dest = open_panel(source)
        listing(dest, TARGET, 4)
        terminal(app, b, a)
        command(app.h, NEXT_PANE)
        close_panel(source, dest)
        source = open_panel(dest)
        listing(source, SOURCE, 1)
        listing(dest, TARGET, 4)
        terminal(app, a, b)
        # Test reverse direction too. 'keep0' sorts first among regular files.
        view=listing(dest,TARGET,4)
        g.PostMessage(view,wc.WM_KEYDOWN,wc.VK_HOME,1)
        g.PostMessage(view,wc.WM_KEYDOWN,wc.VK_DOWN,1)
        wait(lambda:g.SendMessage(view,0x100C,-1,2)==1,'select reverse file')
        ra,rb=g.GetWindowRect(source),g.GetWindowRect(dest)
        assert ra[2]<=rb[0]+1 if axis==SIDE_BY_SIDE else ra[3]<=rb[1]+1,(ra,rb)
        assert ra[1]==g.ClientToScreen(app.h,(0,30))[1],ra
        im=capture(app.h,'panels-terminal')
        for panel in [source,dest]:
            pos=g.ScreenToClient(app.h,g.ClientToScreen(panel,(0,0)))
            im.paste(capture(panel,'panels-list'),pos)
        im.save('target/panels-'+str(axis)+'.png')
        command(dest,COPY);command(source,PASTE)
        ask=wait(lambda:windows(app.p.pid,'#32770'),'reverse approval')[0]
        command(ask,wc.IDYES);listing(source,SOURCE,2)
        assert (folder.parent/'keep0').read_bytes()==b'unchanged' and tree(b.root)==expected
        print('PASS: independent top panels, both directions, restored folders, original bytes, axis',axis)
    finally:
        close_sessions(app, a, b)


def close_sessions(app, a, b):
    clients = psutil.Process(app.p.pid).children(recursive=True) if app.p.poll() is None else []
    # Never let App.close's generic Yes reply approve a pending paste on failure.
    for box in windows(app.p.pid, '#32770'):
        command(box, wc.IDNO)
    for panel in windows(app.p.pid, 'VulporynFiles'):
        g.PostMessage(panel, wc.WM_CLOSE, 0, 0)
    app.close()
    app.p.wait(5)
    _, live = psutil.wait_procs(clients, timeout=5)
    assert not live, live
    wait(lambda: not a.ready.is_set() and not b.ready.is_set(), 'SSH release')


def insert_marks(exe, a, b):
    folder = a.root / SOURCE[1:]
    folder.mkdir()
    files = {'a.bin': bytes(range(256)) * 257, 'b.skip': b'skip me', 'c.txt': b'last\r\n'}
    for name, data in files.items():
        (folder / name).write_bytes(data)
    original, untouched = tree(a.root), tree(b.root)
    with (a.app / 'known_hosts').open('ab') as pins:
        pins.write((b.app / 'known_hosts').read_bytes())
    received = []
    a.key_input = b.key_input = received.append
    app = UploadApp(exe, a)
    try:
        app.connect(a)
        g.PostMessage(app.h, wc.WM_KEYDOWN, wc.VK_INSERT, 1)
        wait(lambda: ''.join(received) == '\x1b[2~', 'terminal Insert')
        received.clear()
        connect_beside(app, b)
        command(app.h, NEXT_PANE)
        command(app.h, FILES)
        src = wait(lambda: windows(app.p.pid, 'VulporynFiles'), 'source panel')[0]
        listing(src, '/', 2)
        view = navigate(src, SOURCE, 3)

        def state():
            # LVM_GETITEMSTATE: focus and selection are independent bits.
            rows = [g.SendMessage(view, 0x102C, i, 3) for i in range(3)]
            return ([i for i, s in enumerate(rows) if s & 1],
                    [i for i, s in enumerate(rows) if s & 2])

        def press(key, focus, marks):
            g.PostMessage(view, wc.WM_KEYDOWN, key, 1)
            wait(lambda: state() == ([focus], marks), f'VK {key}: focus {focus}, marks {marks}', 2)

        assert state() == ([], []), state()
        press(wc.VK_INSERT, 1, [0])
        press(wc.VK_INSERT, 2, [0, 1])
        press(wc.VK_UP, 1, [0, 1])
        press(wc.VK_INSERT, 2, [0])  # unmark the middle file
        press(wc.VK_INSERT, 2, [0, 2])
        press(wc.VK_INSERT, 2, [0])  # at the bottom, toggle without wrapping
        press(wc.VK_INSERT, 2, [0, 2])
        press(wc.VK_UP, 1, [0, 2])
        press(wc.VK_DOWN, 2, [0, 2])
        press(wc.VK_UP, 1, [0, 2])  # focused gap must not be copied
        command(src, COPY)
        command(app.h, NEXT_PANE)
        command(app.h, FILES)
        dst = wait(lambda: set(windows(app.p.pid, 'VulporynFiles')) - {src}, 'target panel').pop()
        listing(dst, '/', 1)
        navigate(dst, TARGET, 0)
        command(dst, PASTE)
        box, = wait(lambda: windows(app.p.pid, '#32770'), 'one paste confirmation')
        assert 'Копировать: 2\n' in text(box, 65535).replace('\r', ''), 'wrong batch size'
        assert not b.written and tree(b.root) == untouched
        command(box, wc.IDYES)
        listing(dst, TARGET, 2)
        assert not windows(app.p.pid, '#32770')
        expected = {name: files[name] for name in ('a.bin', 'c.txt')}
        assert {p.name: p.read_bytes() for p in b.target.iterdir()} == expected
        assert b.written == sum(map(len, expected.values())) and not (b.target / 'b.skip').exists()
        assert not a.written and tree(a.root) == original and not received
        print('PASS: Insert, arrows, last row, focused gap excluded, one confirmation, bytes', b.written)
    finally:
        close_sessions(app, a, b)


class Panels(unittest.TestCase):
    def test_insert_marks(self):
        with fixture() as a, fixture() as b:
            insert_marks(EXE, a, b)

    def test_independent_sessions(self):
        for axis in (SIDE_BY_SIDE, STACKED):
            with self.subTest(axis=axis), fixture() as a, fixture() as b:
                exercise(EXE, axis, a, b)


if __name__ == '__main__':
    EXE = Path(sys.argv.pop(1)).resolve(strict=True)
    unittest.main(verbosity=2)
