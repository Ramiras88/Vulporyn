"""Run only through the private Win32 desktop runner after probe."""
import ctypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import psutil
import win32gui as g
import win32process as wp
import win32con as wc
from workspaces_test import require_private, wait


def run(exe, folder):
    env = os.environ.copy()
    for key in ('APPDATA', 'LOCALAPPDATA', 'HOME', 'USERPROFILE', 'TMP', 'TEMP', 'TMPDIR', 'VULPORYN_TEST_DIR'):
        env[key] = str(folder)
    p = subprocess.Popen([exe, '--cmd'], env=env, cwd=folder, creationflags=subprocess.CREATE_NO_WINDOW)
    app = psutil.Process(p.pid)
    def window():
        found = []
        def collect(h, _):
            if wp.GetWindowThreadProcessId(h)[1] == p.pid and g.GetClassName(h) == 'VulporynWindow' and g.IsWindowVisible(h):
                found.append(h)
        ctypes.windll.kernel32.SetLastError(0)
        g.EnumWindows(collect, None)
        return found and found[0]
    try:
        h = wait(window, 'main window')
        wait(lambda: any(c.name().lower() == 'cmd.exe' for c in app.children(recursive=True)), 'CMD')
        for mode, value in [(2,b'B'), (0,b'0'), (1,b'A')]:
            assert wp.GetWindowThreadProcessId(h)[1] == p.pid
            g.PostMessage(h, wc.WM_COMMAND, 50020+mode, 0)
            wait(lambda: any(f.read_bytes()==value for f in folder.rglob('log-highlight')), 'mode not saved: '+str(mode), 3)
        print('PASS B / off / A, one-byte preferences on isolated CMD')
    finally:
        children = app.children(recursive=True)
        if window():
            g.PostMessage(window(), wc.WM_CLOSE, 0, 0)
        assert p.wait(8)==0
        assert not psutil.wait_procs(children, timeout=5)[1]


if __name__ == '__main__':
    require_private()
    with tempfile.TemporaryDirectory() as tmp:
        run(sys.argv[1], Path(tmp))
