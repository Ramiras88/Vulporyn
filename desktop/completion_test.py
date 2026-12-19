"""Run on an isolated non-input Windows desktop with disposable PowerShell sessions."""
import ctypes as c
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import time

import psutil
import win32con as wc
import win32gui as g
import win32process as wp
from workspaces_test import Gui, require_private, u, wait


def exercise(exe, root):
    env = os.environ.copy()
    for key in ('APPDATA', 'LOCALAPPDATA', 'USERPROFILE', 'HOME', 'VULPORYN_TEST_DIR', 'TEMP', 'TMP', 'TMPDIR'):
        env[key] = str(root)
    env['POWERSHELL_TELEMETRY_OPTOUT'] = '1'
    env['POWERSHELL_UPDATECHECK'] = 'Off'
    p = subprocess.Popen([str(exe), *sys.argv[2:]], cwd=root, env=env, creationflags=subprocess.CREATE_NO_WINDOW)
    proc = psutil.Process(p.pid)

    def owned(h):
        assert h and p.poll() is None and wp.GetWindowThreadProcessId(h)[1] == p.pid
        return h

    def window(cls='VulporynWindow'):
        found = []
        def visit(h, _):
            if g.GetClassName(h) == cls and wp.GetWindowThreadProcessId(h)[1] == p.pid:
                found.append(h)
        c.windll.kernel32.SetLastError(0)
        try:
            g.EnumWindows(visit, None)
        except g.error as e:
            if e.winerror != 18 or found:
                raise
        return found and found[0]

    def button(number=4451):
        h = u.GetDlgItem(owned(main), number)
        return owned(h) if h and g.IsWindowVisible(h) else None

    def check_mark(mark):
        # The overflow menu is also the accessible representation of hidden tabs.
        g.PostMessage(owned(main), wc.WM_LBUTTONDOWN, 1, (15 << 16) | 25)
        popup = wait(lambda: window('#32768'), 'tab list')
        try:
            menu = g.SendMessage(owned(popup), 0x01E1, 0, 0)
            buf = c.create_unicode_buffer(256)
            assert u.GetMenuStringW(c.c_void_p(menu), 10, buf, len(buf), 0)
            assert buf.value.startswith('1   ' + mark + 'PowerShell'), buf.value
        finally:
            g.PostMessage(owned(main), wc.WM_CANCELMODE, 0, 0)
            wait(lambda: not window('#32768'), 'tab list closing')

    def focus():
        info = Gui(c.sizeof(Gui))
        assert u.GetGUIThreadInfo(wp.GetWindowThreadProcessId(owned(main))[0], c.byref(info))
        return info.focus

    def enter(line):
        for ch in line + '\r':
            g.PostMessage(owned(main), wc.WM_CHAR, ord(ch), 1)

    def read(name):
        path = root / name
        if path.is_file():
            return path.read_bytes().strip()

    def select(index):
        scale = u.GetDpiForWindow(owned(main)) / 96
        pt = round((94 + 153 * index) * scale) | (round(15 * scale) << 16)
        for msg in (wc.WM_LBUTTONDOWN, wc.WM_LBUTTONUP):
            g.SendMessage(owned(main), msg, 0, pt)

    def identity(name):
        enter(f'[IO.File]::WriteAllText("$env:TEMP/{name}", [string]$PID)')
        return int(wait(lambda: read(name), 'PowerShell marker ' + name, 12))

    def run(name, last):
        enter(f'[IO.File]::WriteAllText("$env:TEMP/{name}", "ready"); Start-Sleep -Seconds 11; {last}')
        wait(lambda: read(name), 'start ' + name)

    def notice(label):
        # The two controls become visible in separate SetWindowPos calls.
        h = wait(lambda: button(4452) and button(), 'missing ' + label, 16)
        assert g.GetWindowText(h) == label + ' · Перейти', g.GetWindowText(h)
        assert focus() == main and button(4452), 'focus stolen or no close button'
        x, y, right, bottom = g.GetWindowRect(h)
        client = g.ClientToScreen(main, (0, 0))
        scale = u.GetDpiForWindow(main) / 96
        assert abs((y-client[1])/scale - 40) <= 1 and abs((bottom-y)/scale - 38) <= 1
        if os.environ.get('VP_TOAST_PROOF') == '1':
            # Only these two controls, never the terminal or input desktop.
            import win32ui
            from PIL import Image
            proof = Image.new('RGB', (round(255 * scale), bottom-y), '#101421')
            for child in (h, button(4452)):
                left, _, end, _ = g.GetWindowRect(child)
                dc = g.GetDC(child)
                src = win32ui.CreateDCFromHandle(dc)
                dst = src.CreateCompatibleDC()
                bitmap = win32ui.CreateBitmap()
                bitmap.CreateCompatibleBitmap(src, end-left, bottom-y)
                old = dst.SelectObject(bitmap)
                try:
                    assert u.PrintWindow(child, dst.GetSafeHdc(), 3)
                    image = Image.frombytes('RGB', (end-left, bottom-y), bitmap.GetBitmapBits(True), 'raw', 'BGRX')
                    proof.paste(image, (left-x, 0))
                finally:
                    dst.SelectObject(old)
                    dst.DeleteDC()
                    g.ReleaseDC(child, dc)
                    g.DeleteObject(bitmap.GetHandle())
            proof.save(Path.cwd() / ('toast-ok.png' if label.startswith('Команда') else 'toast-error.png'))
        return h

    try:
        main = wait(window, 'Vulporyn shell')
        wait(lambda: focus() == main, 'shell focus')
        time.sleep(1.6)
        first = identity('first')
        run('started', 'Write-Output vp-private-marker')
        g.SendMessage(main, wc.WM_COMMAND, 201, 0)
        time.sleep(1.6)
        second = identity('second')
        assert first != second and not button()
        go = notice('Команда завершена')
        check_mark('✓  ')
        assert identity('still') == second, 'changed tab without consent'
        g.SendMessage(owned(go), wc.BM_CLICK, 0, 0)
        wait(lambda: not button() and focus() == main, 'follow completion')
        assert identity('follow') == first
        check_mark('')
        print('PASS success, privacy, no automatic switch, correct tab on click')
        run('failed', 'Write-Error vp-private-error')
        g.SendMessage(main, wc.WM_COMMAND, 50024, 0)
        select(1)
        notice('Ошибка команды')
        t = time.monotonic()
        wait(lambda: not button(), 'expire', 7)
        elapsed = time.monotonic()-t
        assert 4.5 < elapsed < 6.5 and identity('after') == second
        check_mark('!  ')
        select(0)
        check_mark('')
        enter('echo forbidden > blocked')
        time.sleep(.25)
        g.SendMessage(main, wc.WM_COMMAND, 50024, 0)
        assert identity('unlock') == first and not (root/'blocked').exists()
        print('PASS error, timeout', round(elapsed, 2), 'seconds, lock retained and no replay')
        run('dismiss', 'Write-Output ok')
        select(1)
        notice('Команда завершена')
        g.SendMessage(button(4452), wc.BM_CLICK, 0, 0)
        wait(lambda: not button(), 'dismiss')
        assert identity('stay') == second and not button()
        check_mark('✓  ')
        select(0)
        check_mark('')
        print('PASS dismissal without navigation')
        g.SendMessage(main, wc.WM_COMMAND, 202, 0)  # second pane, same page
        time.sleep(1.6)
        right = identity('right')
        assert right not in (first, second)
        run('disconnect', '& $env:ComSpec /d /c exit 255')
        # A separate submission in the same shell: no native command resets LASTEXITCODE.
        enter('[IO.File]::WriteAllText("$env:TEMP/previous", [string]$LASTEXITCODE); '
              'Start-Sleep -Seconds 11; [IO.File]::WriteAllText("$env:TEMP/done", [string]$LASTEXITCODE)')
        g.PostMessage(owned(main), wc.WM_COMMAND, 204, 0)  # switch panes after the queued Return
        assert identity('left') == first
        select(1)
        assert wait(lambda: read('previous'), 'native exit', 15) == b'255'
        check_mark('')
        assert not button(), 'native exit 255 must stay silent'
        go = notice('Команда завершена')
        assert read('done') == b'255', 'early notice or changed LASTEXITCODE'
        print('PASS native 255 silent, next PowerShell success notified without changing LASTEXITCODE')
        # Move the active page ahead of the target while the toast is visible.
        scale = u.GetDpiForWindow(main) / 96
        for msg, x in [(wc.WM_LBUTTONDOWN, 248), (wc.WM_MOUSEMOVE, 94), (wc.WM_LBUTTONUP, 94)]:
            pos = round(x * scale) | (round(15 * scale) << 16)
            g.SendMessage(owned(main), msg, int(msg != wc.WM_LBUTTONUP), pos)
        check_mark('')
        g.SendMessage(owned(go), wc.BM_CLICK, 0, 0)
        assert identity('target') == right, 'wrong side after reordering'
        print('PASS exact split target after tab reorder')
    finally:
        if p.poll() is None:
            children = proc.children(recursive=True)
            p.terminate()
            p.wait(timeout=5)
            psutil.wait_procs(children, timeout=4)


if __name__ == '__main__':
    require_private()
    with tempfile.TemporaryDirectory() as d:
        exercise(Path(sys.argv[1]).resolve(strict=True), Path(d))
