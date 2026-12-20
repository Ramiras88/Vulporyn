"""suite suggest_test [--windows-powershell] on a private, non-input desktop.

PostMessage cannot hold Ctrl. Check the real saved Ctrl+Space preset and use
an F7 remap for the picker. Only the shortcut settings panel receives Return.
Search reads the active pane after each gesture, never between prefix and key.
"""
import ctypes as c
from ctypes import wintypes as wt
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

import psutil
import win32con as wc
import win32gui as g
import win32process as wp
from workspaces_test import Gui, require_private, u, wait


SUGGEST, LOCK, SEARCH = 50026, 50024, 50023
CTRL_SPACE = 256 | wc.VK_SPACE
COMPOSE = 'docker compose '
GIT = 'git s'


def exercise(exe, root, args):
    env = os.environ.copy()
    for key in ('APPDATA', 'LOCALAPPDATA', 'USERPROFILE', 'HOME', 'VULPORYN_TEST_DIR', 'TEMP', 'TMP', 'TMPDIR'):
        env[key] = str(root)
    env.update(POWERSHELL_TELEMETRY_OPTOUT='1', POWERSHELL_UPDATECHECK='Off',
               PSModuleAnalysisCachePath=str(root / 'ModuleAnalysisCache'))
    p = subprocess.Popen([str(exe), *args], cwd=root, env=env, creationflags=subprocess.CREATE_NO_WINDOW)
    app = psutil.Process(p.pid)
    shells = set()

    def owned(h):
        assert h and p.poll() is None and wp.GetWindowThreadProcessId(h)[1] == p.pid, 'foreign or stale HWND'
        return h

    def window(cls, owner=None):
        assert p.poll() is None, 'early exit'
        found = []
        def visit(h, _):
            if (wp.GetWindowThreadProcessId(h)[1] == p.pid and g.GetClassName(h) == cls
                    and g.IsWindowVisible(h) and (not owner or g.GetWindow(h, wc.GW_OWNER) == owner)):
                found.append(h)
        c.windll.kernel32.SetLastError(0)
        try:
            g.EnumWindows(visit, None)
        except g.error as e:
            if e.winerror != 18 or found:
                raise
        assert len(found) <= 1, cls
        return found and found[0]

    def focus():
        info = Gui(c.sizeof(Gui))
        assert u.GetGUIThreadInfo(wp.GetWindowThreadProcessId(owned(main))[0], c.byref(info))
        return info.focus

    def action(number):
        assert focus() == main
        g.PostMessage(owned(main), wc.WM_COMMAND, number, 0)

    def key(h, vk):
        assert focus() == h
        if vk == wc.VK_RETURN:
            assert h != main and g.GetClassName(owned(h)) == 'VulporynKeys'
        g.PostMessage(owned(h), wc.WM_KEYDOWN, vk, 1)
        if h == main:  # Escape can synchronously destroy a modal target.
            g.PostMessage(owned(h), wc.WM_KEYUP, vk, (3 << 30) | 1)

    def bind(vk):
        action(310)
        panel = wait(lambda: window('VulporynKeys', main), 'shortcut settings')
        wait(lambda: focus() == panel, 'shortcut focus')
        key(panel, wc.VK_END)
        if vk == CTRL_SPACE:
            key(panel, wc.VK_BACK)  # persist the real default, not a fixture-written map
        else:
            key(panel, wc.VK_RETURN)
            key(panel, vk)
        key(panel, wc.VK_ESCAPE)
        wait(lambda: not g.IsWindow(panel) and focus() == main, 'close settings')
        data = (root / 'keys-v1.bin').read_bytes()
        assert len(data) == 48 * 4, 'expected 48 bindings'
        assert struct.unpack('<48i', data)[47] == vk, 'wrong suggestion binding'

    def pending(expected):
        # Read only synthetic output. Never log the prompt or use Copy.
        action(SEARCH)
        panel = wait(lambda: window('VulporynSearch', main), 'output snapshot')
        query = owned(g.GetDlgItem(panel, 4301))
        view = owned(g.GetDlgItem(panel, 4309))
        wait(lambda: focus() == query and not g.IsWindowEnabled(main), 'modal search')
        def matches():
            buf = c.create_unicode_buffer(16384)
            result = c.c_ssize_t()
            assert u.SendMessageTimeoutW(wt.HWND(owned(view)), wc.WM_GETTEXT, wt.WPARAM(len(buf)),
                                         wt.LPARAM(c.addressof(buf)), 0x22, 3000, c.byref(result))
            return ''.join(buf.value.splitlines()).rstrip().endswith(expected)
        wait(matches, 'pending line mismatch: ' + expected, 10)
        key(query, wc.VK_ESCAPE)
        wait(lambda: not g.IsWindow(panel) and focus() == main, 'restore terminal focus')

    def fresh_tab():
        if shells:
            action(201)  # duplicate a local PowerShell, not its input line
        def started():
            live = {x.pid: x for x in app.children(recursive=True) if x.name().lower() in ('pwsh.exe', 'powershell.exe')}
            if not shells.issubset(live) or len(live) != len(shells) + 1:
                return False
            return live[next(iter(live.keys() - shells))]
        shell = wait(started, 'isolated PowerShell startup', 12)
        assert '-noprofile' in [s.lower() for s in shell.cmdline()]
        if args:
            assert shell.name().lower() == 'powershell.exe'
        shells.add(shell.pid)
        pending('>')  # readiness only, before typing anything in this tab
        time.sleep(.35)
        return shell.name()

    def type_text(text):
        assert focus() == main and text.isprintable()
        for ch in text:
            g.PostMessage(owned(main), wc.WM_CHAR, ord(ch), 1)
            time.sleep(.035)
        time.sleep(.45)  # let PSReadLine echo and the window paint without opening Search

    def press(*keys):
        for vk in keys:
            key(main, vk)
            time.sleep(.25)

    def mark(line, sentinel):
        type_text(sentinel)
        pending('> ' + line + sentinel)  # exact prefix, suffix and still on the same editable line

    def switch(tab):
        assert focus() == main and 1 <= tab <= 9
        flags = (1 << 29) | ((tab + 1) << 16) | 1  # Alt+digit on this HWND only
        g.PostMessage(owned(main), wc.WM_SYSKEYDOWN, ord(str(tab)), flags)
        g.PostMessage(owned(main), wc.WM_SYSKEYUP, ord(str(tab)), flags | (3 << 30))
        time.sleep(.35)

    try:
        main = wait(lambda: window('VulporynWindow'), 'main window')
        wait(lambda: focus() == main, 'terminal focus')
        edition = fresh_tab()
        type_text(COMPOSE)
        press(wc.VK_RIGHT)
        mark(COMPOSE, '#A')
        print('PASS', edition, 'default off, Right leaves prefix pending')

        action(SUGGEST)
        fresh_tab()
        type_text(COMPOSE)
        press(wc.VK_RIGHT)
        mark('docker compose logs', '#B')
        print('PASS toggle on, Right, pending docker compose logs')

        fresh_tab()
        type_text(GIT)
        press(wc.VK_RIGHT)
        mark('git status', '#C')
        print('PASS Right, pending git status')

        bind(CTRL_SPACE)
        bind(wc.VK_F7)
        fresh_tab()
        type_text(GIT)
        press(wc.VK_F7, wc.VK_DOWN, wc.VK_TAB)
        mark('git show', '#D')
        print('PASS saved Ctrl+Space, F7 remap, Down, Tab, pending git show')

        fresh_tab()
        type_text(GIT)
        press(wc.VK_F7, wc.VK_ESCAPE, wc.VK_RIGHT)
        mark(GIT, '#E')
        print('PASS Esc dismisses without erasing or accepting')

        fresh_tab()
        type_text(GIT)
        press(wc.VK_F7)
        action(LOCK)
        press(wc.VK_RIGHT)
        type_text('X')
        action(LOCK)
        press(wc.VK_RIGHT)
        mark(GIT, '#F')
        print('PASS lock blocks input and clears suggestions, no replay')

        fresh_tab()
        type_text(GIT)
        press(wc.VK_F7)
        switch(1)
        press(wc.VK_RIGHT)
        mark(COMPOSE + '#A', 'Z')
        switch(len(shells))
        press(wc.VK_RIGHT)
        mark(GIT, '#G')
        print('PASS tab switch, no cross-tab insertion or stale acceptance')

        action(50034)  # leave master on, disable only the local catalog
        fresh_tab()
        type_text(GIT)
        press(wc.VK_RIGHT)
        mark(GIT, '#localOff')
        action(50034)
        action(50040)  # require four characters
        fresh_tab()
        type_text('git')
        press(wc.VK_RIGHT)
        mark('git', '#short')
        action(50036)  # count button mode still supports the keyboard
        fresh_tab()
        type_text(GIT)
        press(wc.VK_RIGHT)
        mark('git status', '#count')
        print('PASS local catalog off, four-character threshold, Right with count enabled')

        action(SUGGEST)
        fresh_tab()
        type_text(GIT)
        press(wc.VK_RIGHT)
        mark(GIT, '#H')
        print('PASS toggle off, no completion')
    finally:
        if p.poll() is None:
            children = app.children(recursive=True)
            p.terminate()
            p.wait(5)
            assert not psutil.wait_procs(children, timeout=6)[1], 'fixture child still running'


if __name__ == '__main__':
    require_private()
    assert sys.argv[2:] in ([], ['--windows-powershell'])
    scratch = Path(os.environ['ST']).resolve(strict=True)
    assert scratch == Path.cwd() and scratch.is_relative_to(Path('D:/AI/Hermes/cache/scratch').resolve())
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        exercise(Path(sys.argv[1]).resolve(strict=True), Path(tmp), sys.argv[2:])
