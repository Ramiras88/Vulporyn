"""Private desktop only: vp_private workspaces_test (after vp_private probe)."""
import ctypes as c
from ctypes import wintypes as wt
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import psutil
import win32con as wc
import win32gui as g
import win32process as wp


PANEL = 'VulporynWorkspaces'
OPEN = 50015
LIST, PREVIEW, COMPACT, WIDE, NEW, NAME, SAVE, ADD, DELETE, BACK, CONFIRM, CLOSE, NOTICE = range(4101, 4114)
u = c.windll.user32


class Gui(c.Structure):
    _fields_ = [('size', wt.DWORD), ('flags', wt.DWORD), ('active', wt.HWND),
                ('focus', wt.HWND), ('rest', wt.HWND * 4), ('rect', wt.RECT)]


def require_private():
    if not __debug__:
        raise RuntimeError('Assertions required')
    u.GetThreadDesktop.restype = u.OpenInputDesktop.restype = wt.HANDLE
    def name(handle):
        value = c.create_unicode_buffer(256)
        size = wt.DWORD()
        assert handle and u.GetUserObjectInformationW(wt.HANDLE(handle), 2, value, c.sizeof(value), c.byref(size))
        return value.value
    current = name(u.GetThreadDesktop(c.windll.kernel32.GetCurrentThreadId()))
    live = u.OpenInputDesktop(0, False, 1)
    try:
        assert current.startswith('VP_lab_') and name(live) != current, 'private_win32.py required'
    finally:
        if live:
            u.CloseDesktop(wt.HANDLE(live))
    assert u.SetThreadDpiAwarenessContext(c.c_void_p(-4))  # physical window coordinates


def wait(fn, why, timeout=6):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = fn()
        if result:
            return result
        time.sleep(.035)
    raise AssertionError(why)


