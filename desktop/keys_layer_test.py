"""Private Win32 runner only: keys_layer_test, disposable loopback SFTP."""
import ctypes as C
import hashlib
from pathlib import Path
import sys
import time

from upload_test import UploadApp, fixture, g, wait, wc, windows
from workspaces_test import Gui, require_private, wp


def focus(h):
    info = Gui(C.sizeof(Gui))
    assert C.windll.user32.GetGUIThreadInfo(wp.GetWindowThreadProcessId(h)[0], C.byref(info))
    return info.active, info.focus


def run(exe, server):
    app = UploadApp(exe, server)
    owner, pid = app.h, app.p.pid
    try:
        app.connect(server)
        g.PostMessage(owner, wc.WM_COMMAND, 213, 0)
        pane = wait(lambda: windows(pid, 'VulporynFiles'), 'SFTP')[0]
        assert g.GetWindow(pane, wc.GW_OWNER) == owner
        view = g.GetDlgItem(pane, 402)
        wait(lambda: g.IsWindowEnabled(view) and g.SendMessage(view, 0x1004, 0, 0) == 1
             and focus(owner) == (pane, view), 'loaded SFTP list with focus', 12)
        left, top, right, bottom = g.GetWindowRect(view)
        g.PostMessage(owner, wc.WM_COMMAND, 310, 0)
        popup = wait(lambda: windows(pid, 'VulporynKeys'), 'settings')[0]
        assert g.GetWindow(popup, wc.GW_OWNER) == owner
        x, y, r, b = g.GetWindowRect(popup)
        unit = (r - x) // 16
        point = ((max(left, x) + min(right, r)) // 2, max(top, y + 2 * unit) + 4)
        assert max(left, x) < point[0] < min(right, r) and point[1] < min(bottom, b - 2 * unit), 'no row overlap'

        def check(label):
            hit = g.WindowFromPoint(point)
            assert wp.GetWindowThreadProcessId(hit)[1] == pid
            order = []
            g.EnumWindows(lambda h, _: order.append(h) if h in (popup, pane, owner) else None, None)
            print(label, 'overlap', point, 'hit', g.GetClassName(hit), 'z', [g.GetClassName(h) for h in order],
                  'focus', focus(owner), 'popup', popup, 'pane enabled/visible', g.IsWindowEnabled(pane), g.IsWindowVisible(pane))
            assert order.index(popup) < order.index(pane), 'SFTP above settings in Z order'
            return hit

        assert check('initial') == popup
        # Reproduce a sibling raised over the popup even without stealing focus.
        g.SetWindowPos(pane, wc.HWND_TOP, 0, 0, 0, 0, wc.SWP_NOMOVE | wc.SWP_NOSIZE | wc.SWP_NOACTIVATE)
        assert check('raised pane') == popup, 'SFTP covers the hotkey row'
        g.SendMessage(owner, wc.WM_APP + 79, 0, 0)  # files_sync after relayout
        assert check('relayout') == popup
        assert focus(owner) == (popup, popup)
        assert not g.IsWindowEnabled(owner) and not g.IsWindowEnabled(pane) and not g.IsWindowVisible(pane)
        assert not g.GetWindowLong(popup, wc.GWL_EXSTYLE) & wc.WS_EX_TOPMOST
        g.SendMessageTimeout(owner, wc.WM_CLOSE, 0, 0, wc.SMTO_ABORTIFHUNG, 2000)
        assert focus(owner) == (popup, popup) and not windows(pid, '#32770')
        hit = g.WindowFromPoint(point)
        assert hit == popup
        cx, cy = g.ScreenToClient(hit, point)
        g.SendMessage(hit, wc.WM_LBUTTONDOWN, wc.MK_LBUTTON, cx | cy << 16)
        g.SendMessage(hit, wc.WM_LBUTTONUP, 0, cx | cy << 16)
        # First Escape cancels recording only if the row received the click.
        g.PostMessage(popup, wc.WM_KEYDOWN, wc.VK_ESCAPE, 1)
        time.sleep(.2)
        assert g.IsWindow(popup) and focus(owner) == (popup, popup), 'row click missed'
        g.PostMessage(popup, wc.WM_KEYDOWN, wc.VK_ESCAPE, 1)
        wait(lambda: not g.IsWindow(popup), 'Escape did not dismiss settings')
        wait(lambda: g.IsWindowEnabled(owner) and g.IsWindowEnabled(pane) and g.IsWindowVisible(view)
             and focus(owner) == (owner, owner), 'restore owner and same SFTP panel')
        assert g.WindowFromPoint(point) == view and not windows(pid, '#32770')
        assert g.SendMessage(view, 0x1004, 0, 0) == 1 and not server.written
        print('settings hit, focus, owner guard and same SFTP list restored OK')
    finally:
        for h in windows(pid, 'VulporynKeys'):
            g.PostMessage(h, wc.WM_CLOSE, 0, 0)
            wait(lambda: not g.IsWindow(h), 'dismiss settings')
        app.close()


if __name__ == '__main__':
    require_private()
    exe = Path(sys.argv[1]).resolve(strict=True)
    print('sha256', hashlib.sha256(exe.read_bytes()).hexdigest())
    with fixture() as server:
        run(exe, server)
