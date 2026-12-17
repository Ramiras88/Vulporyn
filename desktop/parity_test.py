"""Disposable Windows sessions only. python -B parity_test.py <exact release exe>"""
import asyncio
import struct
import sys
import time
import unittest
from pathlib import Path

from files_nav_test import focused
from panels_test import (UploadApp, command, fixture, g, wc, windows, wait, text,
                         listing, capture, close_sessions, tree)
from upload_test import drop
from manual_ssh_test import connect, command as ssh_command

EXE = Path(sys.argv.pop(1)).resolve(strict=True)
COMPACT, QUICK_COPY, QUICK_PASTE = 215, 216, 217


def press(h, k):
    g.PostMessage(h, wc.WM_KEYDOWN, k, 1)


def visible(app, cls, timeout=5):
    return wait(lambda: windows(app.p.pid, cls), 'not open: ' + cls, timeout)[0]


def close_panel(h):
    g.PostMessage(h, wc.WM_CLOSE, 0, 0)
    wait(lambda: not g.IsWindow(h), 'panel did not close')


def key_stream(server):
    stream = []
    server.key_probe = lambda proc: stream.extend((asyncio.get_running_loop(), proc))

    def emit(s):
        loop, proc = wait(lambda: stream, 'SSH terminal')
        loop.call_soon_threadsafe(proc.stdout.write, s)
        time.sleep(.28)
    return emit


def pin(a, b):
    with (a.app / 'known_hosts').open('ab') as pins:
        pins.write((b.app / 'known_hosts').read_bytes())


def select_tab(app, number):
    # Synchronous client messages, independent of global modifier state.
    import ctypes as c
    dpi = c.windll.user32.GetDpiForWindow(c.c_void_p(app.h))
    assert dpi > 0
    point = (round(14*dpi/96) << 16) | round((92 + 153*(number-1))*dpi/96)
    g.SendMessage(app.h, wc.WM_LBUTTONDOWN, wc.MK_LBUTTON, point)
    g.SendMessage(app.h, wc.WM_LBUTTONUP, 0, point)


