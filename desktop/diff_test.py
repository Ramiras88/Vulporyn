"""Run only on the private Win32 desktop. Two disposable loopback roots."""
from pathlib import Path
import sys
from panels_test import (UploadApp, capture, children, command, connect_beside, fixture, g,
                         listing, text, tree, wait, wc, windows)


def run(exe):
    with fixture() as peer, fixture() as src:
        sent = []
        peer.key_input = src.key_input = lambda data: sent.append(len(data))
        with (peer.app / 'known_hosts').open('ab') as pins:
            pins.write((src.app / 'known_hosts').read_bytes())
        base = '[http]\nport = 8080\ntimeout = 15\n\n[database]\npool_size = 10\n\n[logging]\ndebug = true\nformat = "json"\n'
        changed = base.replace('15', '30').replace('10', '25').replace('debug = true\n', '') + 'rotate = "daily"\n'
        local = src.tmp / 'локальный.toml'
        local.write_bytes(changed.encode())
        (src.root / 'app.toml').write_bytes(base.encode())
        (src.target / 'peer.toml').write_bytes(changed.encode())
        (peer.root / 'other.toml').write_bytes(changed.encode())
        original = tree(src.root), tree(peer.root)
        app = UploadApp(exe, peer)
        try:
            app.connect(peer)
            connect_beside(app, src)
            command(app.h, 213)
            panel = wait(lambda: windows(app.p.pid, 'VulporynFiles'), 'missing panel')[0]
            def start():
                view = listing(panel, '/', 2)
                g.PostMessage(view, wc.WM_KEYDOWN, wc.VK_END, 1)
                wait(lambda: g.SendMessage(view, 0x100c, -1, 1) == 1, 'source row')
                g.PostMessage(view, wc.WM_KEYDOWN, wc.VK_F7, 1)
                return wait(lambda: g.FindWindowEx(app.h, 0, 'VulporynDiff', None),
                            'F7 did not open the comparison dock', 4)
            def compare(endpoint, path):
                dock = start()
                wait(lambda: g.IsWindowVisible(dock), 'dock not visible')
                combo = g.GetDlgItem(dock, 4801)
                assert g.SendMessage(combo, wc.CB_GETCOUNT, 0, 0) == 3
                assert g.SendMessage(combo, wc.CB_SETCURSEL, endpoint, 0) == endpoint
                g.SendMessage(dock, wc.WM_COMMAND, (wc.CBN_SELCHANGE << 16) | 4801, combo)
                g.SendMessage(g.GetDlgItem(dock, 4802), wc.WM_SETTEXT, 0, str(path))
                command(dock, 4803)
                wait(lambda: '1 из 4' in text(dock, 4804), 'expected four blocks', 15)
                return dock
            def close(dock):
                g.PostMessage(g.GetDlgItem(dock, 4805), wc.WM_KEYDOWN, wc.VK_ESCAPE, 1)
                wait(lambda: not g.IsWindow(dock) and g.IsWindowVisible(panel), 'return to SFTP')
            dock = compare(0, local)
            box = g.GetDlgItem(dock, 4805)
            def count(): return g.SendMessage(box, wc.LB_GETCOUNT, 0, 0)
            assert count() == 10, count()
            capture(dock, 'diff-compact')
            g.PostMessage(box, wc.WM_KEYDOWN, wc.VK_F7, 1)
            wait(lambda: '2 из 4' in text(dock, 4804), 'next block')
            command(dock, 4807)
            wait(lambda: count() == 11, 'aligned rows')
            assert '2 из 4' in text(dock, 4804)
            capture(dock, 'diff-split')
            command(dock, 4806)
            wait(lambda: count() == 10, 'compact again')
            assert '2 из 4' in text(dock, 4804)
            g.SendMessage(box, wc.LB_SETCURSEL, 0, 0)
            g.PostMessage(box, wc.WM_KEYDOWN, wc.VK_RETURN, 1)
            wait(lambda: count() == 12, 'first context expanded')
            g.SendMessage(box, wc.LB_SETTOPINDEX, 0, 0)
            pos = (6 << 16) | 18
            g.PostMessage(box, wc.WM_LBUTTONDOWN, wc.MK_LBUTTON, pos)
            g.PostMessage(box, wc.WM_LBUTTONUP, 0, pos)
            wait(lambda: count() == 10, 'collapse context with mouse')
            close(dock)
            print('PASS local UTF-8 path, A, F7, B, same block, context, Esc')
            close(compare(1, '/target/peer.toml'))
            close(compare(2, '/other.toml'))
            dock = start()
            def submit(path):
                g.SendMessage(g.GetDlgItem(dock, 4802), wc.WM_SETTEXT, 0, str(path))
                command(dock, 4803)
            huge = src.tmp / 'oversize'
            huge.write_bytes(b'x' * (1024 * 1024 + 1))
            submit(huge)
            wait(lambda: 'обычный локальный' in text(dock, 4804), 'local size refusal')
            assert not g.IsWindowVisible(g.GetDlgItem(dock, 4805))
            submit(src.root / 'app.toml')
            wait(lambda: 'совпад' in text(dock, 4804).lower(), 'identical files')
            other, = [w for w in children(dock) if g.GetClassName(w).lower() == 'button'
                      and text(dock, g.GetDlgCtrlID(w)) == 'Другой файл']
            print('Другой файл control ID:', g.GetDlgCtrlID(other))
            g.PostMessage(other, wc.BM_CLICK, 0, 0)
            wait(lambda: g.IsWindowVisible(g.GetDlgItem(dock, 4802)), 'choose another file')
            binary = src.tmp / 'payload.bin'
            binary.write_bytes(b'\x00\x01\xff')
            submit(binary)
            wait(lambda: 'двоич' in text(dock, 4804).lower(), 'binary status')
            close(dock)
            print('PASS oversize refused, identical, new target, binary')
            assert original == (tree(src.root), tree(peer.root))
            assert local.read_bytes() == changed.encode()
            assert not (peer.written or src.written or sent)
            print('PASS same / other SSH, unchanged trees and local bytes, zero writes and PTY input')
        finally:
            dock = g.FindWindowEx(app.h, 0, 'VulporynDiff', None)
            if dock: g.SendMessage(dock, wc.WM_CLOSE, 0, 0)
            app.close()
            wait(lambda: not (peer.ready.is_set() or src.ready.is_set()), 'SSH release')


if __name__ == '__main__':
    run(Path(sys.argv[1]).resolve(strict=True))
