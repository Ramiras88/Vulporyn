"""suite fix_test [--windows-powershell] on the private, non-input desktop only.

PostMessage cannot set Ctrl/Shift. Verify the saved Y preset, then exercise the
same action via physical Alt+Y and F7. keys_native_test covers the Ctrl/Shift
state. Use only PowerShell string literals and never send Return to the PTY.
"""
import ctypes as c
from ctypes import wintypes as wt
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

import psutil
import win32con as wc
import win32gui as g
import win32process as wp
from workspaces_test import Gui, require_private, u, wait


Y = ord('Y')
ALT_Y = 512 | Y
PRESET = 256 | 1024 | Y


def exercise(exe, root, args):
    env = os.environ.copy()
    for key in ('APPDATA', 'LOCALAPPDATA', 'USERPROFILE', 'HOME', 'VULPORYN_TEST_DIR', 'TEMP', 'TMP', 'TMPDIR'):
        env[key] = str(root)
    env.update(POWERSHELL_TELEMETRY_OPTOUT='1', POWERSHELL_UPDATECHECK='Off',
               PSModuleAnalysisCachePath=str(root / 'ModuleAnalysisCache'))
    bindings = root / 'keys-v1.bin'
    p = subprocess.Popen([str(exe), *args], cwd=root, env=env, creationflags=subprocess.CREATE_NO_WINDOW)
    app = psutil.Process(p.pid)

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

    def post(h, msg, w, l=1):
        g.PostMessage(owned(h), msg, w, l)

    def action(number):
        post(main, wc.WM_COMMAND, number, 0)

    def key(h, vk, flags=1):
        if vk == ALT_Y:
            post(h, wc.WM_SYSKEYDOWN, Y, (1 << 29) | (21 << 16) | flags)
        else:
            post(h, wc.WM_KEYDOWN, vk, flags)

    def bind(vk):
        action(310)
        panel = wait(lambda: window('VulporynKeys', main), 'shortcut settings')
        wait(lambda: focus() == panel, 'shortcut focus')
        key(panel, wc.VK_END)
        key(panel, wc.VK_UP)  # FixLayout (46) precedes Suggest (47).
        if vk == PRESET:
            key(panel, wc.VK_BACK)  # persist the real default, not a fixture-written map
        else:
            key(panel, wc.VK_RETURN)
            key(panel, vk)
        key(panel, wc.VK_ESCAPE)
        wait(lambda: not g.IsWindow(panel) and focus() == main, 'close settings')
        assert struct.unpack('<48i', bindings.read_bytes())[46] == vk, 'wrong layout binding'

    def type_text(text):
        assert focus() == main and text.isprintable()
        for ch in text:
            post(main, wc.WM_CHAR, ord(ch))

    def pending(expected, test_disabled=False):
        # Read the active pane's output only. Never log the prompt or use Copy.
        action(50023)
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
        if test_disabled:
            key(main, ALT_Y)  # stale owner event while the viewer owns focus
        key(query, wc.VK_ESCAPE)
        wait(lambda: not g.IsWindow(panel) and focus() == main, 'restore terminal focus')

    def check_shells(count):
        def ready():
            shells = [x for x in app.children(recursive=True) if x.name().lower() in ('pwsh.exe', 'powershell.exe')]
            if len(shells) != count:
                return False
            for shell in shells:
                assert '-noprofile' in [s.lower() for s in shell.cmdline()]
                if args:
                    assert shell.name().lower() == 'powershell.exe'
            return shells
        shells = wait(ready, 'isolated PowerShell startup', 12)
        pending('>')  # wait for the real, profile-free prompt before any PTY input
        return shells

    try:
        main = wait(lambda: window('VulporynWindow'), 'main window')
        wait(lambda: focus() == main, 'terminal focus')
        shell = check_shells(1)[0]
        bind(PRESET)
        bind(ALT_Y)
        type_text("'вщслук зы'")
        pending("'вщслук зы'", test_disabled=True)
        key(main, ALT_Y, (1 << 30) | 1)
        key(main, Y, (1 << 30) | 1)  # releasing the modifier first must not leak a character
        action(200)  # rename editor
        edit = wait(lambda: (h := focus()) and h != main and h, 'rename focus')
        assert g.IsChild(main, owned(edit)) and g.GetClassName(edit).lower() == 'edit'
        key(main, ALT_Y)
        key(edit, wc.VK_ESCAPE)
        wait(lambda: focus() == main, 'cancel rename')
        type_text('#')
        pending("'вщслук зы'#")
        # Select across the prompt, then release capture before the shortcut.
        dpi = u.GetDpiForWindow(owned(main)) / 96
        for msg, x, y in ((wc.WM_LBUTTONDOWN, 17, 40), (wc.WM_MOUSEMOVE, 280, 150),
                          (wc.WM_LBUTTONUP, 280, 150)):
            post(main, msg, int(msg != wc.WM_LBUTTONUP), round(x*dpi) | (round(y*dpi) << 16))
        key(main, ALT_Y)
        type_text('A')  # normal terminal input clears the selection
        pending("'вщслук зы'#A")
        key(main, ALT_Y)
        pending("'docker ps'#A")
        type_text('!')  # adjacency proves the corrected line is still editable
        pending("'docker ps'#A!")
        print('PASS', shell.name(), 'Y preset, Alt+Y, disabled owner, rename, repeat, selection, pending docker ps')

        bind(wc.VK_F7)
        action(203)  # stacked split keeps the full prompt width
        check_shells(2)
        type_text("'пше ыефегы'")
        pending("'пше ыефегы'")
        action(50024)
        key(main, wc.VK_F7)
        type_text('X')
        action(50024)
        type_text('#')
        pending("'пше ыефегы'#")
        key(main, wc.VK_F7)
        pending("'git status'#")
        type_text('!')
        pending("'git status'#!")
        action(204)
        pending("'docker ps'#A!")
        print('PASS F7 remap, split lock, no replay, pending git status, other pane unchanged')

        action(201)  # new tab, no inherited pending input
        check_shells(3)
        type_text("'docker дщпы api'")
        pending("'docker дщпы api'")
        key(main, wc.VK_F7)
        pending("'docker logs api'")
        type_text('#!')
        pending("'docker logs api'#!")
        print('PASS mixed layout, pending docker logs api, no execution')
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
