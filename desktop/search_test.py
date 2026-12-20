"""Private desktop only. Search three disposable CMD panes, no clipboard."""
from workspaces_test import require_private, wait, Gui, u
import ctypes as c
from ctypes import wintypes as wt
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import struct
import time

import psutil
import win32con as wc
import win32gui as g
import win32process as wp

def exercise(exe, folder, legacy):
    bindings = [0] * (44 if legacy else 45)
    bindings[19] = wc.VK_F9
    if legacy:
        bindings[0] = 256 | 1024 | ord('L')  # existing remap wins over new default
    else:
        bindings[44] = wc.VK_F8
    (Path(folder)/'keys-v1.bin').write_bytes(struct.pack('<%di'%len(bindings), *bindings))
    env = os.environ.copy()
    # Keep the six-hit navigation fixture independent of the random TEMP path.
    # --long-prompt reproduces the separate ConPTY split/reflow duplicate.
    env['PROMPT'] = 'P' * 56 + '$G' if '--long-prompt' in sys.argv[2:] else 'VP$G'
    for key in ('APPDATA', 'LOCALAPPDATA', 'VULPORYN_TEST_DIR', 'HOME', 'USERPROFILE', 'TMP', 'TEMP', 'TMPDIR'):
        env[key] = folder
    # Repeat with --no-program-files: CMD must not depend on PowerShell 7 discovery.
    if '--no-program-files' in sys.argv[2:]:
        for name in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'PROGRAMW6432'):
            env.pop(name, None)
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
        return {x.pid for x in app.children(recursive=True) if x.name().lower() == 'cmd.exe'}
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
    def enter(line):
        for v in line+'\r':
            g.PostMessage(owned(main),wc.WM_CHAR,ord(v),1)
    def show(shortcut=False):
        if shortcut: key(main,wc.VK_F8)
        else: g.PostMessage(owned(main),wc.WM_COMMAND,50023,0)
        panel=wait(lambda:window('VulporynSearch',main),'no search view')
        wait(lambda: focus()==g.GetDlgItem(panel,4301),'search focus')
        return panel
    def ctl(i): return owned(g.GetDlgItem(panel,4300+i))
    def click(i): send(ctl(i),wc.BM_CLICK)
    def query(s):
        b=c.create_unicode_buffer(s)
        assert send(ctl(1),wc.WM_SETTEXT,0,c.addressof(b))
    def close():
        g.PostMessage(owned(focus()),wc.WM_KEYDOWN,wc.VK_ESCAPE,1)
        wait(lambda:not g.IsWindow(panel) and focus()==main,'return to CMD')
    def exercise_output():
        nonlocal panel
        for i,op in enumerate([0,202,201]):
            if op:
                send(main,wc.WM_COMMAND,op);wait(lambda:len(shells())==i+1,'pane')
                time.sleep(.45)
            enter('cls & echo INFO vpNeedle'+str(i)+'& echo ERROR vpNeedle'+str(i))
            time.sleep(.25)
        panel=show(); query('vpneedle')
        wait(lambda:'1 / 2' in text(ctl(11)), 'current: '+text(ctl(11)))
        click(4);click(7)
        wait(lambda:g.IsWindowVisible(ctl(10)) and send(ctl(10),wc.LB_GETCOUNT)==6,'all panes')
        assert 'vpNeedle0' in text(ctl(9))
        key(ctl(1),wc.VK_RETURN);wait(lambda:'2 / 6' in text(ctl(11)),'Enter')
        click(3)
        assert 'vpNeedle1' in text(ctl(9))
        click(5);click(5)
        wait(lambda:send(ctl(10),wc.LB_GETCOUNT)==3,'ERROR / FATAL')
        assert 'ERROR vpNeedle' in text(ctl(9)) and 'INFO vpNeedle' not in text(ctl(9))
        query('vpmissing');wait(lambda:send(ctl(10),wc.LB_GETCOUNT)==0,'no hits')
        query('vpneedle');wait(lambda:send(ctl(10),wc.LB_GETCOUNT)==3,'filter restored')
        close(); panel=show(); assert g.IsWindowVisible(ctl(10)) and not text(ctl(1))
        click(7); close()
        enter('cls & echo INFO beforeFreeze & ping -n 4 127.0.0.1 >nul & echo ERROR afterFreeze')
        time.sleep(.4);panel=show();click(6)
        assert 'beforeFreeze' in text(ctl(9)) and 'afterFreeze' not in text(ctl(9))
        time.sleep(3.6);assert 'afterFreeze' not in text(ctl(9))
        click(4);assert 'afterFreeze' not in text(ctl(9))
        click(4);assert 'afterFreeze' not in text(ctl(9))
        click(6);wait(lambda:'afterFreeze' in text(ctl(9)),'live resume')
        close();assert len(shells())==3
        assert not any(b'vpneedle' in a.read_bytes().lower() for a in Path(folder).glob('*') if a.is_file())
        print('PASS compact, drawer, persistence, filter, hits in 2 tabs / 3 panes, pause and live resume, Esc')
    def finish():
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
        assert not psutil.wait_procs(children,timeout=5)[1]

    try:
        main=wait(lambda:window('VulporynWindow'),'CMD window')
        wait(lambda:len(shells())==1,'CMD shell');time.sleep(.45)
        panel=show(not legacy)
        assert not g.IsWindowVisible(ctl(10))
        assert abs(g.GetWindowRect(panel)[1]-g.ClientToScreen(main,(0,0))[1]-round(30*u.GetDpiForWindow(wt.HWND(main))/96))<=1
        close()
        if legacy:
            key(main,wc.VK_F9);wait(lambda:len(shells())==2,'legacy shortcut lost')
            print('PASS legacy 44 bindings, existing Ctrl+Shift+L conflict, F9 duplicate')
        else:
            exercise_output()
        finish()
    finally:
        if p.poll() is None: p.terminate();p.wait(5)

if __name__=='__main__':
    require_private()
    for legacy in (False,True):
        with tempfile.TemporaryDirectory() as folder: exercise(sys.argv[1],folder,legacy)
