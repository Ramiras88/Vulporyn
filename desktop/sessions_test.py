"""Private desktop only: vp_private probe, then vp_private sessions_test [mux|refused|errors]."""
import ctypes as c
from contextlib import contextmanager
import os
from pathlib import Path
import sys
import time

import win32con as wc
import win32gui as g
import win32process as wp

from ssh_manager_test import children, wait, windows
from upload_fixture import fixture
from upload_test import UploadApp
from workspaces_test import Gui, require_private

PANEL = 'VulporynSessions'
OPEN, CREATE = 50016, 50017
(LIST, DETAILS, NOTICE, NAME, COMMAND, COMPACT, DRAWER, REFRESH, NEW, JOIN,
 REVIEW, CONFIRM, END, KILL, BACK, NORMAL, CLOSE) = range(4201, 4218)


class Sessions(UploadApp):
    def owned(self, h):
        assert self.p.poll() is None and h and wp.GetWindowThreadProcessId(h)[1] == self.p.pid
        return h

    def focus(self):
        info = Gui(c.sizeof(Gui))
        assert c.windll.user32.GetGUIThreadInfo(wp.GetWindowThreadProcessId(self.owned(self.h))[0], c.byref(info))
        return info.focus

    def show(self, command=OPEN):
        assert not windows(self.p.pid, PANEL)
        g.PostMessage(self.owned(self.h), wc.WM_COMMAND, command, 0)
        self.panel = wait(lambda: windows(self.p.pid, PANEL), 'no sessions popup')[0]
        assert g.GetWindow(self.panel, wc.GW_OWNER) == self.h
        wait(lambda: g.IsChild(self.panel, self.focus() or 0), 'popup focus')

    def ctrl(self, i):
        return self.owned(g.GetDlgItem(self.owned(self.panel), i))

    def visible(self, i):
        return g.IsWindowVisible(self.ctrl(i))

    def at(self, i):
        wait(lambda: self.visible(i) and self.focus() == self.ctrl(i), f'focus {i}', 15)

    def key(self, i, vk):
        self.at(i)
        g.PostMessage(self.ctrl(i), wc.WM_KEYDOWN, vk, 1)

    def click(self, i):
        assert self.visible(i) and g.IsWindowEnabled(self.ctrl(i)), i
        g.SendMessage(self.ctrl(i), wc.BM_CLICK, 0, 0)

    def read(self, i):
        buf = c.create_unicode_buffer(8192)
        g.SendMessage(self.ctrl(i), wc.WM_GETTEXT, len(buf), c.addressof(buf))
        return buf.value

    def write(self, i, value):
        assert self.visible(i) and g.SendMessage(self.ctrl(i), wc.WM_SETTEXT, 0, value)

    def dismissed(self):
        wait(lambda: not g.IsWindow(self.panel) and g.IsWindowEnabled(self.h), 'popup still open', 15)
        wait(lambda: self.focus() == self.h, 'terminal focus')

    def rows(self, n):
        self.at(LIST)
        assert g.SendMessage(self.ctrl(LIST), wc.LB_GETCOUNT, 0, 0) == n

    def bounds(self):
        x, y = g.ClientToScreen(self.h, (0, 0))
        _, _, width, height = g.GetClientRect(self.h)
        l, t, r, b = g.GetWindowRect(self.panel)
        assert x <= l < r <= x + width and y + 30 <= t < b <= y + height
        for h in children(self.panel):
            a, d, e, f = g.GetWindowRect(h)
            assert l <= a < e <= r and t <= d < f <= b, g.GetDlgCtrlID(h)
        return l - x, x + width - r, r - l


@contextmanager
def running(exe, f):
    a = Sessions(exe, f)
    try:
        yield a
    finally:
        for h in windows(a.p.pid, PANEL):
            g.SendMessage(a.owned(h), wc.WM_CLOSE, 0, 0)
        a.close()


def refused(exe):
    with fixture() as f, running(exe, f) as a:
        a.show()
        a.at(CLOSE)
        assert 'SSH' in a.read(NOTICE) and not a.visible(NEW)
        a.key(CLOSE, wc.VK_ESCAPE)
        a.dismissed()
        a.connect(f)  # This server rejects exec requests (126), not a missing-tmux response.
        a.show()
        a.at(REFRESH)
        assert 'Статус неизвестен' in a.read(NOTICE) and not a.visible(CONFIRM)
        assert not a.visible(NORMAL) and not a.visible(JOIN)
        a.click(CLOSE)
        a.dismissed()
        print('PASS local refusal, denied exec is unknown, no launch')


