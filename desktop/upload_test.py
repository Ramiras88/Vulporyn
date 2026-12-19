"""Run from desktop with python -B upload_test.py [path/to/vulporyn.exe]."""
import ctypes as C
from ctypes import wintypes as W
import hashlib
import os
from pathlib import Path
import struct
import subprocess
import sys
import time

import win32api
import psutil
from ssh_manager_test import capture
import win32con as wc
import win32gui as g
from ssh_manager_test import App, children, wait, windows
from upload_fixture import fixture

UPLOAD = 'VulporynUpload'
START = ('загрузить', 'отправить', 'начать', 'передать', 'upload', 'start')
CANCEL = ('отмен', 'останов', 'cancel', 'stop')
DONE = ('закрыть', 'готово', 'close', 'done', 'ok', 'ок')
SKIP = ('пропуст', 'не замен', 'нет', 'skip', 'no')


def drop(hwnd, paths):
    """Post a movable Unicode DROPFILES; the recipient calls DragFinish."""
    kernel = C.WinDLL('kernel32', use_last_error=True)
    user = C.WinDLL('user32', use_last_error=True)
    kernel.GlobalAlloc.argtypes = [W.UINT, C.c_size_t]
    kernel.GlobalAlloc.restype = W.HGLOBAL
    kernel.GlobalLock.argtypes = [W.HGLOBAL]
    kernel.GlobalLock.restype = C.c_void_p
    kernel.GlobalUnlock.argtypes = kernel.GlobalFree.argtypes = [W.HGLOBAL]
    kernel.GlobalFree.restype = W.HGLOBAL
    user.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    _, _, width, height = g.GetClientRect(hwnd)
    names = '\0'.join(str(p.resolve(strict=True)) for p in paths) + '\0\0'
    data = struct.pack('<IiiII', 20, width // 2, height // 2, 0, 1) + names.encode('utf-16le')
    handle = kernel.GlobalAlloc(0x42, len(data))
    if not handle:
        raise C.WinError(C.get_last_error())
    try:
        ptr = kernel.GlobalLock(handle)
        if not ptr:
            raise C.WinError(C.get_last_error())
        C.memmove(ptr, data, len(data))
        kernel.GlobalUnlock(handle)
        if not user.PostMessageW(hwnd, wc.WM_DROPFILES, handle, 0):
            raise C.WinError(C.get_last_error())
    except BaseException:
        kernel.GlobalFree(handle)
        raise


class UploadApp(App):
    def __init__(self, exe, f, *, bundled=False):
        env = os.environ.copy()
        for name in ('VULPORYN_TEST_DIR', 'USERPROFILE', 'HOME', 'APPDATA', 'LOCALAPPDATA', 'TEMP', 'TMP'):
            env[name] = str(f.app)
        env.pop('SSH_AUTH_SOCK', None)
        args = [str(exe), '--cmd']
        if bundled:
            args.append('--bundled-ssh')
            env['PATH'] = str(Path(os.environ['SystemRoot']) / 'System32')
        self.p = subprocess.Popen(args, env=env, cwd=f.app)
        try:
            self.h = wait(lambda: windows(self.p.pid, 'VulporynWindow'), 'terminal')[0]
        except BaseException:
            self.p.kill()
            self.p.wait()
            raise

    def password(self,f):
        def dialogs():
            return [w for proc in psutil.Process(self.p.pid).children(recursive=True) if proc.name().lower()=='vulporyn.exe' for w in windows(proc.pid,'#32770')]
        dlg=wait(dialogs,'password UI',9)[0]
        fields=[w for w in children(dlg) if g.GetClassName(w).lower()=='edit' and g.GetWindowLong(w,-16)&32]
        assert len(fields)==1
        g.SendMessage(fields[0],12,0,f.password);g.PostMessage(dlg,273,1,0)
        wait(lambda:not g.IsWindow(dlg),'password dismissal')

    def connect(self, f,auth=2):
        m = self.manager(2)
        def field(i, value):
            g.SendMessage(g.GetDlgItem(m, i), wc.WM_SETTEXT, 0, value)

        g.SendMessage(m, wc.WM_COMMAND, 102, 0)
        field(201, 'Upload demo')
        field(202, f'{f.user}@127.0.0.1:{f.port}')
        field(203, 'Local')
        combo = g.GetDlgItem(m, 204)
        g.SendMessage(combo, wc.CB_SETCURSEL, auth, 0)
        g.SendMessage(m, wc.WM_COMMAND, (wc.CBN_SELCHANGE << 16) | 204, combo)
        if auth==2:field(205, f.key)
        g.SendMessage(m, wc.WM_COMMAND, 222, 0)
        g.PostMessage(m, wc.WM_COMMAND, 208, 0)
        wait(lambda: any(g.GetDlgCtrlID(h) == 101 for h in children(m)), 'save profile')
        field(101, 'Upload demo')
        wait(lambda: g.SendMessage(g.GetDlgItem(m, 104), wc.LB_GETCOUNT, 0, 0) == 1, 'profile list')
        g.PostMessage(g.GetDlgItem(m, 101), wc.WM_KEYDOWN, wc.VK_RETURN, 0)
        if auth==1:self.password(f)
        wait(lambda: f.ready.is_set() and not windows(self.p.pid, 'VulporynSSH'), 'SSH PTY', 15)

    def start(self, paths):
        assert not windows(self.p.pid, UPLOAD)
        drop(self.h, paths)
        dialog = wait(lambda: windows(self.p.pid, UPLOAD), 'drop did not open upload')[0]
        edits = wait(lambda: [h for h in children(dialog) if g.GetClassName(h).lower() == 'edit'
                              and not g.GetWindowLong(h, wc.GWL_STYLE) & wc.ES_READONLY], 'destination')
        assert len(edits) == 1, 'expected one destination Edit'
        assert not g.IsWindowEnabled(g.GetDlgItem(dialog,302))
        assert g.SendMessage(edits[0], wc.WM_SETTEXT, 0, '/target')
        if len(paths)>1:capture(dialog,'upload-review')
        click(dialog, START)
        return dialog

    def finish(self, dialog, conflict=False, cancelling=False):
        def finished():
            for box in windows(self.p.pid, '#32770'):
                if cancelling and any(g.GetDlgCtrlID(h) == wc.IDYES for h in children(box)):
                    g.PostMessage(box, wc.WM_COMMAND, wc.IDYES, 0)
                elif conflict:
                    click(box, SKIP + DONE + CANCEL)
                else:
                    raise AssertionError('unexpected message: ' + g.GetWindowText(box))
                wait(lambda: not g.IsWindow(box), 'confirmation still open')
            if not g.IsWindow(dialog):
                return True
            if conflict and button(dialog, SKIP):
                click(dialog, SKIP)
            elif button(dialog, DONE):
                click(dialog, DONE)
                wait(lambda: not g.IsWindow(dialog), 'upload not dismissed')
                return True
            return False
        wait(finished, 'upload did not finish', 90)

    def close(self):
        # PTY disconnect can precede release of the fixture's working directory.
        clients = psutil.Process(self.p.pid).children(recursive=True) if self.p.poll() is None else []
        for dlg in windows(self.p.pid, UPLOAD):
            g.PostMessage(dlg, wc.WM_CLOSE, 0, 0)
        super().close()
        self.p.wait(5)
        _, live = psutil.wait_procs(clients, timeout=5)
        assert not live, live


def button(dialog, prefixes):
    for h in children(dialog):
        if g.GetClassName(h).lower() == 'button' and g.IsWindowEnabled(h):
            text = C.create_unicode_buffer(256)
            g.SendMessage(h, wc.WM_GETTEXT, len(text), C.addressof(text))
            caption = text.value.replace('&', '').strip().casefold()
            if caption.startswith(prefixes):
                return h
    return None


def click(dialog, prefixes):
    h = wait(lambda: button(dialog, prefixes), f'button {prefixes}')
    g.PostMessage(h, wc.BM_CLICK, 0, 0)


def tree(root):
    result = {}
    for path in root.rglob('*'):
        name = path.relative_to(root).as_posix()
        if path.is_dir():
            result[name] = None
        else:
            with path.open('rb') as file:
                result[name] = hashlib.file_digest(file, 'sha256').digest()
    return result


def samples(src):
    folder = src / 'Папка с пробелами 漢'
    (folder / 'пусто').mkdir(parents=True)
    (folder / 'zero').touch()
    (folder / '.hidden').write_bytes(b'dotfile')
    hidden = folder / 'hidden.bin'
    hidden.write_bytes(b'\x00\xffhidden')
    win32api.SetFileAttributes(str(hidden), wc.FILE_ATTRIBUTE_HIDDEN)
    assert win32api.GetFileAttributes(str(hidden)) & wc.FILE_ATTRIBUTE_HIDDEN
    small = folder / 'many'
    small.mkdir()
    for n in range(160):
        (small / f'{n:03}.txt').write_bytes(f'строка {n}\r\n'.encode())
    (src / 'отдельный 🦊.txt').write_bytes('こんにちは\n'.encode())
    (src / 'big.bin').write_bytes(os.urandom(8 * 1024 * 1024 + 37))


def run(exe, f):
    src = f.tmp / 'source'
    samples(src)
    expected = tree(src)
    app = UploadApp(exe, f)
    try:
        app.connect(f)
        ts=time.monotonic()
        app.finish(app.start(list(src.iterdir())))
        print('tree entries:',len(expected),'files:',sum(v is not None for v in expected.values()),'bytes:',f.written,'wall inc UI:',round(time.monotonic()-ts,2))
        actual = tree(f.target)
        assert actual == expected, sorted(k for k in actual.keys() | expected.keys()
                                          if k not in actual or k not in expected or actual[k] != expected[k])[:10]
        assert tree(src) == expected, 'drop changed local files'
        print('PASS: SSH profile, multi-drop, nested Unicode, hidden, empty, many small, large bytes')

        cancel = f.tmp / 'cancel.bin'
        with cancel.open('wb') as out:
            out.truncate(32 * 1024 * 1024)
        before = f.written
        f.slow = True
        dialog = app.start([cancel])
        wait(lambda: f.written > before, 'cancel test never wrote data', 15)
        for c in 'test-input'+chr(13):g.PostMessage(app.h,258,ord(c),0)
        wait(f.typed.is_set,'terminal input during upload',3)
        time.sleep(1);center=windows(app.p.pid,'VulporynTransfers')[0]
        capture(center,'upload-progress');g.PostMessage(center,273,501,0)
        wait(lambda:g.GetClientRect(center)[3]>60,'open center')
        g.PostMessage(center,273,511,0)
        app.finish(dialog, cancelling=True)
        time.sleep(.5)
        assert 0 < f.written - before < cancel.stat().st_size, 'not cancelled in flight'
        assert tree(f.target) == expected, 'partial or committed file after cancel'
        f.slow = False
        print('PASS: mid-transfer cancellation and cleanup')

        conflict = f.tmp / 'big.bin'
        conflict.write_bytes(b'never overwrite without confirmation')
        before = f.lookups[b'/target/big.bin']
        app.finish(app.start([conflict]), conflict=True)
        assert f.lookups[b'/target/big.bin'] > before, 'no remote conflict check'
        assert tree(f.target) == expected, 'conflict modified destination or left debris'
        assert list(f.root.iterdir()) == [f.target] and f.ready.is_set()
        print('PASS: existing file preserved; terminal still connected')
        for choice in [313,312]:
            dialog=app.start([conflict]);wait(lambda:g.IsWindowVisible(g.GetDlgItem(dialog,choice)),'conflict')
            if choice==313:capture(dialog,'upload-conflict')
            g.PostMessage(g.GetDlgItem(dialog,choice),wc.BM_CLICK,0,0)
            if choice==312:
                for reply in (wc.IDNO, wc.IDYES):
                    confirm=wait(lambda:windows(app.p.pid,'#32770'),'replace confirmation')[0]
                    assert g.GetWindowText(confirm)=='Подтвердите замену'
                    assert (f.target/'big.bin').read_bytes()==(src/'big.bin').read_bytes()
                    g.PostMessage(confirm,wc.WM_COMMAND,reply,0)
                    wait(lambda:not g.IsWindow(confirm),'replacement confirmation not dismissed')
                    if reply==wc.IDNO:
                        wait(lambda:g.IsWindowEnabled(dialog),'choice not restored')
                        assert (f.target/'big.bin').read_bytes()==(src/'big.bin').read_bytes()
                        g.PostMessage(g.GetDlgItem(dialog,choice),wc.BM_CLICK,0,0)
            app.finish(dialog)
            if choice==313:
                assert (f.target/'big (2).bin').read_bytes()==conflict.read_bytes()
                assert (f.target/'big.bin').read_bytes()==(src/'big.bin').read_bytes()
            else:assert (f.target/'big.bin').read_bytes()==conflict.read_bytes()
        print('PASS: keep both, explicit replace, terminal input during transfer')
        known=f.app/'known_hosts';trusted=known.read_bytes();known.write_bytes(b'')
        before=f.written;app.finish(app.start([cancel]));assert f.written==before and not (f.target/cancel.name).exists() and not known.read_bytes()
        known.write_bytes(trusted);print('PASS: missing trust refused')
    finally:
        app.close()


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Run without -O')
    default = Path(__file__).parent / 'target/win39/release/vulporyn.exe'
    binary = Path(sys.argv[1] if len(sys.argv) > 1 else default).resolve(strict=True)
    with fixture() as server:
        run(binary, server)
    with fixture() as server:
        app=UploadApp(binary,server)
        try:
            app.connect(server,1)
            path=server.tmp/'sample.txt';path.write_bytes(b'sftp password test')
            dlg=app.start([path]);app.password(server);app.finish(dlg)
            assert (server.target/path.name).read_bytes()==path.read_bytes()
            print('PASS: password login for both terminal and SFTP')
        finally:app.close()