def exercise(exe, folder, f=None):
    env = os.environ.copy()
    for key in ('APPDATA', 'LOCALAPPDATA', 'VULPORYN_TEST_DIR', 'HOME', 'USERPROFILE', 'TMP', 'TEMP', 'TMPDIR'):
        env[key] = folder
    p = subprocess.Popen([str(exe), '--cmd'], env=env, cwd=folder, creationflags=subprocess.CREATE_NO_WINDOW)
    app = psutil.Process(p.pid)
    children = []
    def owned(h):
        assert p.poll() is None and h and wp.GetWindowThreadProcessId(h)[1] == p.pid, 'foreign or stale HWND'
        return h
    def window(cls, owner=None):
        assert p.poll() is None, ('early exit', p.returncode)
        found = []
        def collect(h, _):
            if (wp.GetWindowThreadProcessId(h)[1] == p.pid and g.GetClassName(h) == cls
                    and g.IsWindowVisible(h) and (not owner or g.GetWindow(h, wc.GW_OWNER) == owner)):
                found.append(h)
        c.windll.kernel32.SetLastError(0)
        try:
            g.EnumWindows(collect, None)
        except g.error as e:
            if e.winerror != 18 or found:
                raise
        assert len(found) <= 1, ('duplicate window', cls)
        return found[0] if found else None
    def shells():
        live = set()
        for child in app.children(recursive=True):
            try:
                if child.name().lower() == 'cmd.exe':
                    live.add(child.pid)
            except psutil.NoSuchProcess:
                # A shell can exit between enumeration and name lookup during close.
                continue
        return live
    def focus():
        info = Gui(c.sizeof(Gui))
        assert u.GetGUIThreadInfo(wp.GetWindowThreadProcessId(owned(main))[0], c.byref(info))
        return info.focus
    def send(h, msg, w=0, l=0):
        result = c.c_ssize_t()
        assert u.SendMessageTimeoutW(wt.HWND(owned(h)), msg, wt.WPARAM(w), wt.LPARAM(l),
                                     0x22, 3000, c.byref(result)), ('timeout', msg)
        return result.value
    def text(h):
        buf = c.create_unicode_buffer(4096)
        send(h, wc.WM_GETTEXT, len(buf), c.addressof(buf))
        return buf.value
    def key(h, vk):
        assert focus() == h, ('key target', h, focus())
        g.PostMessage(owned(h), wc.WM_KEYDOWN, vk, 1)
    def show():
        g.PostMessage(owned(main), wc.WM_COMMAND, OPEN, 0)
        panel = wait(lambda: window(PANEL, main), '50015: no workspace popup')
        wait(lambda: focus() and g.IsChild(panel, focus()), 'popup focus')
        assert g.IsWindowEnabled(main), 'terminal disabled'
        return panel
    def ctrl(number):
        return owned(g.GetDlgItem(owned(panel), number))
    def visible(number):
        return g.IsWindowVisible(ctrl(number))
    def at(number):
        wait(lambda: visible(number) and focus() == ctrl(number), f'focus {number}')
    def click(number):
        h = ctrl(number)
        assert g.IsWindowVisible(h) and g.IsWindowEnabled(h), number
        send(h, wc.BM_CLICK)
    def count():
        return send(ctrl(LIST), wc.LB_GETCOUNT)
    def save(name, total):
        click(NEW)
        at(NAME)
        assert send(ctrl(NAME), 0x00D5) == 64  # EM_GETLIMITTEXT
        buf = c.create_unicode_buffer(name)
        assert send(ctrl(NAME), wc.WM_SETTEXT, 0, c.addressof(buf))
        key(ctrl(NAME), wc.VK_RETURN)
        if total is None:
            wait(lambda: visible(NOTICE) and text(ctrl(NOTICE)), 'duplicate not rejected')
            at(NAME)
        else:
            at(LIST)
            assert count() == total and send(ctrl(LIST), wc.LB_GETCURSEL) == total - 1
    def dismissed():
        wait(lambda: not g.IsWindow(panel) and focus() == main, 'return to terminal')
    def geometry(wide):
        x, y = g.ClientToScreen(main, (0, 0))
        _, _, width, height = g.GetClientRect(main)
        l, t, r, b = g.GetWindowRect(panel)
        scale = u.GetDpiForWindow(wt.HWND(main)) / 96
        assert scale and abs(r-l-round((360 if wide else 314)*scale)) <= 1
        assert abs(t-y-round((30 if wide else 38)*scale)) <= 1
        assert abs(x+width-r-round((0 if wide else 9)*scale)) <= 1
        assert b <= y+height and (not wide or b == y+height)
    try:
        main = wait(lambda: window('VulporynWindow'), 'main window')
        wait(lambda: len(shells()) == 1, 'initial CMD')
        if f is not None:
            store = Path(folder)/'workspaces.v1'
            db = Path(folder)/'ssh-profiles.v1'
            pin = Path(folder)/'known_hosts'
            pin.write_bytes(f'[127.0.0.1]:{f.port} '.encode()+f.host_public_key)
            address=f'{f.user}@127.0.0.1:{f.port}'
            def profile(addr):
                fields=['Тест',addr,'',f.key]
                db.write_bytes(('VSH1'+chr(0)+chr(2)+chr(1)+chr(0)+''.join(chr(len(x))+x for x in fields)).encode('utf-16le'))
            profile(address)
            orig=shells()
            assert not store.exists()
            def enter(cmd):
                for x in cmd+'\r': g.PostMessage(owned(main),wc.WM_CHAR,ord(x),0)
            loc=Path(folder)/'A & B'
            loc.mkdir()
            enter('cd /d "'+str(loc)+'"')
            enter('echo VP_NEVER_SAVE_THIS_47151')
            time.sleep(.65)
            g.PostMessage(owned(main),wc.WM_COMMAND,303,0)
            ssh = wait(lambda:window('VulporynSSH',main),'manager')
            connect = wait(lambda:g.GetDlgItem(ssh,105),'connect')
            g.PostMessage(owned(connect),wc.BM_CLICK,0,0)
            wait(lambda:f.events==['ready'],'fixture SSH open',10)
            enter('VP_NO_REPLAY')
            wait(lambda:'received:VP_NO_REPLAY' in f.events,'sentinel echoed')
            panel=show();save('SSH test',1);click(WIDE);at(LIST)
            assert 'Тест' in text(ctrl(PREVIEW))
            raw=store.read_bytes();data=raw.decode('utf-16le')
            assert str(loc).lower() in data.lower(), 'local directory missing'
            assert all(x not in data for x in [address, f.key, f.password, 'VP_NO_REPLAY', 'VP_NEVER_SAVE_THIS_47151'])
            print('PASS no command history, output, SSH address or key path stored; local CWD captured')
            def confirm(answer,expected):
                g.PostMessage(ctrl(ADD),wc.BM_CLICK,0,0)
                dialog=wait(lambda:window('#32770',main),'confirmation')
                labels=[]
                g.EnumChildWindows(dialog,lambda h,_:labels.append(text(h)) if g.GetClassName(h)=='Static' else None,None)
                assert any(expected in x for x in labels), 'unexpected confirmation'
                assert shells()==orig and f.events==['ready','received:VP_NO_REPLAY']
                g.PostMessage(owned(dialog),wc.WM_COMMAND,answer,0)
                wait(lambda:not g.IsWindow(dialog),'confirm close')
            confirm(wc.IDNO,address)
            wait(lambda:g.IsWindowEnabled(panel),'cancel')
            assert shells()==orig and len(f.events)==2
            profile('different@127.0.0.1:'+str(f.port))
            confirm(wc.IDNO,'изменены')
            wait(lambda:g.IsWindowEnabled(panel),'missing')
            assert shells()==orig and len(f.events)==2
            print('PASS SSH decline and changed profile: no new local shell or connection')
            profile(address)
            confirm(wc.IDYES,address);dismissed()
            wait(lambda:len(shells())==2 and f.events.count('ready')==2,'restored SSH',10)
            time.sleep(.35)
            assert f.events==['ready','received:VP_NO_REPLAY','ready']
            assert orig < shells() and Path(psutil.Process(next(iter(shells()-orig))).cwd())==loc
            print('PASS confirmed loopback SSH, retained original shell; CWD with spaces and &; no replay')
            panel=show();at(LIST);geometry(True)
            store.write_bytes(raw+b'x');click(COMPACT)
            wait(lambda:visible(NOTICE) and text(ctrl(NOTICE)),'stale write error')
            assert store.read_bytes()==raw+b'x'
            click(CLOSE);dismissed()
            g.PostMessage(owned(main),wc.WM_COMMAND,OPEN,0)
            dialog=wait(lambda:window('#32770',main),'corrupt file error')
            assert 'пространства' in text(dialog).lower()
            g.PostMessage(owned(dialog),wc.WM_CLOSE,0,0)
            wait(lambda:not g.IsWindow(dialog),'close error')
            assert store.read_bytes()==raw+b'x' and not list(Path(folder).glob('workspaces*.tmp'))
            print('PASS stale writer and corrupt payload rejected without overwrite')
        else:
            panel = show()
            geometry(False)
            assert not count() and visible(NEW) and not visible(ADD)
            save('Дом & тест', 1)
            save('Дом & тест', None)
            assert count() == 1
            key(ctrl(NAME), wc.VK_ESCAPE)
            dismissed()
            print('PASS compact empty, Unicode save, duplicate refusal, Esc focus')

            for command, expected in ((201, 2), (202, 3)):  # duplicate, split right
                g.PostMessage(owned(main), wc.WM_COMMAND, command, 0)
                wait(lambda: len(shells()) == expected, f'CMD count {expected}')
            original = shells()
            panel = show()
            at(LIST)
            save('Две вкладки', 2)
            rows = ctrl(LIST)
            key(rows, wc.VK_UP)
            wait(lambda: send(rows, wc.LB_GETCURSEL) == 0, 'arrow selection')
            assert not visible(PREVIEW)
            point = (send(rows, wc.LB_GETITEMHEIGHT) // 2 << 16) | 24
            send(rows, wc.WM_LBUTTONDOWN, wc.MK_LBUTTON, point)
            send(rows, wc.WM_LBUTTONUP, 0, point)
            wait(lambda: visible(PREVIEW) and not visible(LIST), 'compact click preview')
            one = text(ctrl(PREVIEW))
            assert one and shells() == original
            click(BACK)
            at(LIST)
            key(rows, wc.VK_RETURN)
            wait(lambda: visible(ADD) and not visible(LIST), 'compact Enter preview')
            assert shells() == original
            click(WIDE)
            at(LIST)
            geometry(True)
            assert visible(PREVIEW) and text(ctrl(PREVIEW)) == one
            key(rows, wc.VK_DOWN)
            wait(lambda: text(ctrl(PREVIEW)) != one, 'preview did not follow selection')
            assert len(text(ctrl(PREVIEW)).splitlines()) == 2 and shells() == original
            key(rows, wc.VK_ESCAPE)
            dismissed()
            print('PASS click and Enter preview only, A/B geometry and live selection')

            panel = show()
            at(LIST)
            geometry(True)
            assert count() == 2 and visible(PREVIEW)
            key(ctrl(LIST), wc.VK_END)
            wait(lambda: len(text(ctrl(PREVIEW)).splitlines()) == 2, 'saved layout')
            click(ADD)
            dismissed()
            wait(lambda: len(shells()) == 6, 'restore two tabs including split')
            assert original < shells(), 'existing CMD replaced'
            print('PASS persisted wide view, add two tabs and split; original CMD PIDs retained')

            panel = show()
            at(LIST)
            click(DELETE)
            at(BACK)
            key(ctrl(BACK), wc.VK_RETURN)
            at(LIST)
            assert count() == 2
            key(ctrl(LIST), wc.VK_DELETE)
            at(BACK)
            click(CONFIRM)
            at(LIST)
            assert count() == 1
            click(COMPACT)
            at(LIST)
            click(CLOSE)
            dismissed()
            panel = show()
            at(LIST)
            geometry(False)
            assert count() == 1 and not visible(PREVIEW) and len(shells()) == 6
            key(ctrl(LIST), wc.VK_ESCAPE)
            dismissed()
            print('PASS delete cancel/confirm, compact preference, no live session lost')

            # On the original release each closed ConPTY left four handles.
            time.sleep(.8)
            warm = app.num_handles()
            for cycle in range(3):
                previous = shells()
                for i in range(1, 5):
                    g.PostMessage(owned(main), wc.WM_COMMAND, 201, 0)
                    wait(lambda: len(shells()) == len(previous)+i, 'new shell')
                time.sleep(.4)
                for i in reversed(range(4)):
                    g.PostMessage(owned(main), wc.WM_COMMAND, 206, 0)
                    wait(lambda: len(shells()) == len(previous)+i, 'close shell')
                time.sleep(.8)
                assert shells() == previous
            growth = app.num_handles()-warm
            assert growth < 12, ('residual handles', growth)
            print('PASS 12 shell closures: residual handles', growth)

        children = app.children(recursive=True)
        g.PostMessage(owned(main), wc.WM_CLOSE, 0, 0)
        dialog = wait(lambda: window('#32770', main), 'close confirmation')
        labels = []
        def read_label(child, _):
            if g.GetClassName(child) == 'Static' and send(child, wc.WM_GETTEXTLENGTH) > 0:
                labels.append(text(child))
        g.EnumChildWindows(owned(dialog), read_label, None)
        assert any('Закрыть все вкладки' in value for value in labels), labels
        g.PostMessage(owned(dialog), wc.WM_COMMAND, wc.IDYES, 0)
        assert p.wait(8) == 0
        if f is not None:
            _, alive = psutil.wait_procs(children, timeout=5)
            assert not alive
            store.write_bytes(raw)  # put the uncorrupted test fixture back
            before = list(f.events)
            p = subprocess.Popen([str(exe), '--cmd'], env=env, cwd=folder,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
            app = psutil.Process(p.pid)
            main = wait(lambda: window('VulporynWindow'), 'restart')
            wait(lambda: len(shells()) == 1, 'restart CMD')
            assert not window(PANEL)
            panel = show()
            geometry(True)
            assert count() == 1 and 'Тест' in text(ctrl(PREVIEW))
            assert f.events == before and not any(
                child.name().lower() == 'ssh.exe' for child in app.children(recursive=True))
            click(CLOSE)
            dismissed()
            print('PASS restart with saved B, no chooser or automatic SSH at startup')
    finally:
        if p.poll() is None:
            children = app.children(recursive=True)
            p.terminate()
            p.wait(5)
        _, alive = psutil.wait_procs(children, timeout=5)
        assert not alive, 'fixture descendants still running'


if __name__ == '__main__':
    require_private()
    scratch = Path(os.environ['ST']).resolve(strict=True)
    assert scratch.is_relative_to(Path('D:/AI/Hermes/cache/scratch').resolve())
    with tempfile.TemporaryDirectory(prefix='spaces-', dir=scratch) as tmp:
        exe = Path(sys.argv[1]).resolve(strict=True)
        if sys.argv[2:] == ['ssh']:
            from ssh_fixture import fixture
            with fixture() as server:
                exercise(exe, tmp, server)
        else:
            exercise(exe, tmp)