def mux(exe):
    from mux_fixture import mux_fixture
    with mux_fixture() as f, running(exe, f) as a:
        a.connect(f)
        assert not f.actions and not windows(a.p.pid, PANEL)
        a.show()
        a.rows(2)
        left, right, width = a.bounds()
        assert abs(left - right) <= 1 and not a.visible(DETAILS) and not a.visible(END)
        time.sleep(.65)
        assert f.actions == ['list'], f.actions
        a.click(DRAWER)
        a.rows(2)
        left, right, small = a.bounds()
        assert right < left and small < width and a.visible(END)
        first = a.read(DETAILS)
        assert all(label in first for label in ('Папка', 'Создана', 'Клиентов'))
        a.key(LIST, wc.VK_DOWN)
        wait(lambda: a.read(DETAILS) != first and g.SendMessage(a.ctrl(LIST), wc.LB_GETCURSEL, 0, 0) == 1,
             'arrow selection')
        wait(lambda: a.visible(NOTICE) and 'Ввод общий' in a.read(NOTICE), 'shared input warning')
        a.key(LIST, wc.VK_UP)
        wait(lambda: a.read(DETAILS) == first, 'up selection')
        a.click(REFRESH)
        a.rows(2)
        assert f.actions == ['list', 'list'], f.actions
        a.key(LIST, wc.VK_ESCAPE)
        a.dismissed()
        a.show()
        a.rows(2)
        assert a.visible(END) and a.visible(DETAILS)
        a.click(END)
        a.at(BACK)
        assert a.visible(KILL) and 'клиент' in a.read(DETAILS)
        a.click(BACK)
        a.rows(2)
        assert 'kill' not in f.actions
        a.click(END)
        a.click(KILL)
        a.rows(1)
        assert f.actions.count('kill') == 1
        a.click(COMPACT)
        a.click(NEW)
        a.at(NAME)
        a.write(NAME, 'bad:name')
        a.click(REVIEW)
        assert a.visible(NOTICE) and not a.visible(CONFIRM)
        a.write(NAME, '-invalid')
        a.click(REVIEW)
        assert a.visible(NOTICE) and not a.visible(CONFIRM)
        a.write(NAME, 'logs')
        a.click(REVIEW)
        assert 'занято' in a.read(NOTICE) and 'create' not in f.actions
        a.write(NAME, 'report')
        a.write(COMMAND, 'я' * 2050)
        a.click(REVIEW)
        a.at(COMMAND)
        assert '4096' in a.read(NOTICE) and not a.visible(CONFIRM)
        a.write(COMMAND, 'echo one\r\necho two')
        a.click(REVIEW)
        a.at(COMMAND)
        assert not a.visible(CONFIRM) and 'create' not in f.actions
        command = "printf '%s' 'A & B'  "
        a.write(COMMAND, command)
        a.key(COMMAND, wc.VK_RETURN)
        a.at(BACK)
        a.bounds()
        summary = a.read(DETAILS)
        for value in (f.user, '127.0.0.1', str(f.port), '$HOME', 'report', command):
            assert value in summary, (value, summary)
        assert g.GetWindowLong(a.ctrl(DETAILS), wc.GWL_STYLE) & wc.ES_READONLY
        a.click(BACK)
        a.at(NAME)
        assert a.read(COMMAND) == command and 'create' not in f.actions
        a.click(REVIEW)
        a.click(CONFIRM)
        a.rows(2)
        assert f.actions.count('create') == 1 and not f.joined.is_set()
        assert a.visible(NOTICE) and 'создана' in a.read(NOTICE) and not a.read(COMMAND)
        a.key(LIST, wc.VK_RETURN)
        a.dismissed()
        assert f.joined.wait(12) and f.actions.count('join') == 1 and f.actions.count('create') == 1
        print('PASS A/B, arrows, refresh, Escape, separate kill, exact review, command stays detached, Enter joins')

    with mux_fixture() as f, running(exe, f) as a:
        a.connect(f)
        a.show(CREATE)
        a.at(NAME)
        a.bounds()
        a.write(NAME, 'interactive')
        a.click(REVIEW)
        a.at(BACK)
        assert 'оболочка' in a.read(DETAILS) and 'create' not in f.actions
        a.click(CONFIRM)
        a.dismissed()
        assert f.joined.wait(12) and f.actions.count('create') == f.actions.count('join') == 1
        print('PASS direct creation, interactive auto-attach')


