"""Private Win32 desktop only. Exercise backpressure with an inert loopback PTY."""
import asyncio
import ctypes
from pathlib import Path
import sys
import time

import psutil
import win32con as wc
import win32gui as gui
import win32process as wp

from upload_test import UploadApp, fixture, wait, windows


def run(exe, memory=False):
    with fixture() as f:
        channels = []

        def connected(channel):
            channels.append((asyncio.get_running_loop(), channel))

        f.key_probe = connected
        app = UploadApp(exe, f)

        def owned(hwnd):
            assert app.p.poll() is None and wp.GetWindowThreadProcessId(hwnd)[1] == app.p.pid
            return hwnd

        try:
            app.connect(f)
            if memory:
                proc = psutil.Process(app.p.pid)
                time.sleep(1)
                before = proc.memory_info().private
                for count in range(2, 11):
                    gui.PostMessage(owned(app.h), wc.WM_COMMAND, 201, 0)
                    wait(lambda: len(channels) == count, 'duplicate SSH tab')
                time.sleep(1)
                assert sum(p.name().lower() == 'ssh.exe' for p in proc.children(recursive=True)) == 10
                assert all(not channel.is_closing() for _, channel in channels)
                per_tab = (proc.memory_info().private - before) / 9 / 2**20
                print('additional private MiB/tab:', round(per_tab, 3))
                assert per_tab < 6, 'idle tabs exceed the Windows private memory budget'
                return

            loop, channel = channels[0]
            # Keep the query open before the burst. No keystroke or new PTY
            # input may be needed to make the final bytes reach the viewer.
            gui.PostMessage(owned(app.h), wc.WM_COMMAND, 50023, 0)
            panel = wait(lambda: windows(app.p.pid, 'VulporynSearch'), 'search')[0]

            def control(number):
                return owned(gui.GetDlgItem(owned(panel), number))

            def text(number, size=256):
                buf = ctypes.create_unicode_buffer(size)
                gui.SendMessage(control(number), wc.WM_GETTEXT, size, ctypes.addressof(buf))
                return buf.value

            for index in range(2):
                marker = f'VPTAIL{index}DONE'
                assert gui.SendMessage(control(4301), wc.WM_SETTEXT, 0, marker)
                wait(lambda: 'Нет совпадений' in text(4311), 'new query')
                rows = [f'{index}:{n:05d} ' + 'x' * 54 for n in range(32768)]
                data = '\r\n'.join(rows) + '\r\n' + marker + '\r\n'

                async def emit():
                    for i in range(0, len(data), 16384):
                        channel.stdout.write(data[i:i+16384])
                        await channel.stdout.drain()

                asyncio.run_coroutine_threadsafe(emit(), loop).result(timeout=12)
                wait(lambda: text(4311).startswith('1 / 1 '), 'stalled PTY: final marker missing', 8)
                tail = text(4309, 1100000).splitlines()
                assert tail[-101:] == rows[-100:] + [marker], 'missing or reordered tail'
                print('PASS no-input burst', index, 'ordered tail and marker')
            gui.PostMessage(control(4301), wc.WM_KEYDOWN, wc.VK_ESCAPE, 1)
            wait(lambda: not gui.IsWindow(panel), 'dismiss search')
        finally:
            for panel in windows(app.p.pid, 'VulporynSearch'):
                gui.PostMessage(owned(panel), wc.WM_CLOSE, 0, 0)
                wait(lambda: not gui.IsWindow(panel), 'close search')
            app.close()
            assert app.p.returncode == 0


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('requires assertions')
    run(Path(sys.argv[1]).resolve(strict=True), '--memory' in sys.argv[2:])
