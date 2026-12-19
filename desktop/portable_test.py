"""Private desktop only. Exercise a clean PATH in real terminal children."""
import os
import subprocess as sp
import sys
import time
from pathlib import Path
import psutil
import tempfile
import win32con as wc
import win32gui as g
from ssh_manager_test import windows, wait


def send(hwnd, line):
    for char in line + '\r':
        g.PostMessage(hwnd, wc.WM_CHAR, ord(char), 0)


def check(exe, kind, portable):
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        env = os.environ.copy()
        for k in ('USERPROFILE','APPDATA','LOCALAPPDATA','HOME','VULPORYN_TEST_DIR','TMP','TEMP'):
            env[k] = tmp
        sys32 = Path(env['SYSTEMROOT']) / 'System32'
        env['PATH'] = str(sys32)
        argv = [str(exe)] + (['--cmd'] if kind == 'cmd.exe' else [])
        if kind == 'powershell.exe':
            argv.append('--windows-powershell')
        if portable:
            argv.append('--bundled-ssh')
        p = sp.Popen(argv, cwd=tmp, env=env, creationflags=sp.CREATE_NO_WINDOW)
        proc = psutil.Process(p.pid)
        shell = None
        try:
            h = wait(lambda: windows(p.pid, 'VulporynWindow'), 'window')[0]
            shell = wait(lambda: next((c for c in proc.children(recursive=True) if c.name().lower()==kind), None), kind)
            time.sleep(.8 if kind == 'cmd.exe' else 2.5)
            if kind == 'cmd.exe':
                line = 'chcp 65001 >nul & where.exe ssh > result.txt & ssh -V >> result.txt 2>&1 & echo done > end.txt'
            else:
                line = "try { (Get-Command ssh -CommandType Application -ErrorAction Stop).Source; ssh -V 2>&1 } catch { $_.Exception.GetType().Name }"
                line = "& { " + line + " } | Out-File -Encoding utf8 result.txt; 'done' | Out-File end.txt"
            send(h, line)
            wait(lambda: (folder/'end.txt').exists(), 'PTY marker', 14)
            data = (folder/'result.txt').read_bytes().decode('utf-8-sig', 'replace')

            assert 'OpenSSH_for_Windows_' in data, (kind, 'ssh -V failed', data[:100])
            expected = (exe.parent if portable else sys32) / 'OpenSSH' / 'ssh.exe'
            assert Path(data.splitlines()[0].strip()) == expected, (kind, data[:140])
            print('PASS', kind, 'clean PATH', 'bundled' if portable else 'inbox', 'ssh -V')
            send(h, 'exit')
            shell.wait(8)
            if g.IsWindow(h):
                g.PostMessage(h, wc.WM_CLOSE, 0, 0)
            assert p.wait(8) == 0
        finally:
            if p.poll() is None:
                kids = proc.children(recursive=True)
                if shell and shell.is_running():
                    shell.terminate()
                try:
                    p.wait(3)
                except sp.TimeoutExpired:
                    p.kill(); p.wait(5)
                psutil.wait_procs(kids, timeout=4)


def loopback(exe, mode):
    from upload_fixture import fixture
    from upload_test import UploadApp
    from manual_ssh_test import command, review, destination
    with fixture() as f:
        path = f.tmp / 'проверка SFTP.bin'
        path.write_bytes(bytes(range(256)) * 129)
        app = UploadApp(exe, f, bundled=True)
        root = psutil.Process(app.p.pid)
        try:
            if mode == 'manual':
                # Exercise the reported syntax, but only with disposable keys and loopback.
                wait(lambda: any(p.name().lower()=='cmd.exe' for p in root.children()), 'CMD')
                cfg = command(f, False)[1]
                # Only the command line should be able to supply the login and port.
                config = Path(cfg)
                config.write_text('\n'.join(l for l in config.read_text('ascii').splitlines()
                                            if not l.strip().startswith(('User ', 'Port '))) + '\n', 'ascii')
                send(app.h, sp.list2cmdline(['ssh', '-F', cfg, f'{f.user}@127.0.0.1', f'-p{f.port}']))
                wait(f.ready.is_set, 'manual login', 12)
                time.sleep(.35)  # let the app's short manual-child hover cache expire
            else:
                app.connect(f, 1 if mode == 'password' else 2)
            matches = [p for p in root.children(recursive=True) if p.name().lower() == 'ssh.exe']
            assert len(matches) == 1 and Path(matches[0].exe()) == exe.parent/'OpenSSH'/'ssh.exe'
            if mode == 'manual':
                dialog = review(app, f, path)
                destination(dialog)
            else:
                dialog = app.start([path])
                if mode == 'password':
                    app.password(f)
            app.finish(dialog)
            assert (f.target/path.name).read_bytes() == path.read_bytes()
            print('PASS bundled client:', mode, 'PTY and byte-checked SFTP', f.written)
        finally:
            app.close()
    assert not f.tmp.exists()


if __name__ == '__main__':
    assert __debug__ and os.environ.get('VULPORYN_TEST_DIR')
    if 'loopback' in sys.argv[2:]:
        for mode in ('manual', 'profile', 'password'):
            loopback(Path(sys.argv[1]).resolve(), mode)
        raise SystemExit(0)
    kinds = ['powershell.exe', 'cmd.exe']
    if (Path(os.environ['ProgramFiles'])/'PowerShell/7/pwsh.exe').is_file():
        kinds.append('pwsh.exe')
    for kind in kinds:
        check(Path(sys.argv[1]).resolve(), kind, 'portable' in sys.argv[2:])
