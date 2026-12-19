"""Private Win32 desktop only. Real installed key maps; no global layout changes or input."""
import ctypes as c
from pathlib import Path
import struct
import sys
import time

from upload_test import UploadApp, fixture, g, wait, wc, windows
from workspaces_test import require_private, wp


def layouts():
    user = c.windll.user32
    handles = (c.c_void_p * 128)()
    count = user.GetKeyboardLayoutList(len(handles), handles)
    maps = {}
    for handle in handles[:count]:
        lang = handle & 0xffff
        if lang not in (0x419, 0x409):
            continue
        keys = {}
        for scan in [*range(2, 12), *range(16, 26), *range(30, 39), *range(44, 53)]:
            vk = user.MapVirtualKeyExW(scan, 3, c.c_void_p(handle))
            buf = c.create_unicode_buffer(8)
            state = (c.c_ubyte * 256)()
            assert user.ToUnicodeEx(vk, scan, state, buf, 8, 4, c.c_void_p(handle)) == 1
            plain = buf.value
            state[wc.VK_CONTROL] = 128
            n = user.ToUnicodeEx(vk, scan, state, buf, 8, 4, c.c_void_p(handle))
            keys[scan] = vk, plain, buf.value if n == 1 else ''
        if keys[20][1] in ('е', 't'):
            maps[lang] = keys
    assert maps.keys() == {0x419, 0x409}, 'requires installed standard RU and US maps'
    ru, en = maps[0x419], maps[0x409]
    for scan in en:
        assert ru[scan][0] == en[scan][0], scan
        if en[scan][1].isalpha():
            assert ru[scan][2] == en[scan][2] == chr(en[scan][0] - 64), scan
    assert ru[51][1] == 'б' and en[51][1] == ','
    assert ru[21][:2] == (ord('Y'), 'н') and en[21][:2] == (ord('Y'), 'y')
    print('PASS RU/US VK equivalence, Ctrl+A..Z, digits and punctuation', len(en))
    return ru, en


def exercise(exe, f, ru, en):
    data = []
    f.key_input = data.append
    bindings = f.app / 'keys-v1.bin'
    app = UploadApp(exe, f)
    h, pid = app.h, app.p.pid

    def post(hwnd, msg, w, l=1):
        assert app.p.poll() is None and wp.GetWindowThreadProcessId(hwnd)[1] == pid
        g.PostMessage(hwnd, msg, w, l)

    def setting(row):
        post(h, wc.WM_COMMAND, 310, 0)
        panel = wait(lambda: windows(pid, 'VulporynKeys'), 'settings')[0]
        post(panel, wc.WM_KEYDOWN, wc.VK_HOME)
        for _ in range(row):
            post(panel, wc.WM_KEYDOWN, wc.VK_DOWN)
        post(panel, wc.WM_KEYDOWN, wc.VK_RETURN)
        return panel

    def close(panel):
        post(panel, wc.WM_KEYDOWN, wc.VK_ESCAPE)
        wait(lambda: not g.IsWindow(panel), 'recording did not finish')

    def alt(hwnd, table, scan):
        post(hwnd, wc.WM_SYSKEYDOWN, table[scan][0], (1 << 29) | (scan << 16) | 1)

    def check(expected):
        post(h, wc.WM_CHAR, ord('|'))
        wait(lambda: ''.join(data).endswith('|'), 'PTY barrier')
        actual = ''.join(data)
        assert actual == expected + '|', (actual, expected)
        data.clear()

    try:
        app.connect(f)
        panel = setting(33)  # settings itself
        alt(panel, ru, 20)
        wait(lambda: bindings.exists(), 'remap')
        close(panel)
        saved = bindings.read_bytes()
        values = struct.unpack('<48i', saved)
        assert values[46] == 256 | 1024 | ord('Y')
        assert values[47] == 256 | wc.VK_SPACE
        assert values[33] == 512 + ord('T'), (values[33], [i for i, n in enumerate(values) if n == 512 + ord('T')])
        for table in (en, ru):
            alt(h, table, 20)
            panel = wait(lambda: windows(pid, 'VulporynKeys'), 'remapped Alt+T')[0]
            post(panel, wc.WM_KEYDOWN, wc.VK_RETURN)
            alt(panel, table, 20)  # occupied by Settings, not Left
            post(panel, wc.WM_KEYDOWN, wc.VK_ESCAPE)
            time.sleep(.15)
            assert g.IsWindow(panel) and bindings.read_bytes() == saved
            close(panel)
        print('PASS assignment with RU, trigger and duplicate rejection with both maps')
        panel = setting(27)  # Copy only when selected
        post(panel, wc.WM_KEYDOWN, wc.VK_F8)
        close(panel)
        assert struct.unpack('<48i', bindings.read_bytes())[27] == wc.VK_F8
        for table in (ru, en):
            text = table[20][1] + table[51][1] + table[45][2] + table[24][2] + table[21][2]
            for char in text:
                post(h, wc.WM_CHAR, ord(char))
            for vk in (wc.VK_F2, wc.VK_F4, wc.VK_F8, wc.VK_F10):
                post(h, wc.WM_SYSKEYDOWN if vk == wc.VK_F10 else wc.WM_KEYDOWN, vk)
            check(text + '\x1bOQ\x1bOS\x1b[19~\x1b[21~')
        print('PASS Cyrillic/Latin, Ctrl+X/O/Y, F2 F4 F8 F10 reach SSH PTY without selection')
        panel = setting(46)  # Fix layout: an SSH session must not receive the chord.
        post(panel, wc.WM_KEYDOWN, wc.VK_F7)
        close(panel)
        assert struct.unpack('<48i', bindings.read_bytes())[46] == wc.VK_F7
        post(h, wc.WM_KEYDOWN, wc.VK_F7)
        post(h, wc.WM_KEYDOWN, wc.VK_F7, (1 << 30) | 1)
        check('')
        print('PASS remapped fix and held repeat consumed without SSH input')
        panel = setting(47)
        post(panel, wc.WM_KEYDOWN, wc.VK_F6)
        close(panel)
        assert struct.unpack('<48i', bindings.read_bytes())[47] == wc.VK_F6
        post(h, wc.WM_COMMAND, 50026, 0)
        for ch in 'git s':
            post(h, wc.WM_CHAR, ord(ch))
        post(h, wc.WM_KEYDOWN, wc.VK_F6)
        post(h, wc.WM_KEYDOWN, wc.VK_RIGHT)
        post(h, wc.WM_KEYDOWN, wc.VK_TAB)
        # TranslateMessage queues WM_CHAR after already posted messages.
        wait(lambda: ''.join(data).endswith('\t'), 'SSH Tab passthrough')
        check('git s\x1b[17~\x1b[C\t')
        post(h, wc.WM_COMMAND, 50026, 0)
        print('PASS remapped suggestions, Right and Tab reach SSH unchanged')
        post(h, wc.WM_COMMAND, 50024, 0)
        post(h, wc.WM_KEYDOWN, wc.VK_F8)
        post(h, wc.WM_CHAR, 24)
        post(h, wc.WM_COMMAND, 50024, 0)
        check('')
        print('PASS lock blocks unhandled input without replay')
    finally:
        for panel in windows(pid, 'VulporynKeys'):
            g.PostMessage(panel, wc.WM_CLOSE, 0, 0)
        app.close()


if __name__ == '__main__':
    require_private()
    ru, en = layouts()
    with fixture() as server:
        exercise(Path(sys.argv[1]).resolve(strict=True), server, ru, en)
