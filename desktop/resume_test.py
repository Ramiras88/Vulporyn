"""Private non-input desktop runner only. Disposable loopback."""
from upload_test import UploadApp, fixture, wait, windows, g, Path, sys, time
from ssh_manager_test import capture
import os


def run(exe, case):
    with fixture() as f:
        app = UploadApp(exe, f)
        center = None
        try:
            import asyncio
            streams=[]
            f.key_probe=lambda p:streams.append((asyncio.get_running_loop(),p))
            app.connect(f)
            paths = [f.tmp / x for x in ('first.txt', 'архив.bin', 'last.txt')]
            for path, size in zip(paths, (31, 4194417, 27)):
                path.write_bytes(os.urandom(size))
            cut = None
            offsets = []
            def interrupt(channel, offset, data):
                nonlocal cut
                if channel is cut:
                    return True
                if not cut and offset >= 1048576:
                    cut = channel
                    channel.get_connection().abort()
                    return True
                if cut:
                    offsets.append(offset)
                return False
            f.interrupt = interrupt
            second = []
            if case == 'twice':
                def cut_read(chan, offset, size):
                    if not second:
                        second.append(chan)
                        chan.get_connection().abort()
                    return chan is second[0]
                f.interrupt_read = cut_read
            dialog = app.start(paths)
            center = wait(lambda: windows(app.p.pid, 'VulporynTransfers'), 'hub')[0]
            title = lambda: g.GetWindowText(center)
            wait(lambda: cut, 'no dropped connection', 12)
            wait(lambda: 'Продолжить' in title(), 'missing controlled resume after dropped transport', 7)
            assert g.GetClientRect(center)[2:] == (356, 144)
            assert f.ready.is_set() and not (f.target / paths[1].name).exists()
            part, = f.target.glob('*.part')
            n = part.stat().st_size
            assert 0 < n < paths[1].stat().st_size and part.read_bytes() == paths[1].read_bytes()[:n]
            first = (f.target / paths[0].name).stat().st_mtime_ns
            offsets.clear()
            if case in ('rebind', 'rebind_lock'):
                loop, process = streams[0]
                loop.call_soon_threadsafe(process.exit, 1)
                wait(lambda: not f.ready.is_set(), 'PTY lost')
                time.sleep(.8)
                assert 'Продолжить' in title(), 'paused job lost with terminal'
                g.SendMessage(center, 514, 0, (118 << 16) | 290)
                time.sleep(.35)
                assert not offsets and 'Продолжить' in title(), 'no matching live SSH'
                manager = app.manager(2)
                field = g.GetDlgItem(manager, 101)
                g.SendMessage(field,12,0,'Upload demo')
                wait(lambda:g.SendMessage(g.GetDlgItem(manager,104),395,0,0)==1, 'profile')
                g.PostMessage(field,256,13,1)
                wait(lambda:f.ready.is_set() and not windows(app.p.pid,'VulporynSSH'),'new session', 10)
                if case == 'rebind_lock':
                    g.SendMessage(app.h, 273, 50024, 0)
                    g.SendMessage(center, 514, 0, (118 << 16) | 290)
                    time.sleep(.5)
                    assert not offsets and 'Продолжить' in title() and part.stat().st_size == n
                    g.SendMessage(app.h, 273, 50024, 0)
                    print('PASS locked matching SSH refused resume; unlock alone must not restart it')
            if case == 'resume':
                capture(center, 'resume-card')
                g.SendMessage(center, 514, 0, (118 << 16) | 39)
                wait(lambda: g.GetClientRect(center)[2:] == (390,262), 'details and queue')
                capture(center, 'resume-details')
                g.SendMessage(center, 514, 0, (236 << 16) | 39)
                wait(lambda: g.GetClientRect(center)[2] == 356, 'compact')
            if case in ('part','badrestart'):
                with part.open('r+b') as out:
                    out.seek(n // 2); out.write(b'bad data')
            if case == 'target':
                (f.target / paths[1].name).write_bytes(b'other')
            if case in ('source','restart'):
                paths[1].write_bytes(b'new version')
            time.sleep(.25)
            assert not offsets, 'automatic writes before approval'
            y = 236 if g.GetClientRect(center)[2] == 390 else 118
            g.SendMessage(center, 514, 0, (y << 16) | 290)
            if case == 'twice':
                wait(lambda:second and 'Продолжить' in title(), 'second interruption')
                time.sleep(.25)
                assert not offsets and part.stat().st_size==n
                g.SendMessage(center,514,0,(118<<16)|290)
            if case in ('restart','badrestart'):
                wait(lambda: 'измен' in title() or 'совпа' in title(), 'changed')
                g.PostMessage(center,514,0,(118<<16)|290)
                ask=wait(lambda:windows(app.p.pid,'#32770'), 'restart confirmation')[0]
                assert 'заново' in g.GetWindowText(ask) and not offsets
                g.PostMessage(ask,273,6,0)
                wait(lambda:not g.IsWindow(dialog), 'restart', 9)
                assert offsets[0]==0 and (f.target / paths[1].name).read_bytes()==paths[1].read_bytes()
                assert (f.target / paths[0].name).stat().st_mtime_ns==first and (f.target / paths[2].name).exists()
                print('PASS explicit', case, 'remaining objects only')
            elif case in ('part','source','target'):
                wait(lambda: 'измен' in title() or 'совпа' in title(), 'no safe refusal', 12)
                assert not offsets and part.exists()
                if case == 'target': assert (f.target / paths[1].name).read_bytes() == b'other'
                else: assert not (f.target / paths[1].name).exists()
                g.SendMessage(center, 273, 510, 0)
                wait(lambda: not g.IsWindow(dialog), 'cancel refusal')
                print('PASS', case, 'blocked, no writes')
            else:
                wait(lambda: not g.IsWindow(dialog), 'resume did not finish: '+title(), 25)
                assert offsets and offsets[0] == n, (n, offsets[:2])
                assert (f.target / paths[0].name).stat().st_mtime_ns == first
                for p in paths: assert (f.target / p.name).read_bytes() == p.read_bytes()
                assert not list(f.target.glob('*.part'))
                print('PASS',case,'resumed at', n, 'bytes; exact batch, no replay, no orphan')
        finally:
            if center and g.IsWindow(center): g.PostMessage(center, 273, 510, 0)
            app.close()
            wait(lambda: not f.ready.is_set(), 'SSH release')


def remote(exe, relay):
    from panels_test import command, listing, wc, text
    with fixture() as f:
        src = f.root / 'archive.dat'
        src.write_bytes(os.urandom(4194459))
        dst = f.target if relay else f.tmp / 'download'
        dst.mkdir(exist_ok=True)
        result = dst / src.name
        cut = None
        offsets = []
        def stop(chan, pos, _):
            nonlocal cut
            if chan is cut: return True
            if cut is None and pos >= 1048576:
                cut = chan
                chan.get_connection().abort()
                return True
            if cut is not None: offsets.append(pos)
            return False
        if relay: f.interrupt = stop
        else: f.interrupt_read = stop
        app = UploadApp(exe, f)
        center = None
        try:
            app.connect(f)
            command(app.h, 215 if relay else 213)
            h = wait(lambda: windows(app.p.pid, 'VulporynFiles'), 'panel')[0]
            view = listing(h, '/', 2)
            if relay:
                combo = g.GetDlgItem(h, 425)
                g.SendMessage(combo, wc.CB_SETCURSEL, 0, 0)
                g.PostMessage(h, wc.WM_COMMAND, (wc.CBN_SELCHANGE << 16) | 425, combo)
                right = g.GetDlgItem(h, 422)
                wait(lambda: text(h,421)=='/' and g.IsWindowEnabled(right), 'right root')
                edit = g.GetDlgItem(h,421)
                g.SendMessage(edit,wc.WM_SETTEXT,0,'/target')
                g.PostMessage(edit,wc.WM_KEYDOWN,wc.VK_RETURN,1)
                wait(lambda: g.IsWindowEnabled(right) and g.SendMessage(right,0x1004,0,0)==0, 'target')
            else:
                g.SendMessage(g.GetDlgItem(h,407),wc.WM_SETTEXT,0,str(dst))
            g.PostMessage(view,wc.WM_KEYDOWN,wc.VK_END,1)
            action = 410 if relay else 406
            wait(lambda: g.IsWindowEnabled(g.GetDlgItem(h,action)), 'transfer enabled')
            command(h,action)
            if relay:
                box=wait(lambda:windows(app.p.pid,'#32770'), 'relay confirmation')[0]
                assert '/target' in text(box,65535) and not f.written
                command(box,wc.IDYES)
            center=wait(lambda:windows(app.p.pid,'VulporynTransfers'), 'hub')[0]
            wait(lambda:cut is not None and 'Продолжить' in g.GetWindowText(center), 'resume offered', 12)
            assert not result.exists() and not offsets
            part, = dst.glob('*.part')
            size = part.stat().st_size
            assert 0 < size < src.stat().st_size
            g.SendMessage(center,514,0,(118<<16)|290)
            wait(lambda: result.exists() and g.IsWindowEnabled(view), 'publication', 18)
            assert result.read_bytes()==src.read_bytes() and not part.exists()
            if relay: assert offsets[0]==size
            else: assert offsets[0]==0 and len(offsets)==len(set(offsets))
            print('PASS', 'relay' if relay else 'download', size, 'verified prefix and exact destination')
        finally:
            if center and g.IsWindow(center): command(center,510)
            app.close()
            wait(lambda:not f.ready.is_set(), 'SSH release')


if __name__ == '__main__':
    for case in sys.argv[2:] or ['resume','part','source','target','download','relay','rebind','rebind_lock','restart','badrestart','twice']:
        exe = Path(sys.argv[1]).resolve(strict=True)
        if case in ('download','relay'): remote(exe,case=='relay')
        else: run(exe,case)