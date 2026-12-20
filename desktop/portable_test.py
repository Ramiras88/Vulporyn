"""Private desktop only: portable folder picker, clean PATH and bundled SSH modes."""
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


def picker(exe):
    """After vp_private probe: vp_private portable_test picker (no SSH or clipboard).

    Set VULPORYN_TEST_SCRATCH_ROOT only in the isolated worker environment to
    the absolute D: parent of the disposable run directory. Run from ST inside
    that parent, with the extracted executable and all test state under ST.
    """
    from workspaces_test import require_private
    require_private()
    parent = Path(os.environ['VULPORYN_TEST_SCRATCH_ROOT'])
    root = Path.cwd()
    if (not parent.is_absolute() or parent.drive.upper() != 'D:' or parent == parent.parent
            or parent != parent.resolve(strict=True) or parent not in root.parents
            or root != root.resolve(strict=True) or root != Path(os.environ['ST'])):
        raise ValueError('Expected a disposable run directory under the configured scratch root')
    if (exe.name.lower() != 'vulporyn.exe' or not exe.is_relative_to(root) or not exe.is_file()
            or exe != exe.resolve(strict=True) or (root / 'target').resolve() != root / 'target'):
        raise ValueError('Expected the staged executable and local capture directory')
    for key in ('APPDATA', 'LOCALAPPDATA', 'HOME', 'USERPROFILE', 'TMP', 'TEMP', 'TMPDIR', 'VULPORYN_TEST_DIR'):
        folder = Path(os.environ[key])
        if not folder.is_relative_to(root) or folder != folder.resolve(strict=True) or not folder.is_dir():
            raise ValueError('Expected isolated ' + key)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        exercise_picker(exe, Path(tmp))
    assert not Path(tmp).exists()


