"""Private non-input desktop, disposable loopback and no clipboard use."""
import asyncio
import os
import sys
import time
from pathlib import Path
from panels_test import UploadApp, command, fixture, g, wc, windows, wait, listing, capture, text


def run(exe):
    with fixture() as f:
        src = f.root / 'правки.ini'
        base = '[worker]\nthreads = 4\ntimeout = 30\n# тест\n'
        draft = base.replace('30', '60')
        remote = base.replace('4', '8')
        src.write_bytes(base.encode())
        sent = []
        streams = []
        f.key_probe = lambda process: streams.append((asyncio.get_running_loop(), process))
        f.key_input = lambda data: sent.append(len(data))
        from edit_abi_test import posix_modes
        with posix_modes(src):
            exercise(exe,f,src,base,draft,remote,streams,sent)


def exercise(exe,f,src,base,draft,remote,streams,sent):
        app = UploadApp(exe, f)
        top = None
        def find(cls): return windows(app.p.pid, cls)
        def open_edit():
            nonlocal top
            view = listing(panel, '/', 2)
            g.PostMessage(view, wc.WM_KEYDOWN, wc.VK_END, 1)
            wait(lambda: g.SendMessage(view,0x100c,-1,1)==1, 'focus file')
            g.PostMessage(view, wc.WM_KEYDOWN, wc.VK_F4, 1)
            top = wait(lambda: find('VulporynRemoteEdit'), 'F4 did not open the SFTP text editor', 6)[0]
            wait(lambda:g.IsWindowEnabled(g.GetDlgItem(top,4701)) or 'UTF-8' in text(top,4704), 'open result', 10)
        def put(value):
            g.SendMessage(g.GetDlgItem(top,4701),wc.WM_SETTEXT,0,value.replace('\n','\r\n'))
        def close():
            g.PostMessage(top,wc.WM_CLOSE,0,0)
            wait(lambda:not g.IsWindow(top),'close editor')
        try:
            app.connect(f)
            command(app.h,213)
            panel=wait(lambda:find('VulporynFiles'),'SFTP panel')[0]
            open_edit()
            assert text(top,4701).replace('\r\n','\n')==base
            assert not f.written
            put(draft)
            before=src.stat()
            src.write_bytes(remote.encode())
            os.utime(src,ns=(before.st_atime_ns,before.st_mtime_ns))
            command(top,4702)
            wait(lambda:g.IsWindowVisible(g.GetDlgItem(top,4705)),'no diff',10)
            diff=text(top,4705)
            assert all(x in diff for x in ('threads = 8','threads = 4','timeout = 30','timeout = 60','2','3')) and 'worker' not in diff
            assert not f.written and src.read_bytes()==remote.encode()
            capture(top,'edit-conflict')
            command(top,4703)
            wait(lambda:g.IsWindowVisible(g.GetDlgItem(top,4701)),'back')
            assert text(top,4701).replace('\r\n','\n')==draft
            g.PostMessage(top,wc.WM_CLOSE,0,0)
            ask=wait(lambda:find('#32770'),'dirty close question')[0]
            command(ask,wc.IDNO)
            wait(lambda:not g.IsWindow(ask),'declined discard')
            assert g.IsWindow(top) and src.read_bytes()==remote.encode()
            command(top,4702)
            wait(lambda:g.IsWindowVisible(g.GetDlgItem(top,4705)),'second save must not rebase',10)
            copy=src.with_name(src.name+'.mine')
            copy.write_bytes(b'other draft')
            wait(lambda:g.IsWindowEnabled(g.GetDlgItem(top,4702)),'copy action ready')
            command(top,4702)
            wait(lambda: g.IsWindowEnabled(g.GetDlgItem(top,4702)) and 'изменился' not in text(top,4704), 'occupied copy',10)
            assert copy.read_bytes()==b'other draft' and src.read_bytes()==remote.encode()
            assert g.IsWindowVisible(g.GetDlgItem(top,4705))
            copy.unlink()
            command(top,4702)
            wait(lambda:copy.exists() and 'Копия' in text(top,4704),'copy publication',10)
            assert src.read_bytes()==remote.encode() and copy.read_bytes()==draft.encode()
            close()
            print('PASS unchanged size and timestamp, diff, retained draft, no silent rebase, separate copy')
            listing(panel, '/', 3)
            copy.unlink()
            command(panel,404)
            listing(panel, '/', 2)
            src.write_bytes(b'\xef\xbb\xbf'+base.replace('\n','\r\n').encode())
            open_edit()
            put(draft)
            capture(top,'edit-writing')
            command(top,4702)
            wait(lambda:'Сохранено' in text(top,4704),'normal save',10)
            assert src.read_bytes()==b'\xef\xbb\xbf'+draft.replace('\n','\r\n').encode()
            assert not sent, 'data leaked into PTY'
            print('PASS UTF-8 BOM, CRLF, Cyrillic, no PTY commands')
            put(base)
            count = f.written
            loop, process = streams[0]
            loop.call_soon_threadsafe(process.exit, 1)
            wait(lambda: not f.ready.is_set(), 'end SSH')
            wait(lambda: not g.IsWindowEnabled(g.GetDlgItem(top,4702)), 'save still active')
            command(top,4702)
            wait(lambda: 'закрыт' in text(top,4704), 'editor lost on disconnect')
            assert f.written==count and text(top,4701).replace('\r\n','\n')==base
            g.PostMessage(top,wc.WM_CLOSE,0,0)
            command(wait(lambda:find('#32770'),'discard after disconnect')[0],wc.IDYES)
            wait(lambda:not g.IsWindow(top),'editor closed')
            print('PASS no rebind or write after SSH exit; draft retained')
        finally:
            if top and g.IsWindow(top):
                g.PostMessage(top,wc.WM_CLOSE,0,0)
                time.sleep(.2)
                for h in find('#32770'):
                    if g.GetWindow(h,wc.GW_OWNER)==top:command(h,wc.IDYES)
            app.close()
            wait(lambda:not f.ready.is_set(),'SSH release')


if __name__=='__main__': run(Path(sys.argv[1]).resolve(strict=True))