class Parity(unittest.TestCase):
    def test_menu(self):
        # Never send this event to the old EXE: it would invoke the system clipboard.
        if 'Сравнивать файлы по центру'.encode('utf-16le') not in EXE.read_bytes():
            self.fail('unexpected app version; refusing to send a right click')
        from ssh_manager_test import wp
        from files_nav_test import Gui
        import ctypes as c
        with fixture() as a, fixture() as b:
            app=UploadApp(EXE,a)
            received=[]
            a.key_input=received.append
            try:
                app.connect(a)
                def in_menu():
                    info=Gui(c.sizeof(Gui))
                    assert c.windll.user32.GetGUIThreadInfo(wp.GetWindowThreadProcessId(app.h)[0],c.byref(info))
                    return info.flags & 0x10
                for flags in (0, wc.MK_SHIFT):
                    g.PostMessage(app.h, wc.WM_RBUTTONUP, flags, (125<<16)|220)
                    wait(in_menu,'right click: no popup')
                    g.PostMessage(app.h,wc.WM_CANCELMODE,0,0)
                    wait(lambda: not in_menu(),'dismiss menu')
                assert not received
                print('PASS right click menu and Shift+right click: no PTY input')
            finally:
                close_sessions(app,a,b)

    def test_quick(self):
        with fixture() as a, fixture() as b:
            pin(a, b)
            tell_a, tell_b = key_stream(a), key_stream(b)
            src = a.root / 'work'
            src.mkdir()
            (src / 'a b.txt').write_bytes(b'one')
            (src / 'b-skip.txt').write_bytes(b'unchanged')
            (src / 'c.bin').write_bytes(bytes(range(256))*257)
            orig = tree(a.root)
            # Remap the three actions to F6/F7/F8, without injecting global modifiers.
            (a.app / 'keys-v1.bin').write_bytes(struct.pack('<44i', *([0]*41+[wc.VK_F6,wc.VK_F7,wc.VK_F8])))
            app = UploadApp(EXE, a)
            try:
                connect(app, a, ssh_command(a, False))
                tell_a('\r\nuser@source:/work$ ')
                press(app.h, wc.VK_F7)
                q = visible(app, 'VulporynFiles')
                view = listing(q, '/work', 3)
                wait(lambda: focused(q) == view, 'picker focus')
                for key in [wc.VK_INSERT, wc.VK_DOWN, wc.VK_INSERT, wc.VK_UP]:
                    press(view, key)
                wait(lambda: g.SendMessage(view, 0x1032, 0, 0) == 2, 'two marks')
                capture(q, 'win-quick')
                press(view, wc.VK_RETURN)
                wait(lambda: not g.IsWindow(q), 'picker not dismissed')
                app.connect(b)
                tell_b('\r\nuser@target:~/target$ ')
                for answer in (wc.IDNO, wc.IDYES):
                    press(app.h, wc.VK_F8)
                    ask = visible(app, '#32770')
                    review = text(ask, 65535)
                    assert 'Копировать: 2' in review and '/target' in review and '/work' in review, review
                    assert not b.written
                    command(ask, answer)
                    wait(lambda: not g.IsWindow(ask), 'review still open')
                wait(lambda: (b.target / 'c.bin').is_file(), 'missing file', 14)
                assert {x.name: x.read_bytes() for x in b.target.iterdir()} == {
                    k: (src / k).read_bytes() for k in ['a b.txt', 'c.bin']}
                assert tree(a.root) == orig
                print('PASS quick: remapped keys, exact marks, No/Yes, hashes, terminal destination')
            finally:
                close_sessions(app, a, b)

    def test_quick_type_change(self):
        with fixture() as a, fixture() as b:
            pin(a, b)
            tell_a, tell_b = key_stream(a), key_stream(b)
            src = a.root/'work'
            src.mkdir()
            item = src/'chosen'
            item.write_bytes(b'original')
            app = UploadApp(EXE, a)
            try:
                connect(app, a, ssh_command(a, False))
                tell_a('\r\nuser@source:/work$ ')
                command(app.h, QUICK_COPY)
                picker = visible(app, 'VulporynFiles')
                view = listing(picker, '/work', 1)
                wait(lambda: focused(picker) == view, 'picker focus')
                press(view, wc.VK_RETURN)
                wait(lambda: not g.IsWindow(picker), 'picker not dismissed')
                item.unlink()
                item.mkdir()
                (item/'not-selected').write_bytes(b'never send')
                app.connect(b)
                tell_b('\r\nuser@target:/target$ ')
                command(app.h, QUICK_PASTE)
                ask = visible(app, '#32770')
                self.assertIn('/work/chosen', text(ask, 65535))
                self.assertIn(str(b.port), text(ask, 65535))
                command(ask, wc.IDYES)
                wait(lambda: not g.IsWindow(ask), 'review still open')
                wait(lambda: b.written or windows(app.p.pid, '#32770'), 'no refusal', 10)
                self.assertEqual(b.written, 0)
                self.assertEqual(list(b.target.iterdir()), [])
                error = visible(app, '#32770')
                self.assertIn('Тип выбранного объекта изменился', text(error, 65535))
                # A one-button MessageBox may use IDCANCEL for its only OK button.
                g.PostMessage(error, wc.WM_CLOSE, 0, 0)
                wait(lambda: not g.IsWindow(error), 'dismiss refusal')
            finally:
                close_sessions(app, a, b)

    def test_review(self):
        with fixture() as a, fixture() as b:
            tell = key_stream(a)
            probe = a.tmp / 'review-only.txt'
            probe.write_text('review only')
            app = UploadApp(EXE, a)
            try:
                app.connect(a)
                for prompt, expected in [('\r\nuser@source:/target$ ', '/target'),
                                         ('\r\nuser@source:/a/../b$ ', ''),
                                         ('\r\nuser@source:/tmp$ echo /target', '')]:
                    tell(prompt)
                    drop(app.h, [probe])
                    review = visible(app, 'VulporynUpload')
                    assert text(review, 301) == expected, (expected, text(review, 301))
                    close_panel(review)
                assert not a.written and not a.lookups
                print('PASS upload hint only: absolute, ambiguous, typed command, no write')
            finally:
                close_sessions(app, a, b)

    def test_home(self):
        with fixture() as a, fixture() as b:
            tell = key_stream(a)
            (a.target / 'sample').write_bytes(b'test')
            app = UploadApp(EXE,a)
            try:
                app.connect(a)
                tell('\r\nuser@source:~/target$ ')
                command(app.h,213)
                h = visible(app,'VulporynFiles')
                wait(lambda: text(h,401)=='/target' or 'Ошибка' in text(h,408) or not g.IsWindowEnabled(g.GetDlgItem(h,409)), 'home listing')
                assert text(h,401)=='/target', (text(h,401),text(h,408))
                listing(h,'/target',1)
                close_panel(h)
                probe=a.tmp / 'home-probe.txt'
                probe.write_bytes(b'checked home')
                tell('\r\nuser@source:~/target$ ')
                drop(app.h,[probe])
                review=visible(app,'VulporynUpload')
                assert text(review,301)=='~/target' and not a.written
                command(review,302)
                wait(lambda: (a.target/probe.name).is_file(), 'tilde upload')
                assert (a.target/probe.name).read_bytes()==probe.read_bytes()
                print('PASS ~/ resolved by SFTP home only, absolute listing')
            finally:
                close_sessions(app,a,b)

    def test_mc(self):
        with fixture() as a, fixture() as b:
            tell = key_stream(a)
            sample=a.tmp/'from-pc.txt'
            sample.write_bytes(b'probe')
            app=UploadApp(EXE,a)
            try:
                app.connect(a)
                for active,expected in [(0,'/mnt'), (1,'/opt'), (-1,'')]:
                    def title(i,location):
                        name=' '+location+' '
                        if i==active:
                            name='\x1b[46m'+name+'\x1b[44m'
                        return '┌<─'+name+'──────.[^]>┐'
                    # Clamp to the last row, then move up one. No hardcoded terminal height.
                    tell('\x1b[2J\x1b[2;1H\x1b[44m'+title(0,'/mnt')+title(1,'/opt')+
                         '\x1b[0m\x1b[999;1H 1Help 2Menu 3View 4Edit\x1b[1A\ruser@source:/wrong$ ')
                    drop(app.h,[sample])
                    review=visible(app,'VulporynUpload')
                    assert text(review,301)==expected, (active,expected,text(review,301))
                    close_panel(review)
                assert not a.written and not a.lookups
                print('PASS ConPTY: synthetic MC left/right/ambiguous; no subshell fallback')
            finally:
                close_sessions(app,a,b)

    def test_conflicts(self):
        with fixture() as a, fixture() as b:
            pin(a, b)
            for f in (a, b):
                (f.target / 'dir').mkdir()
                for name in ('one.txt', 'two.txt'):
                    (f.target / 'dir' / name).write_bytes(b'old' if f is b else b'incoming')
            (a.target / 'dir' / 'free').write_bytes(b'free')
            (b.target / 'dir' / 'sentinel').write_bytes(b'never touch')
            before = tree(b.root)
            source = tree(a.root)
            app = UploadApp(EXE, a)
            try:
                connect(app, a, ssh_command(a, False))
                app.connect(b)
                def panel(n):
                    select_tab(app, n)
                    command(app.h, 213)
                    h = visible(app, 'VulporynFiles')
                    view = listing(h, '/', 1)
                    self.assertIn(str((a if n == 1 else b).port), text(h, 414))
                    return h, view
                left, view = panel(1)
                press(view, wc.VK_HOME)
                wait(lambda: g.SendMessage(view, 0x1032, 0, 0) == 1, 'source selection')
                g.SendMessage(left, wc.WM_COMMAND, 430, 0)
                right, _ = panel(2)
                self.assertNotEqual(left, right)
                def choose(label):
                    def ready():
                        return next((h for h in windows(app.p.pid, 'VulporynConflict')
                                     if text(h, 603) == label), None)
                    return wait(ready, 'conflict: '+label, 8)
                def begin():
                    wait(lambda: g.IsWindowEnabled(g.GetDlgItem(right,402)) and not g.IsWindowEnabled(g.GetDlgItem(right,409)), 'destination not ready')
                    command(right, 431)
                    confirmation = visible(app, '#32770')
                    for peer in (a, b):
                        self.assertIn(str(peer.port), text(confirmation, 65535))
                    command(confirmation, wc.IDYES)
                    card = choose('Объединить')
                    assert not g.SendMessage(g.GetDlgItem(card, 605), wc.BM_GETCHECK, 0, 0)
                    g.SendMessage(g.GetDlgItem(card, 605), wc.BM_CLICK, 0, 0)
                    command(card, 603)
                    return choose('Заменить')
                card = begin()
                assert tree(b.root) == before
                capture(card, 'win-conflict')
                command(card, 603)
                box = visible(app, '#32770')
                assert tree(b.root) == before
                command(box, wc.IDNO)
                wait(lambda: not g.IsWindow(box), 'declined replace')
                command(card, 604)
                wait(lambda: not g.IsWindow(card) and not g.IsWindowEnabled(g.GetDlgItem(right,409)), 'cancel job')
                assert tree(b.root) == before
                g.SendMessage(app.h, wc.WM_COMMAND, 50012, 0)
                assert (a.app/'compare-center').read_bytes()==b'1'
                card = begin()
                assert '8 Б' in text(card,608) and '3 Б' in text(card,609)
                capture(card,'win-compare')
                g.SendMessage(g.GetDlgItem(card, 605), wc.BM_CLICK, 0, 0)
                command(card, 602)
                d = b.target / 'dir'
                wait(lambda: (d / 'two (1).txt').exists() and (d/'free').exists(), 'both files kept', 12)
                for name in ('one', 'two'):
                    assert (d / (name+'.txt')).read_bytes() == b'old'
                    assert (d / (name+' (1).txt')).read_bytes() == b'incoming'
                assert (d/'sentinel').read_bytes() == b'never touch' and tree(a.root)==source
                wait(lambda: not g.IsWindowEnabled(g.GetDlgItem(right, 409)), 'idle')
                card = begin()
                g.SendMessage(g.GetDlgItem(card, 605), wc.BM_CLICK, 0, 0)
                command(card, 603)
                command(visible(app, '#32770'), wc.IDYES)
                wait(lambda: all((d / k).read_bytes() == b'incoming' for k in ('one.txt','two.txt')), 'replace both', 12)
                assert (d/'sentinel').read_bytes() == b'never touch' and tree(a.root)==source
                print('PASS relay: merge-all, separate file choice, refusal, cancellation, keep both, fresh job, replace')
            finally:
                close_sessions(app, a, b)

    def test_upload_parallel_edit(self):
        with fixture() as a, fixture() as b:
            incoming = a.tmp/'edited.bin'
            incoming.write_bytes(b'upload')
            target = a.target/incoming.name
            target.write_bytes(b'old')
            app = UploadApp(EXE, a)
            try:
                app.connect(a)
                review = app.start([incoming])
                wait(lambda: g.IsWindowVisible(g.GetDlgItem(review, 312)), 'upload conflict')
                command(review, 312)
                box = visible(app, '#32770')
                self.assertIn(incoming.name, text(box, 65535))
                target.write_bytes(b'edited during confirmation')
                command(box, wc.IDYES)
                wait(lambda: not g.IsWindow(box), 'confirmation still open')
                wait(lambda: not g.IsWindow(review) or text(review, 303) == 'Закрыть', 'upload did not settle')
                self.assertEqual(target.read_bytes(), b'edited during confirmation')
                self.assertEqual(list(a.target.iterdir()), [target])
                self.assertEqual(text(review, 306), 'Ошибка передачи')
                self.assertTrue(text(review, 307))
                close_panel(review)
            finally:
                close_sessions(app, a, b)

    def test_cancel_during_replace(self):
        with fixture() as a, fixture() as b:
            incoming = a.root/'item.bin'
            incoming.write_bytes(b'new contents')
            target = a.tmp/'receive'
            target.mkdir()
            existing = target/incoming.name
            existing.write_bytes(b'keep')
            app = UploadApp(EXE, a)
            try:
                app.connect(a)
                command(app.h, 213)
                h = visible(app, 'VulporynFiles')
                view = listing(h, '/', 2)
                g.SendMessage(g.GetDlgItem(h, 407), wc.WM_SETTEXT, 0, str(target))
                press(view, wc.VK_END)
                wait(lambda: g.IsWindowEnabled(g.GetDlgItem(h, 406)), 'download enabled')
                command(h, 406)
                card = visible(app, 'VulporynConflict')
                command(card, 603)
                box = visible(app, '#32770')
                assert 'Заменить' in text(box, 65535)
                center = visible(app, 'VulporynTransfers')
                # Deliver the hub cancellation while the nested modal loop is active.
                g.SendMessage(center, wc.WM_COMMAND, 510, 0)
                command(box, wc.IDYES)
                wait(lambda: not g.IsWindow(card) and g.IsWindowEnabled(view), 'cancelled job still running')
                self.assertEqual(existing.read_bytes(), b'keep')
                self.assertEqual(list(target.iterdir()), [existing])
                self.assertIn('Отменено', text(h, 408))
            finally:
                close_sessions(app, a, b)

    def test_download_conflict(self):
        with fixture() as a, fixture() as b:
            incoming=a.target/'item.bin'
            incoming.write_bytes(b'incoming')
            target=a.tmp/'receive'
            target.mkdir()
            existing=target/'item.bin'
            existing.write_bytes(b'old')
            tell=key_stream(a)
            app=UploadApp(EXE,a)
            try:
                app.connect(a)
                tell('\r\nuser@source:/target$ ')
                command(app.h,213)
                h=visible(app,'VulporynFiles')
                view=listing(h,'/target',1)
                g.SendMessage(g.GetDlgItem(h,407),wc.WM_SETTEXT,0,str(target))
                for decision in (601,603):
                    press(view,wc.VK_HOME)
                    wait(lambda:g.IsWindowEnabled(g.GetDlgItem(h,406)), 'download enabled')
                    command(h,406)
                    card=visible(app,'VulporynConflict')
                    assert existing.read_bytes()==b'old'
                    assert g.IsWindowEnabled(g.GetDlgItem(card,603))
                    command(card,decision)
                    if decision==603:
                        box=visible(app,'#32770')
                        assert existing.read_bytes()==b'old'
                        command(box,wc.IDYES)
                    wait(lambda:not g.IsWindow(card) and g.IsWindowEnabled(view), 'download finish')
                    assert existing.read_bytes()==(b'old' if decision==601 else b'incoming')
                    assert list(target.iterdir())==[existing] and incoming.read_bytes()==b'incoming'
                print('PASS SSH to PC: skip, explicit replace, exact bytes and no stage')
            finally:
                close_sessions(app,a,b)

    def test_close_hidden_transfer(self):
        with fixture() as a, fixture() as b:
            pin(a, b)
            source = b.root/'live.bin'
            source.write_bytes(b'x'*(8*1024*1024))
            b.slow = True
            app = UploadApp(EXE, a)
            try:
                connect(app, a, ssh_command(a, False))
                app.connect(b)
                command(app.h, COMPACT)
                h = visible(app, 'VulporynFiles')
                view = listing(h, '/', 2)
                combo = g.GetDlgItem(h, 425)
                g.SendMessage(combo, wc.CB_SETCURSEL, 1, 0)
                g.PostMessage(h, wc.WM_COMMAND, (wc.CBN_SELCHANGE << 16) | 425, combo)
                right = g.GetDlgItem(h, 422)
                wait(lambda: text(h, 421) == '/' and g.IsWindowEnabled(right), 'same server')
                edit = g.GetDlgItem(h, 421)
                g.SendMessage(edit, wc.WM_SETTEXT, 0, '/target')
                press(edit, wc.VK_RETURN)
                wait(lambda: g.IsWindowEnabled(right) and not g.SendMessage(right, 0x1004, 0, 0), 'empty target')
                press(view, wc.VK_END)
                wait(lambda: g.IsWindowEnabled(g.GetDlgItem(h, 410)), 'copy enabled')
                command(h, 410)
                box = visible(app, '#32770')
                self.assertIn('/target', text(box, 65535))
                command(box, wc.IDYES)
                wait(lambda: b.written > 0, 'copy started')
                select_tab(app, 1)
                self.assertFalse(g.IsWindowVisible(h))
                g.SendMessage(app.h, wc.WM_CLOSE, 0, 0)
                self.assertTrue(g.IsWindow(app.h) and g.IsWindow(h))
                self.assertFalse(g.IsWindowVisible(h), 'inactive panel leaked over tab 1')
                b.slow = False
                wait(lambda: (b.target/source.name).is_file(), 'copy completes in background', 15)
                self.assertEqual(source.read_bytes(), (b.target/source.name).read_bytes())
            finally:
                b.slow = False
                close_sessions(app, a, b)

    def test_recipient_directory(self):
        with fixture() as a, fixture() as b:
            pin(a, b)
            tell = key_stream(a)
            for name in ('old', 'new'):
                (a.root / name).mkdir()
            app = UploadApp(EXE, a)
            try:
                connect(app, a, ssh_command(a, False))
                tell('\r\nuser@source:/old$ ')
                app.connect(b)
                command(app.h, COMPACT)
                h = visible(app, 'VulporynFiles')
                listing(h, '/', 1)
                self.assertIn(str(b.port), text(h, 414))
                tell('\r\nuser@source:/new$ ')
                combo = g.GetDlgItem(h, 425)
                g.SendMessage(combo, wc.CB_SETCURSEL, 0, 0)
                g.PostMessage(h, wc.WM_COMMAND, (wc.CBN_SELCHANGE << 16) | 425, combo)
                wait(lambda: text(h, 421) and g.IsWindowEnabled(g.GetDlgItem(h, 422)), 'right directory')
                self.assertEqual(text(h, 421), '/new')
                self.assertEqual(a.written + b.written, 0)
            finally:
                close_sessions(app, a, b)

    def test_compact(self):
        with fixture() as a, fixture() as b:
            pin(a, b)
            source = a.root / 'данные.txt'
            source.write_bytes(b'copy inside one session')
            app = UploadApp(EXE, a)
            try:
                app.connect(a)
                command(app.h, COMPACT)
                h = visible(app, 'VulporynFiles')
                combo = g.GetDlgItem(h, 425)
                wait(lambda: g.IsWindowVisible(combo), 'twin selector')
                first = listing(h, '/', 2)
                origin = g.ClientToScreen(app.h, (0,30))
                x,y,r,d = g.GetWindowRect(h)
                assert (x,y) == origin and r-x == g.GetClientRect(app.h)[2]
                assert d-y < g.GetClientRect(app.h)[3]*.58 and '→' not in text(h,410)
                assert not b.lookups
                img = capture(h,'win-compact')
                assert max(img.getpixel((img.width*3//4,img.height//2))) < 90, 'white disabled pane'
                # Explicit same-connection selection must still be a separate folder.
                g.SendMessage(combo, wc.CB_SETCURSEL, 0, 0)
                g.PostMessage(h, wc.WM_COMMAND, (wc.CBN_SELCHANGE << 16) | 425, combo)
                wait(lambda: text(h,421)=='/' and g.IsWindowEnabled(g.GetDlgItem(h,422)), 'same host right')
                edit = g.GetDlgItem(h,421)
                g.SendMessage(edit,wc.WM_SETTEXT,0,'/target')
                press(edit,wc.VK_RETURN)
                wait(lambda: g.IsWindowEnabled(g.GetDlgItem(h,422)) and g.SendMessage(g.GetDlgItem(h,422),0x1004,0,0)==0, 'right /target')
                assert text(h,401)=='/' and text(h,421)=='/target' and not b.lookups
                press(first,wc.VK_END)
                wait(lambda:g.IsWindowEnabled(g.GetDlgItem(h,410)), 'copy enabled')
                command(h,410)
                ask=visible(app,'#32770')
                assert '/target' in text(ask,65535) and not a.written
                command(ask,wc.IDYES)
                dest = a.target / source.name
                wait(lambda:dest.is_file() and g.IsWindowEnabled(first) and
                     g.SendMessage(g.GetDlgItem(h,422),0x1004,0,0)==1, 'same server published and refreshed')
                assert source.read_bytes()==dest.read_bytes()==b'copy inside one session' and not b.lookups
                capture(h,'win-same-server')
                press(g.GetDlgItem(h,402), wc.VK_ESCAPE)
                wait(lambda: not g.IsWindow(h) and focused(app.h)==app.h, 'return to terminal')
                print('PASS compact: 30 px top, no arrows, terminal space, Escape')
            finally:
                close_sessions(app, a, b)


if __name__ == '__main__':
    unittest.main(verbosity=2)