def exercise_picker(exe, root):
    import ctypes as c
    import secrets
    from workspaces_test import wp
    from ssh_manager_test import capture, children
    panel = 'VulporynPortable'
    (path, browse, expand, profiles, metadata, appearance, keys, encrypt, password, repeat,
     existing, submit, close, summary, warning, status) = range(4901, 4917)
    local = root / 'settings'
    local.mkdir()
    plain, sealed = root / 'Копия 1', root / 'Копия 2'
    name = 'vulporyn.vp1'
    endpoint = 'lab@host.invalid'
    def field(value):
        return chr(len(value)) + value
    profile = ('VSH3\2\2\3\1' + ''.join(map(field, ('Проба', endpoint, 'Группа',
               str(root / 'not-a-real-key'), ''))) + '\2' + field('north test'))
    (local / 'ssh-profiles.v1').write_bytes(profile.encode('utf-16le'))
    (local / 'ssh-editor-layout').write_bytes(b'wide\n')
    (local / 'log-highlight').write_bytes(b'A')
    def snapshot():
        return {f.relative_to(local): f.read_bytes() for f in local.rglob('*') if f.is_file()}
    original = snapshot()
    env = os.environ.copy()
    for key in ('APPDATA', 'LOCALAPPDATA', 'HOME', 'USERPROFILE', 'TMP', 'TEMP', 'TMPDIR'):
        env[key] = str(root)
    env['VULPORYN_TEST_DIR'] = str(local)
    p = sp.Popen([str(exe), '--cmd'], env=env, cwd=str(root), creationflags=sp.CREATE_NO_WINDOW)
    app = psutil.Process(p.pid)
    child = None

    def unique(proc, cls):
        assert proc.is_running(), 'unexpected process exit'
        found = windows(proc.pid, cls)
        assert len(found) <= 1, 'duplicate window'
        return found[0] if found else None

    def ctrl(i):
        h = g.GetDlgItem(dialog, i)
        assert proc.is_running() and h and wp.GetWindowThreadProcessId(h)[1] == proc.pid
        return h

    def visible(i):
        return g.IsWindowVisible(ctrl(i))

    def checked(i):
        return g.SendMessage(ctrl(i), wc.BM_GETCHECK) == 1

    def click(i):
        h = ctrl(i)
        assert visible(i) and g.IsWindowEnabled(h), i
        g.SendMessage(h, wc.BM_CLICK, 0, 0)

    def text(i):
        assert i in (summary, warning, status)
        buf = c.create_unicode_buffer(512)
        g.SendMessage(ctrl(i), wc.WM_GETTEXT, len(buf), c.addressof(buf))
        return buf.value

    def fill(i, value):
        h = ctrl(i)
        assert visible(i) and g.IsWindowEnabled(h)
        if i != path:
            assert i in (password, repeat) and g.GetWindowLong(h, wc.GWL_STYLE) & wc.ES_PASSWORD
            assert g.SendMessage(h, 0x00d2, 0, 0)  # EM_GETPASSWORDCHAR, never retrieve password text
        assert g.SendMessage(h, wc.WM_SETTEXT, 0, str(value))

    def empty(i):
        return not g.SendMessage(ctrl(i), wc.WM_GETTEXTLENGTH, 0, 0)

    def proof(label):
        assert empty(password) and empty(repeat)
        l, t, r, b = g.GetWindowRect(dialog)
        for h in children(dialog):
            x, y, a, z = g.GetWindowRect(h)
            assert l <= x < a <= r and t <= y < z <= b, g.GetDlgCtrlID(h)
        Path('target').mkdir(exist_ok=True)
        return capture(dialog, 'portable-' + label).size

    def create():
        assert g.IsWindowEnabled(main)
        g.PostMessage(main, wc.WM_COMMAND, 50061, 0)
        h = wait(lambda: unique(app, panel), '50061: missing picker')
        assert g.GetWindow(h, wc.GW_OWNER) == main and not g.IsWindowEnabled(main)
        return h

    def dismissed():
        wait(lambda: not g.IsWindow(dialog) and g.IsWindowEnabled(main), 'restore terminal')

    def copies():
        return [v for v in app.children() if v.name().lower() == exe.name.lower()]

    def open_child():
        nonlocal child
        h = ctrl(existing)
        g.PostMessage(h, wc.BM_CLICK, 0, 0)
        try:
            g.PostMessage(h, wc.BM_CLICK, 0, 0)
        except g.error as e:
            if e.winerror != 1400:  # already dismissed between the two clicks
                raise
        dismissed()
        child, = wait(copies, 'no independent child')
        assert Path(child.exe()).resolve() == exe and child.cmdline()[1:] == ['--portable-open']
        opened = wait(lambda: unique(child, panel), 'missing startup picker')
        assert len(copies()) == 1 and not windows(child.pid, 'VulporynWindow')
        return child, opened

    def shutdown(proc, h):
        kids = proc.children(recursive=True)
        assert not any(v.name().lower() == 'ssh.exe' for v in kids)
        g.PostMessage(h, wc.WM_CLOSE, 0, 0)
        assert proc.wait(10) == 0 and not psutil.wait_procs(kids, timeout=5)[1]

    try:
        main = wait(lambda: unique(app, 'VulporynWindow'), 'main window')
        proc, dialog = app, create()
        assert visible(browse) and visible(summary) and not visible(profiles) and not visible(password)
        assert visible(warning) and 'адреса и логины' in text(warning).lower()
        compact = proof('quick')
        click(expand)
        assert all(checked(i) for i in (profiles, metadata, appearance, keys))
        assert proof('review')[1] > compact[1]
        click(profiles)
        assert not g.IsWindowEnabled(ctrl(metadata)) and not checked(metadata) and not visible(warning)
        click(keys); click(appearance)
        assert not g.IsWindowEnabled(ctrl(submit))
        click(expand)
        assert 'Ничего' in text(summary)
        click(expand)
        assert not any(checked(i) for i in (profiles, appearance, keys))
        click(profiles); click(appearance)
        assert g.IsWindowEnabled(ctrl(metadata)) and checked(metadata)
        click(metadata)
        click(expand)
        assert visible(warning) and 'SSH' in text(summary)
        fill(path, local)  # occupied, never overwrite
        click(submit)
        assert visible(status) and 'не пуста' in text(status) and snapshot() == original
        fill(path, plain)
        click(submit)
        assert 'Копия создана' in text(status)
        click(close); dismissed()
        data = (plain / name).read_bytes()
        assert data[:4] == b'VPP1' and data[36:] == (
            f'VPD1\t1\t0\t1\t2\nH\tПроба\t{endpoint}\t\t0\t0\t0\t\n').encode()
        print('PASS A/B, dependency, empty selection, warning, occupied folder, exact plain subset')

        dialog = create()
        fill(path, sealed)
        click(encrypt)
        assert not visible(warning) and visible(password) and visible(repeat)
        proof('protect')
        token = ' ' + secrets.token_hex(12) + 'ю '
        fill(password, token); fill(repeat, token)
        click(encrypt)
        assert empty(password) and empty(repeat) and visible(warning)
        click(encrypt)
        for first, second in [(token[:5], token[:5]), (token, token[1:]), ('ю' * 513, 'ю' * 513)]:
            fill(password, first); fill(repeat, second); click(submit)
            assert visible(status) and empty(password) and empty(repeat) and not sealed.exists()
        fill(password, token); fill(repeat, token); click(submit)
        assert 'Копия создана' in text(status) and empty(password) and empty(repeat)
        click(close); dismissed()
        blob = (sealed / name).read_bytes()
        assert blob[:4] == b'VPE1' and endpoint.encode() not in blob and token.encode() not in blob
        print('PASS masked confirmation, clear on disable, UTF-8 limits, mismatch, encrypted copy')

        for folder in (sealed, plain):
            proc, dialog = app, create()
            proc, dialog = open_child()
            assert visible(password) and not visible(repeat) and not visible(expand)
            fill(path, folder)
            if folder == sealed:
                proof('open')
                fill(password, token[1:-1]); click(submit)
                assert visible(status) and empty(password) and not windows(proc.pid, 'VulporynWindow')
                assert (sealed / name).read_bytes() == blob and snapshot() == original
                fill(password, token)
            click(submit)
            win = wait(lambda: unique(proc, 'VulporynWindow'), 'startup attach', 12)
            assert not g.IsWindow(dialog) and g.IsWindowEnabled(main)
            g.PostMessage(win, wc.WM_COMMAND, 50022, 0)
            before = blob if folder == sealed else data
            wait(lambda: (folder / name).read_bytes() != before, 'portable-only log save')
            after = (folder / name).read_bytes()
            if folder == plain:
                assert after[36:] == data[36:].replace(b'\t1\t2\n', b'\t2\t2\n', 1)
            else:
                assert after[:4] == b'VPE1' and endpoint.encode() not in after
            shutdown(proc, win)
            assert list(folder.iterdir()) == [folder / name] and snapshot() == original
        if sys.argv[2:] == ['picker', 'mint']:
            # Only the synthetic DATA emitted by portable_smoke.py in LinuxLab.
            source = Path.cwd() / 'mint-fixture' / name
            assert source.resolve() == source and source.stat().st_size < 512
            shared = root / 'Из Linux'
            shared.mkdir()
            payload = source.read_bytes()
            assert payload.startswith(b'VPE1')
            (shared / name).write_bytes(payload)
            for attempt, expected in enumerate(('Тест', 'После Windows')):
                proc, dialog = app, create()
                proc, dialog = open_child()
                fill(path, shared)
                fill(password, '  тест 🐾 fixture  ')
                click(submit)
                win = wait(lambda: unique(proc, 'VulporynWindow'), 'Mint attach', 12)
                assert 'Переносная папка' in g.GetWindowText(win)
                g.PostMessage(win, wc.WM_KEYDOWN, wc.VK_F9, 1)
                manager = wait(lambda: unique(proc, 'VulporynSSH'), 'imported F9')
                assert g.SendMessage(g.GetDlgItem(manager, 104), wc.LB_GETCOUNT, 0, 0) == 1
                g.PostMessage(g.GetDlgItem(manager, 101), wc.WM_KEYDOWN, wc.VK_F2, 1)
                wait(lambda: any(g.GetDlgCtrlID(w) == 210 for w in children(manager)), 'edit copied host')
                for cid, value in ((201, expected), (202, 'ops@example.invalid'), (203, 'QA')):
                    buf = c.create_unicode_buffer(256)
                    g.SendMessage(g.GetDlgItem(manager, cid), wc.WM_GETTEXT, len(buf), c.addressof(buf))
                    assert buf.value == value, cid
                assert not g.IsWindowEnabled(g.GetDlgItem(manager, 204))
                if not attempt:
                    g.SendMessage(g.GetDlgItem(manager, 201), wc.WM_SETTEXT, 0, 'После Windows')
                g.PostMessage(g.GetDlgItem(manager, 209 if attempt else 208), wc.BM_CLICK, 0, 0)
                wait(lambda: any(g.GetDlgCtrlID(w) == 101 for w in children(manager)), 'return to list')
                g.PostMessage(manager, wc.WM_CLOSE, 0, 0)
                wait(lambda: not g.IsWindow(manager), 'manager dismissed')
                shutdown(proc, win)
                new = (shared / name).read_bytes()
                assert (new == payload) == bool(attempt) and new.startswith(b'VPE1')
                assert b'example.invalid' not in new and snapshot() == original
                payload = new
            print('PASS Mint sealed -> Windows picker, F9, F2, encrypted profile edit, cold reopen')
        proc, dialog = app, create()
        proc, dialog = open_child()
        fill(path, root / 'missing')
        click(submit)
        assert visible(status) and not windows(proc.pid, 'VulporynWindow') and not (root / 'missing').exists()
        g.PostMessage(ctrl(password), wc.WM_KEYDOWN, wc.VK_ESCAPE, 1)
        wait(lambda: not proc.is_running(), 'cancelled startup must exit without opening a terminal')
        proc, dialog = app, create()
        g.PostMessage(ctrl(path), wc.WM_KEYDOWN, wc.VK_ESCAPE, 1)
        dismissed()
        shutdown(app, main)
        assert snapshot() == original
        print('PASS one child per open, exact password including spaces, plain/encrypted writes, local unchanged, Esc')
    finally:
        for v in (child, app):
            if v and v.is_running():
                kids = v.children(recursive=True)
                v.terminate()
                v.wait(5)
                psutil.wait_procs(kids, timeout=5)
        p.wait(5)


if __name__ == '__main__':
    assert __debug__ and os.environ.get('VULPORYN_TEST_DIR')
    if sys.argv[2:] in (['picker'], ['picker', 'mint']):
        picker(Path(sys.argv[1]).resolve(strict=True))
        raise SystemExit(0)
    if 'loopback' in sys.argv[2:]:
        for mode in ('manual', 'profile', 'password'):
            loopback(Path(sys.argv[1]).resolve(), mode)
        raise SystemExit(0)
    kinds = ['powershell.exe', 'cmd.exe']
    if (Path(os.environ['ProgramFiles'])/'PowerShell/7/pwsh.exe').is_file():
        kinds.append('pwsh.exe')
    for kind in kinds:
        check(Path(sys.argv[1]).resolve(), kind, 'portable' in sys.argv[2:])
