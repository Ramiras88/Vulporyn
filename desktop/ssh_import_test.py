"""Private Win32 desktop only: vp_private probe, then vp_private ssh_import_test.

Use the explicit synthetic import source, never the default OpenSSH config.
"""
import ctypes as c
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

import psutil
import win32job
from ssh_manager_test import capture, children, g, wc, windows, wp
from workspaces_test import require_private, wait

PANEL = 'VulporynSSHImport'
IMPORT = 115
LIST, GROUP, EXPAND, ALL, APPLY, CANCEL, STATUS = range(4701, 4708)
CUSTOM = 'Стенд №52'
CANARY = 'VP52_NOT_A_CREDENTIAL'
ALPHA = 'Host alpha\n  HostName alpha.invalid\n  User alice\n  Port 2222\n'
BETA = 'Host beta\n  HostName beta.invalid\n  User bob\n  Port 2223\n'


def profiles(book):
    """Decode the actual VSH1 bytes, counting UTF-16 code units, not Python characters."""
    data = book.read_bytes()
    assert data[:10] == 'VSH1\0'.encode('utf-16le'), 'version or preferred view changed'
    pos = 10
    rows = []
    while pos < len(data):
        auth, color, favorite = struct.unpack_from('<3H', data, pos)
        pos += 6
        assert color < 6 and favorite == 0
        fields = []
        for _ in range(4):
            size, = struct.unpack_from('<H', data, pos)
            pos += 2
            end = pos + 2 * size
            assert size <= 32767 and end <= len(data), 'truncated profile'
            fields.append(data[pos:end].decode('utf-16le'))
            pos = end
        rows.append((auth, *fields))
    return rows