def password(exe):
    from mux_fixture import mux_fixture
    with mux_fixture() as f, running(exe, f) as a:
        a.connect(f, 1)
        assert not f.actions
        a.show()
        a.password(f)
        a.rows(2)
        a.click(JOIN)
        a.dismissed()
        a.password(f)
        assert f.joined.wait(12) and f.actions == ['list', 'join'] and f.ready.is_set()
        print('PASS password via separate dialogs: profile, list, attach')


def manual(exe):
    from manual_ssh_test import connect, command
    from mux_fixture import mux_fixture
    with mux_fixture() as f, running(exe, f) as a:
        origin = connect(a, f, command(f, False))
        assert not f.actions
        a.show()
        a.rows(2)
        a.click(JOIN)
        a.dismissed()
        assert f.joined.wait(12) and f.actions == ['list', 'join']
        dpi = c.windll.user32.GetDpiForWindow(a.h)
        x, y = round(260 * dpi / 96), round(15 * dpi / 96)
        g.SendMessage(a.h, wc.WM_MBUTTONUP, 0, x | (y << 16))
        wait(lambda: not f.joined.is_set(), 'tmux client did not detach')
        assert origin.is_running() and f.ready.is_set() and f.sessions[0] == 'build'
        a.show()
        a.rows(2)
        a.click(JOIN)
        a.dismissed()
        assert f.joined.wait(12) and f.actions == ['list', 'join'] * 2
        assert origin.is_running() and f.ready.is_set()
        print('PASS manual alias: attach, detach, return; original SSH live, no create or kill')


def errors(exe):
    from mux_fixture import mux_fixture
    with mux_fixture() as f, running(exe, f) as a:
        a.connect(f)
        f.mux_status = 43
        a.show(CREATE)
        wait(lambda: a.visible(NORMAL), 'no ordinary SSH alternative', 15)
        assert 'установить tmux' in a.read(NOTICE) and f.actions == ['list']
        assert not a.visible(CONFIRM) and not a.visible(JOIN)
        a.click(NORMAL)
        a.dismissed()
        assert f.actions == ['list'] and f.ready.is_set()
        f.mux_status = 0
        a.show(CREATE)
        a.at(NAME)
        a.write(NAME, 'race')
        a.write(COMMAND, 'echo once')
        a.click(REVIEW)
        a.at(BACK)
        f.mux_status = 44
        a.click(CONFIRM)
        a.at(NAME)
        assert 'не создана' in a.read(NOTICE) and a.read(COMMAND) == 'echo once'
        a.write(NAME, 'second')
        a.click(REVIEW)
        a.at(BACK)
        f.mux_status = 42
        a.click(CONFIRM)
        a.at(REFRESH)
        assert 'Статус неизвестен' in a.read(NOTICE) and not a.visible(CONFIRM)
        f.mux_status = 0
        a.click(REFRESH)
        a.rows(2)
        assert f.actions == ['list', 'list', 'create', 'create', 'list'], f.actions
        assert not f.joined.is_set()
        a.click(DRAWER)
        a.click(END)
        a.at(BACK)
        f.mux_status = 45
        a.click(KILL)
        a.at(REFRESH)
        assert 'не подтверждено' in a.read(NOTICE) and not a.visible(KILL)
        assert f.actions.count('kill') == 1 and len(f.sessions) == 2
        # A receipt followed by a malformed list is a committed create, not a retry.
        f.mux_status = 0
        a.click(REFRESH)
        a.rows(2)
        a.click(NEW)
        a.write(NAME, 'receipt')
        a.write(COMMAND, 'echo receipt')
        a.click(REVIEW)
        a.at(BACK)
        f.sessions[0] = 'invalid\trow'
        a.click(CONFIRM)
        a.at(REFRESH)
        assert 'создана' in a.read(NOTICE) and 'недоступен' in a.read(NOTICE)
        f.sessions[0] = 'build'
        a.click(REFRESH)
        a.rows(3)
        assert f.actions[-2:] == ['create', 'list'] and not f.joined.is_set()
        a.click(CLOSE)
        a.dismissed()
        print('PASS missing tmux, ordinary SSH, rejected create, unknown outcome, no replay')


if __name__ == '__main__':
    require_private()
    assert Path(os.environ['ST']).resolve(strict=True).is_relative_to(Path('D:/AI/Hermes/cache/scratch').resolve())
    binary = Path(sys.argv[1]).resolve(strict=True)
    assert binary.drive.upper() == 'D:' and binary.name.lower() == 'vulporyn.exe'
    cases = {'mux': mux, 'refused': refused, 'errors': errors, 'manual': manual, 'password': password}
    for case in sys.argv[2:] or cases:
        cases[case](binary)
