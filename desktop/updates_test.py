"""Run with private_win32.py after its probe. Default: offline, real executable.
--adapter requires the separate diagnostic HWND host (no production test hooks).
"""
import ctypes as c
from ctypes import wintypes as wt
import json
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

from workspaces_test import Gui, require_private, wait

OPEN = 50062
PANEL, ACTION, LATER, MORE, TITLE, CLOSE, INFO, AUTO, PRE, AGAIN, SKIP = range(5100, 5111)
# WM_APP + 88 on the external adapter only, never on a production HWND.
INSTALL, ARM_CALLS, CONFIG_CALLS, EXITS, DROPS, OFFER_INSTALL, REJECT_ARM, FITS = range(10, 18)
ZIP = r'D:\fixture\Vulporyn-0.2.0-win64-Lite.zip'
u = c.windll.user32


def exercise(exe, folder, adapter, **scenario):
    env = os.environ.copy()
    for key in ('APPDATA', 'LOCALAPPDATA', 'VULPORYN_TEST_DIR', 'HOME', 'USERPROFILE', 'TMP', 'TEMP', 'TMPDIR'):
        env[key] = folder
    env.update(scenario)
    p = subprocess.Popen([str(exe), '--cmd'], env=env, cwd=folder, creationflags=subprocess.CREATE_NO_WINDOW)
    app = psutil.Process(p.pid)
    children = []

    def owned(h):
        assert p.poll() is None and h and wp.GetWindowThreadProcessId(h)[1] == p.pid, 'foreign or stale window'
        return h

    def window():
        assert p.poll() is None, ('early exit', p.returncode)
        found = []
        def collect(h, _):
            if (wp.GetWindowThreadProcessId(h)[1] == p.pid and g.GetClassName(h) == 'VulporynWindow'
                    and g.IsWindowVisible(h)):
                found.append(h)
        c.windll.kernel32.SetLastError(0)
        try:
            g.EnumWindows(collect, None)
        except g.error as e:
            if e.winerror != 18 or found:
                raise
        assert len(found) <= 1
        return found[0] if found else None

    def send(h, msg, w=0, l=0):
        result = c.c_ssize_t()
        assert u.SendMessageTimeoutW(wt.HWND(owned(h)), msg, wt.WPARAM(w), wt.LPARAM(l),
                                     0x22, 3000, c.byref(result)), ('timeout', msg)
        return result.value

    def focus():
        info = Gui(c.sizeof(Gui))
        assert u.GetGUIThreadInfo(wp.GetWindowThreadProcessId(owned(main))[0], c.byref(info))
        return info.focus

    def panel():
        h = u.GetDlgItem(wt.HWND(owned(main)), PANEL)
        return h if h and g.IsWindowVisible(owned(h)) else None

    def ctrl(number):
        return owned(g.GetDlgItem(owned(panel()), number))

    def text(number):
        buf = c.create_unicode_buffer(4096)
        send(ctrl(number), wc.WM_GETTEXT, len(buf), c.addressof(buf))
        return buf.value

    def click(number):
        h = ctrl(number)
        assert g.IsWindowVisible(h) and g.IsWindowEnabled(h), number
        send(h, wc.BM_CLICK)

    def key(vk, *, hold=False, repeat=False):
        h = owned(focus())
        assert g.IsChild(owned(panel()), h), 'never post keys to the terminal'
        g.PostMessage(h, wc.WM_KEYDOWN, vk, 0x40000001 if repeat else 1)
        if not hold:
            g.PostMessage(h, wc.WM_KEYUP, vk, 0xc0000001)

    def repeat_then_tab(vk):
        assert focus() == ctrl(ACTION)
        key(vk, repeat=True)
        key(wc.VK_TAB)
        wait(lambda: focus() == ctrl(MORE), 'Tab barrier after key repeat')

    def show():
        g.PostMessage(owned(main), wc.WM_COMMAND, OPEN, 0)
        box = wait(panel, '50062: update panel missing', 2)
        assert g.GetClassName(box) == 'VulporynUpdates' and g.IsWindowEnabled(main)
        wait(lambda: focus() == ctrl(ACTION), 'keyboard entry')
        return box

    def geometry(compact):
        dpi = u.GetDpiForWindow(wt.HWND(main))
        def px(n):
            return (n * dpi + 48) // 96
        x, y = g.ClientToScreen(main, (0, 0))
        _, _, w, h = g.GetClientRect(main)
        a, b, r, d = g.GetWindowRect(owned(panel()))
        assert (r, d) == (x + w - px(7), y + h - px(7)) and a >= x and b >= y + px(30)
        assert r - a == min(px(254), w - 2 * px(7))
        assert d - b == px(68) if compact else d - b > px(68)
        for number in range(ACTION, SKIP + 1):
            child = ctrl(number)
            if g.IsWindowVisible(child):
                l, t, right, bottom = g.GetWindowRect(child)
                assert a <= l < right <= r and b <= t < bottom <= d, number

    def fixture(index, value=0):
        assert adapter
        return send(main, wc.WM_APP + 88, index, value)

    def selected_path():
        assert focus() == ctrl(INFO) and text(INFO).startswith(ZIP)
        assert send(ctrl(INFO), wc.EM_GETSEL) == len(ZIP) << 16

    def finish():
        children.extend(app.children(recursive=True))
        g.PostMessage(owned(main), wc.WM_CLOSE, 0, 0)
        assert p.wait(8) == 0, ('exit/drop order or child exit', p.returncode)

    try:
        main = wait(window, 'main HWND')
        if adapter:
            assert fixture(0) == 0x564f, 'external adapter only'
        assert not panel()
        if scenario.get('FIXTURE_AUTO'):
            assert fixture(2) == 0
            wait(lambda: focus() == main, 'initial focus')
            wait(panel, 'delayed automatic notice', 20)
            assert focus() == main and fixture(2) == 1 and fixture(3) == 0
            assert text(ACTION) == 'Скачать ZIP'
            click(LATER)
            send(main, wc.WM_TIMER, 5120)
            assert fixture(2) == 2 and not panel(), 'not due must stay silent'
            print('PASS delayed opt-in, no activation, no automatic download, not-due silence')
            return finish()
        initial = g.GetClientRect(main)
        box = show()
        if scenario.get('FIXTURE_SIGNED'):
            mode = int(scenario['FIXTURE_SIGNED'])
            assert fixture(OFFER_INSTALL, mode)
            click(ACTION)
            wait(lambda: text(ACTION) == 'Скачать ZIP', 'signed offer')
            held_cancel = scenario.get('FIXTURE_EXIT') == 'normal'
            if held_cancel:
                click(ACTION)
                assert text(ACTION) == 'Отменить'
                send(ctrl(ACTION), wc.WM_LBUTTONDOWN, wc.MK_LBUTTON, 0x00090009)
                assert send(ctrl(ACTION), wc.BM_GETSTATE) & wc.BST_PUSHED
            else:
                key(wc.VK_RETURN, hold=True)
            wait(lambda: 'Подпись проверена' in text(TITLE), 'no verified signature notice')
            if held_cancel:
                send(ctrl(ACTION), wc.WM_LBUTTONUP, 0, 0x00090009)
                assert fixture(ARM_CALLS) == 0, 'release of Cancel armed the new action'
                print('PASS pending Cancel release cannot arm after completion')
            else:
                repeat_then_tab(wc.VK_RETURN)
            assert text(ACTION) == ('Путь к ZIP' if mode == 3 else 'Обновить при выходе')
            assert fixture(INSTALL) == mode and fixture(ARM_CALLS) == 0
            geometry(True)
            assert fixture(FITS), 'signature title or primary action clipped'
            click(ACTION if mode == 3 else MORE)
            selected_path()
            assert 'Подпись проверена' in text(INFO)
            assert ('Установка вручную' in text(INFO)) == (mode == 3)
            assert fixture(ARM_CALLS) == 0
            print('PASS signed ZIP, selected path and installation eligibility:', mode)
            if mode == 3:
                return finish()
            if scenario.get('FIXTURE_EXIT'):
                show()
                if scenario['FIXTURE_EXIT'] == 'error-quit':
                    dpi = u.GetDpiForWindow(wt.HWND(main))
                    g.SetWindowPos(main, 0, 0, 0, round(246*dpi/96), round(210*dpi/96),
                                   wc.SWP_NOMOVE | wc.SWP_NOZORDER | wc.SWP_NOACTIVATE)
                    geometry(True)
                    assert fixture(FITS), 'narrow signed control'
                click(ACTION)
                assert fixture(FITS), 'armed action or title clipped'
                assert fixture(INSTALL) == 2 and fixture(EXITS) == fixture(DROPS) == 0
                key(wc.VK_ESCAPE)
                wait(lambda: not panel() and focus() == main, 'hide armed panel')
                assert fixture(INSTALL) == 2 and fixture(EXITS) == fixture(DROPS) == 0
                finish()  # Host checks whether exit handed off before drop, or only dropped on abnormal quit.
                print('PASS armed teardown:', scenario['FIXTURE_EXIT'])
                return
            click(AUTO)
            assert fixture(7) == 1
            show()
            assert fixture(REJECT_ARM, 1)
            click(ACTION)
            assert 'Не удалось' in text(TITLE) and text(ACTION) == 'Обновить при выходе'
            assert fixture(INSTALL) == 1 and fixture(REJECT_ARM, 0)
            key(wc.VK_SPACE, hold=True)
            wait(lambda: text(ACTION) == 'Отменить обновление', 'arm not acknowledged')
            assert 'при выходе' in text(TITLE) and fixture(INSTALL) == 2
            geometry(True)
            assert fixture(FITS) and g.IsWindowEnabled(main)
            repeat_then_tab(wc.VK_SPACE)
            assert fixture(ARM_CALLS) == 2 and fixture(EXITS) == fixture(DROPS) == 0
            key(wc.VK_RETURN)
            wait(lambda: focus() == ctrl(INFO), 'path after arming')
            selected_path()
            assert 'при выходе' in text(INFO) and 'Подпись проверена' in text(INFO)
            for number in (AUTO, PRE, AGAIN):
                assert not g.IsWindowEnabled(ctrl(number))
                send(box, wc.WM_COMMAND, number, ctrl(number))
            assert fixture(CONFIG_CALLS) == 1 and fixture(1) == fixture(3) == 1
            click(CLOSE)
            send(main, wc.WM_TIMER, 5120)
            assert not panel() and fixture(2) == 0 and fixture(INSTALL) == 2
            show()
            assert fixture(REJECT_ARM, 1)
            click(ACTION)
            assert 'Не удалось' in text(TITLE) and text(ACTION) == 'Отменить обновление'
            assert fixture(INSTALL) == 2 and fixture(REJECT_ARM, 0)
            print('PASS rejected arm and undo do not change the displayed action')
            key(wc.VK_RETURN, hold=True)
            wait(lambda: text(ACTION) == 'Обновить при выходе', 'undo')
            repeat_then_tab(wc.VK_RETURN)
            assert fixture(INSTALL) == 1 and fixture(ARM_CALLS) == 4 and fixture(6) == 0
            click(MORE)
            assert all(g.IsWindowEnabled(ctrl(n)) for n in (AUTO, PRE, AGAIN))
            click(CLOSE)
            send(main, wc.WM_TIMER, 5120)
            assert fixture(2) == 1 and fixture(EXITS) == fixture(DROPS) == 0
            print('PASS arm, repeat suppression, locked controls, hidden timer, undo and resumed checks')
            return finish()
        assert text(ACTION) == 'Проверить' and 'Vulporyn' in text(TITLE)
        geometry(True)
        key(wc.VK_TAB)
        wait(lambda: focus() == ctrl(MORE), 'Tab to details')
        key(wc.VK_RETURN)
        wait(lambda: g.IsWindowVisible(ctrl(INFO)), 'settings')
        geometry(False)
        assert 'GitHub' in text(INFO)
        assert not send(ctrl(AUTO), wc.BM_GETCHECK) and not send(ctrl(PRE), wc.BM_GETCHECK)
        if not adapter:
            prefs = Path(folder) / 'updates.v1'
            assert not prefs.exists(), 'opening updates wrote preferences'
            for expected in [2, 0]:
                click(PRE)
                assert json.loads(prefs.read_text(encoding='utf-8'))['flags'] == expected
            print('PASS offline prerelease preference write and restore')
        key(wc.VK_ESCAPE)
        wait(lambda: not g.IsWindowVisible(ctrl(INFO)), 'collapse')
        key(wc.VK_ESCAPE)
        wait(lambda: not panel() and focus() == main, 'close and return focus')
        assert g.GetClientRect(main) == initial
        if adapter:
            assert fixture(1) == fixture(2) == fixture(6) == 0
        print('PASS compact corner, details, keyboard, defaults and terminal dimensions')
        if adapter:
            assert show() == box
            key(wc.VK_RETURN)
            wait(lambda: text(ACTION) == 'Отменить', 'manual check not started')
            click(ACTION)
            wait(lambda: text(ACTION) == 'Проверить', 'cancel check')
            assert fixture(5) == 1
            click(ACTION)
            wait(lambda: text(ACTION) == 'Скачать ZIP', 'available')
            assert fixture(1) == 2 and fixture(3) == 0
            assert '0.2.0' in text(TITLE) and '1,3 МБ' in text(TITLE)
            geometry(True)
            reads = fixture(8)
            time.sleep(.45)
            assert fixture(8) == reads, 'idle polling'
            click(TITLE)
            assert 'SFTP & SSH' in text(INFO)
            geometry(False)
            dpi = u.GetDpiForWindow(wt.HWND(main))
            g.SetWindowPos(main, 0, 0, 0, round(246*dpi/96), round(210*dpi/96),
                           wc.SWP_NOMOVE | wc.SWP_NOZORDER | wc.SWP_NOACTIVATE)
            geometry(False)
            assert g.GetClientRect(ctrl(INFO))[3] >= round(18*dpi/96), 'short panel clips text'
            g.SetWindowPos(main, 0, 0, 0, initial[2], initial[3],
                           wc.SWP_NOMOVE | wc.SWP_NOZORDER | wc.SWP_NOACTIVATE)
            geometry(False)
            if scenario.get('FIXTURE_PORTABLE'):
                assert not g.IsWindowEnabled(ctrl(AUTO)) and not g.IsWindowVisible(ctrl(SKIP))
                send(main, wc.WM_TIMER, 5120)
                assert fixture(2) == 0
                print('PASS portable manual only')
                return finish()
            click(SKIP)
            assert fixture(4) == 1 and not panel()
            show()
            click(ACTION)
            wait(lambda: text(ACTION) == 'Скачать ZIP', 'manual check after skip')
            click(MORE)
            click(PRE)
            assert fixture(7) == 2 and text(ACTION) == 'Проверить', 'invalidate stale offer'
            click(AUTO)
            assert fixture(7) == 3
            click(AUTO)
            assert fixture(7) == 2
            send(main, wc.WM_TIMER, 5120)
            assert fixture(2) == 0, 'disabled timer must do nothing'
            fixture(9, 6)
            click(AGAIN)
            wait(lambda: 'Нет связи с GitHub' in text(TITLE), 'localized failure')
            fixture(9, 2)
            click(ACTION)
            wait(lambda: 'актуальна' in text(TITLE), 'latest')
            fixture(9, 3)
            click(ACTION)
            click(CLOSE)
            time.sleep(1)
            assert not panel(), 'closed check must not reopen'
            show()
            assert text(ACTION) == 'Скачать ZIP'
            assert fixture(6) == fixture(3) == 0
            print('PASS cancel, available, notes, polling stops, skip, prefs, offline, retry, latest, close')
            click(ACTION)
            assert fixture(3) == 1 and '42 %' in text(TITLE), 'download and progress'
            click(ACTION)
            assert fixture(5) == 2 and text(ACTION) == 'Скачать ZIP'
            click(ACTION)
            wait(lambda: text(ACTION) == 'Путь к ZIP', 'download completion')
            assert 'SHA-256' in text(TITLE) and 'Без подписи' in text(TITLE), text(TITLE)
            click(ACTION)
            assert focus() == ctrl(INFO) and 'подпись' in text(INFO)
            selected_path()
            assert fixture(6) == 0
            print('PASS diagnostic picker, progress, cancel, SHA-256 notice and selected path')
        finish()
    finally:
        if p.poll() is None:
            children = app.children(recursive=True)
            p.terminate()
            p.wait(5)
        assert not psutil.wait_procs(children, timeout=5)[1], 'fixture descendants still running'


if __name__ == '__main__':
    require_private()
    scratch = Path(os.environ['ST']).resolve(strict=True)
    assert scratch != Path(scratch.anchor) and scratch.is_dir()
    assert all(scratch == Path(os.environ[k]).resolve(strict=True) for k in ('TMPDIR', 'TEMP', 'TMP'))
    exe = Path(sys.argv[1]).resolve(strict=True)
    assert sys.argv[2:] in ([], ['--adapter'])
    with tempfile.TemporaryDirectory(prefix='updates-', dir=scratch) as tmp:
        if sys.argv[2:]:
            for ending in ('normal', 'early-quit', 'error-quit'):
                exercise(exe, tmp, True, FIXTURE_SIGNED='1', FIXTURE_EXIT=ending)
            for mode in ('3', '1'):
                exercise(exe, tmp, True, FIXTURE_SIGNED=mode)
        exercise(exe, tmp, bool(sys.argv[2:]))
        if sys.argv[2:]:
            exercise(exe, tmp, True, FIXTURE_PORTABLE='1')
            exercise(exe, tmp, True, FIXTURE_AUTO='1')