def exercise(exe, folder):
    assert not any(folder.iterdir())
    source = folder / 'import-fixture.conf'
    book = folder / 'ssh-profiles.v1'
    key = folder / 'fixture_key'
    key.write_text(CANARY, encoding='utf-8')  # inert local file, not a private key
    identity = ('Host gamma\n  HostName gamma.invalid\n  User carol\n  Port 2224\n'
                f'  IdentityFile {key.as_posix()}\n')
    # Alpha inherits User; the other two must retain their explicit users.
    config = ALPHA.replace('  User alice\n', '') + BETA + identity + 'Host *\n  User alice\n'
    source.write_text(f'# Тест {CANARY}\n' + config, encoding='utf-8')
    env = dict(os.environ, VULPORYN_TEST_IMPORT='1')
    for name in ('VULPORYN_TEST_DIR', 'HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TEMP', 'TMP', 'TMPDIR'):
        env[name] = str(folder)
    p = subprocess.Popen([str(exe), '--cmd'], env=env, cwd=folder, creationflags=subprocess.CREATE_NO_WINDOW)
    app = psutil.Process(p.pid)

    def owned(h):
        assert p.poll() is None and h and wp.GetWindowThreadProcessId(h)[1] == p.pid, 'foreign or stale HWND'
        return h

    def window(cls, owner=None):
        assert p.poll() is None, 'fixture exited'
        found = windows(p.pid, cls)
        assert len(found) <= 1, ('duplicate popup', cls)
        if found:
            h = owned(found[0])
            if owner:
                assert g.GetWindow(h, wc.GW_OWNER) == owned(owner), ('wrong owner', cls)
            return h

    def ctrl(parent, number):
        h = owned(g.GetDlgItem(owned(parent), number))
        assert g.IsWindowVisible(h), ('hidden control', number)
        return h

    def send(h, msg, w=0, l=0):
        return g.SendMessage(owned(h), msg, w, l)

    def post(h, msg, w=0, l=0):
        g.PostMessage(owned(h), msg, w, l)

    def text(h):
        buf = c.create_unicode_buffer(4096)
        send(h, wc.WM_GETTEXT, len(buf), c.addressof(buf))
        return buf.value

    def click(parent, number):
        h = ctrl(parent, number)
        assert g.IsWindowEnabled(h), ('disabled button', number)
        post(h, wc.BM_CLICK)

    def launches():
        # The private worker's kill-on-close job also counts already-exited clients.
        return win32job.QueryInformationJobObject(None, win32job.JobObjectBasicAccountingInformation)['TotalProcesses']

    def offline():
        assert launches() == initial, 'a process launched during import'
        for proc in [app, *app.children(recursive=True)]:
            assert proc.name().lower() not in ('ssh.exe', 'sftp.exe', 'scp.exe', 'ssh-keyscan.exe')
            assert not proc.net_connections(kind='inet'), 'network socket in fixture process tree'

    def snapshot():
        return {f.relative_to(folder): (f.stat().st_mtime_ns, f.read_bytes())
                for f in folder.rglob('*') if f.is_file()}

    def unchanged(before):
        offline()
        assert snapshot() == before, 'unexpected write to disposable data directory'

    def preview():
        assert not window(PANEL)
        click(manager, IMPORT)
        panel = wait(lambda: window(PANEL, manager), 'missing owned SSH import preview')
        assert not window('#32770'), 'unexpected dialog instead of explicit fixture'
        return panel

    def dismiss(panel, action=CANCEL):
        click(panel, action)
        wait(lambda: not g.IsWindow(panel) and g.IsWindowEnabled(owned(manager)), 'return to manager')
        offline()

    def space(panel, row):
        h = ctrl(panel, LIST)
        assert send(h, wc.LB_SETCURSEL, row) == row
        post(h, wc.WM_KEYDOWN, wc.VK_SPACE, 1)
        post(h, wc.WM_KEYUP, wc.VK_SPACE, 1 << 30)

    def select_all(panel):
        # The same action can mean clear when all ordinary entries start checked.
        button = ctrl(panel, ALL)
        assert g.IsWindowEnabled(button)
        send(button, wc.BM_CLICK)
        if not g.IsWindowEnabled(ctrl(panel, APPLY)):
            send(button, wc.BM_CLICK)
        assert g.IsWindowEnabled(ctrl(panel, APPLY))

    def refused(label, config):
        source.write_text(config, encoding='utf-8')
        before = snapshot()
        panel = preview()
        assert not g.IsWindowEnabled(ctrl(panel, APPLY)), label
        assert text(ctrl(panel, STATUS)).strip(), 'missing refusal status'
        for h in [panel, *children(panel)]:
            assert CANARY not in text(h), 'sensitive source text exposed in preview'
        listing = ctrl(panel, LIST)
        style = g.GetWindowLong(listing, wc.GWL_STYLE)
        if style & wc.LBS_HASSTRINGS or not style & (wc.LBS_OWNERDRAWFIXED | wc.LBS_OWNERDRAWVARIABLE):
            for i in range(send(listing, wc.LB_GETCOUNT)):
                length = send(listing, wc.LB_GETTEXTLEN, i)
                assert 0 <= length < 32768
                buf = c.create_unicode_buffer(length + 1)
                assert send(listing, wc.LB_GETTEXT, i, c.addressof(buf)) >= 0
                assert CANARY not in buf.value, 'sensitive source text exposed in row'
        if g.IsWindowEnabled(ctrl(panel, ALL)):
            send(ctrl(panel, ALL), wc.BM_CLICK)
            assert not g.IsWindowEnabled(ctrl(panel, APPLY)), 'select all enabled an unsafe row'
        unchanged(before)
        dismiss(panel)
        unchanged(before)
        print('PASS refused without writing:', label)

    try:
        main = wait(lambda: window('VulporynWindow'), 'fixture terminal')
        wait(lambda: any(x.name().lower() == 'cmd.exe' for x in app.children(recursive=True)), 'local CMD')
        initial = launches()
        before = snapshot()
        assert not book.exists()
        sizes = set()
        for mode in range(3):
            post(main, wc.WM_COMMAND, 301 + mode)
            manager = wait(lambda: window('VulporynSSH', main), 'SSH manager')
            sizes.add(g.GetClientRect(manager))
            capture(owned(manager), f'ssh-import-manager-{mode}')
            offline()
            assert IMPORT in [g.GetDlgCtrlID(h) for h in children(manager)], f'mode {mode}: missing Импорт… button (115)'
            assert text(ctrl(manager, IMPORT)) == 'Импорт…'
            panel = preview()
            width = g.GetClientRect(panel)[2]
            assert send(ctrl(panel, LIST), wc.LB_GETCOUNT) == 3
            group = ctrl(panel, GROUP)
            assert g.GetClassName(group).lower() == 'combobox' and text(group) == 'OpenSSH'
            assert send(group, wc.WM_SETTEXT, 0, CUSTOM) and text(group) == CUSTOM
            select_all(panel)
            space(panel, 1)  # exclude beta; gamma must never be selected by Select All
            if mode == 0:
                capture(owned(panel), 'ssh-import-compact')
            click(panel, EXPAND)
            wide = wait(lambda: g.GetClientRect(panel)[2] > width and g.GetClientRect(panel)[2], 'A must open compact')
            assert text(ctrl(panel, GROUP)) == CUSTOM and g.IsWindowEnabled(ctrl(panel, APPLY))
            if mode == 0:
                assert send(ctrl(panel, LIST), wc.LB_GETCURSEL) == 1
                post(ctrl(panel, LIST), wc.WM_KEYDOWN, wc.VK_RETURN, 1)
                post(ctrl(panel, LIST), wc.WM_KEYUP, wc.VK_RETURN, 1 << 30)
                capture(owned(panel), 'ssh-import-expanded')
            if mode != 1:  # Cancel one expanded preview; the next opening must still be A.
                click(panel, EXPAND)
                wait(lambda: g.GetClientRect(panel)[2] == width, 'collapse to A')
            assert text(ctrl(panel, GROUP)) == CUSTOM and g.IsWindowEnabled(ctrl(panel, APPLY))
            unchanged(before)
            print('PASS owned preview, compact/expanded and no writes, mode', mode, width, wide)
            if mode != 2:
                if mode == 0:
                    post(ctrl(panel, LIST), wc.WM_KEYDOWN, wc.VK_ESCAPE, 1)
                    wait(lambda: not g.IsWindow(panel) and g.IsWindowEnabled(owned(manager)), 'Escape to manager')
                else:
                    dismiss(panel)
                post(manager, wc.WM_CLOSE)
                wait(lambda: not g.IsWindow(manager), 'manager close')
                unchanged(before)
        assert len(sizes) == 3, 'did not cover three distinct manager modes'
        # Applying a preview must not tear down the manager's controls. The
        # first import starts with a hidden empty list, so inspect its ID directly.
        def manager_controls():
            ids = (101, 104, 109, IMPORT) if mode else (101, 104, IMPORT)
            return tuple(owned(g.GetDlgItem(owned(manager), item)) for item in ids)

        controls = manager_controls()
        dismiss(panel, APPLY)
        assert manager_controls() == controls, 'APPLY replaced manager controls'
        assert send(controls[2], wc.CB_GETCOUNT) == 2, 'missing imported group'
        alpha = (0, 'alpha', 'alice@alpha.invalid:2222', CUSTOM, '')
        assert profiles(book) == [alpha], 'wrong saved subset, group, address, auth or key'
        assert send(ctrl(manager, 104), wc.LB_GETCOUNT) == 1, 'manager not refreshed'
        print('PASS VSH1 subset after resize; Select All excluded IdentityFile')
        refused('duplicate', ALPHA)
        refused('missing User', 'Host no-user\n  HostName no-user.invalid\n')
        refused('invalid port', BETA.replace('2223', '70000'))
        refused('unsafe proxy', BETA + f'  ProxyCommand {CANARY}.invalid\n')

        source.write_text(identity, encoding='utf-8')
        before = snapshot()
        panel = preview()
        assert not g.IsWindowEnabled(ctrl(panel, APPLY)), 'key preselected'
        space(panel, 0)
        wait(lambda: g.IsWindowEnabled(ctrl(panel, APPLY)), 'individual key opt-in')
        unchanged(before)
        dismiss(panel, APPLY)
        assert manager_controls() == controls, 'second APPLY replaced manager controls'
        assert send(controls[1], wc.LB_GETCOUNT) == 2 and send(controls[2], wc.CB_GETCOUNT) == 3
        print('PASS manager controls retained; both group and profile lists refreshed')
        rows = profiles(book)
        assert len(rows) == 2 and alpha in rows
        rows.remove(alpha)
        auth, name, address, group, path = rows[0]
        assert (auth, name, address, group, path) == (0, 'gamma', 'carol@gamma.invalid:2224', 'OpenSSH', '')
        assert all(v.encode('utf-16le') not in book.read_bytes() for v in (CANARY, key.name, key.as_posix()))
        assert not list(folder.glob('ssh-profiles.v1.*')), 'leftover staging or lock file'
        print('PASS individual address-only opt-in; no key path, previous profile intact')
        # Exercise the actual button lifecycle repeatedly, not only the first
        # Apply in catalogue mode. A previous crash occurred after saving.
        expected = profiles(book)
        for mode in (0, 1, 2):
            post(manager, wc.WM_CLOSE)
            wait(lambda: not g.IsWindow(manager), 'manager close after save')
            post(main, wc.WM_COMMAND, 301 + mode)
            manager = wait(lambda: window('VulporynSSH', main), 'reopen after save')
            controls = manager_controls()
            for n in range(2):
                name = f'fixture-{mode}-{n}'
                source.write_text(f'Host {name}\n  HostName {name}.invalid\n  User lab\n', encoding='utf-8')
                panel = preview()
                dismiss(panel, APPLY)
                expected.append((0, name, f'lab@{name}.invalid', 'OpenSSH', ''))
                assert manager_controls() == controls and profiles(book) == expected
                assert send(controls[1], wc.LB_GETCOUNT) == len(expected)
                if mode:
                    assert send(controls[2], wc.CB_GETCOUNT) == 3
            print('PASS repeated Apply and preserved profiles, mode', mode)
    finally:
        if p.poll() is None:
            clients = app.children(recursive=True)
            p.terminate()  # never approve a pending modal dialog
            p.wait(5)
            assert not psutil.wait_procs(clients, timeout=5)[1], 'fixture descendants still running'
            print('PASS fixture shutdown')


if __name__ == '__main__':
    require_private()
    scratch = Path.cwd().resolve()
    root = Path('D:/AI/Hermes/cache/scratch').resolve(strict=True)
    assert scratch == Path(os.environ['ST']).resolve(strict=True) and root in scratch.parents
    assert (scratch / 'target').resolve(strict=True).parent == scratch
    with tempfile.TemporaryDirectory(prefix='ssh-import-', dir=scratch) as tmp:
        exercise(Path(sys.argv[1]).resolve(strict=True), Path(tmp))
    assert not Path(tmp).exists()
    print('PASS disposable import source and profiles removed')
