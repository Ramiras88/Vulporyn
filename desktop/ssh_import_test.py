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

    def refused(label, config, reason=None):
        source.write_text(config, encoding='utf-8')
        before = snapshot()
        panel = preview()
        assert not g.IsWindowEnabled(ctrl(panel, APPLY)), label
        assert text(ctrl(panel, STATUS)).strip(), 'missing refusal status'
        if reason:
            assert reason in text(ctrl(panel, STATUS)), label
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

        # Always reuse import-fixture.conf: neither extension nor file name identifies the format.
        def review(fmt, data, count, marked):
            source.write_bytes(data if isinstance(data, bytes) else data.encode('utf-8'))
            before = snapshot()
            panel = preview()
            assert text(panel) == 'Импорт из ' + fmt, fmt
            default = 'Из файла' if fmt in ('CSV', 'MobaXterm', 'Tabby') else fmt
            assert text(ctrl(panel, GROUP)) == default, fmt
            assert send(ctrl(panel, LIST), wc.LB_GETCOUNT) == count, fmt
            select_all(panel)
            assert text(ctrl(panel, APPLY)) == f'Добавить ({marked})', fmt
            if fmt == 'MobaXterm':
                capture(owned(panel), 'sources-compact')
            unchanged(before)
            return panel

        def destination(panel, index, label):
            combo = ctrl(panel, GROUP)
            assert send(combo, wc.CB_SETCURSEL, index) == index and text(combo) == label
            send(panel, wc.WM_COMMAND, GROUP | (wc.CBN_SELCHANGE << 16), combo)

        def inspect(panel, index, reason):
            listing = ctrl(panel, LIST)
            assert send(listing, wc.LB_SETCURSEL, index) == index
            send(panel, wc.WM_COMMAND, LIST | (wc.LBN_SELCHANGE << 16), listing)
            note = text(ctrl(panel, STATUS))
            assert reason in note and CANARY not in note
            marked = text(ctrl(panel, APPLY))
            choice = send(ctrl(panel, GROUP), wc.CB_GETCURSEL)
            for label in ('Компактно', 'Подробно'):
                send(ctrl(panel, EXPAND), wc.BM_CLICK)
                assert text(ctrl(panel, EXPAND)) == label
                assert send(listing, wc.LB_GETCURSEL) == index
                assert send(ctrl(panel, GROUP), wc.CB_GETCURSEL) == choice
                assert text(ctrl(panel, STATUS)) == note and text(ctrl(panel, APPLY)) == marked
                if reason == 'вручную' and label == 'Компактно':
                    capture(owned(panel), 'sources-detail')

        def save(panel, *entries):
            dismiss(panel, APPLY)
            expected.extend((0, name, addr, group, '') for name, addr, group in entries)
            assert profiles(book) == expected, 'wrong imported fields or altered existing profile'
            assert manager_controls() == controls and send(controls[1], wc.LB_GETCOUNT) == len(expected)
            assert send(controls[2], wc.CB_GETCOUNT) == 1 + len({r[3] for r in expected if r[3]})
            assert CANARY.encode('utf-16le') not in book.read_bytes()
            assert not list(folder.glob('ssh-profiles.v1.*'))

        csv = ('\ufeffname,host,user,port,group\r\n'
               '"Веб, 1",web.invalid,ops,,Офис\r\n'
               'ВЕБ,other.invalid,ops,2222,\r\n'
               'copy,WEB.invalid,ops,22,Пропуск\r\n'
               'ALPHA,third.invalid,dev,22,Пропуск\r\n'
               'bad,bad.invalid,ops,65536,Пропуск\r\n'
               'other port,web.invalid,ops,2222,Без группы\r\n')
        panel = review('CSV', csv, 6, 3)
        inspect(panel, 4, 'порт')
        before = snapshot()
        dismiss(panel)
        unchanged(before)
        panel = review('CSV', csv, 6, 3)
        inspect(panel, 2, 'Уже есть')
        save(panel, ('Веб, 1', 'ops@web.invalid', 'Офис'), ('ВЕБ', 'ops@other.invalid:2222', ''),
             ('other port', 'ops@web.invalid:2222', 'Без группы'))
        # Literal manager groups may be spelled just like the special choices.
        line = 'name,host,user,port,group\n{0},{0}.invalid,ops,,Офис\n'
        panel = review('CSV', line.format('literal'), 1, 1)
        index = 2 + sorted({r[3] for r in expected if r[3]}).index('Без группы')
        destination(panel, index, 'Без группы')
        inspect(panel, 0, 'Подключения')
        save(panel, ('literal', 'ops@literal.invalid', 'Без группы'))
        panel = review('CSV', line.format('clear'), 1, 1)
        destination(panel, 1, 'Без группы')
        save(panel, ('clear', 'ops@clear.invalid', ''))
        panel = review('CSV', line.format('override'), 1, 1)
        before = snapshot()
        for invalid in (' group', 'g' * 65, 'bad\u2060group'):
            assert send(ctrl(panel, GROUP), wc.WM_SETTEXT, 0, invalid)
            send(panel, wc.WM_COMMAND, GROUP | (wc.CBN_EDITCHANGE << 16), ctrl(panel, GROUP))
            send(ctrl(panel, APPLY), wc.BM_CLICK)
            assert 'Проверьте группу' in text(ctrl(panel, STATUS))
            unchanged(before)
        index = 2 + sorted({r[3] for r in expected if r[3]}).index(CUSTOM)
        destination(panel, index, CUSTOM)
        inspect(panel, 0, 'Подключения')
        save(panel, ('override', 'ops@override.invalid', CUSTOM))
        refused('CSV shape', f'name,host,user,port,group,{CANARY}\nb,b.invalid,u,22,,x\n', 'CSV')
        refused('CSV bidi', 'name,host,user,port,group\nb,b.invalid,u,22,abc\u202e\n')
        refused('CSV missing user', 'name,host,user,port,group\nb,b.invalid,,22,\n')

        base = r'HKEY_CURRENT_USER\Software\SimonTatham\PuTTY\Sessions'
        def session(name, protocol='ssh', extra=''):
            return (f'[{base}\\{name}]\r\n"Protocol"="{protocol}"\r\n"HostName"="putty.invalid"\r\n'
                    f'"UserName"="ops"\r\n"PortNumber"=dword:00000016\r\n{extra}\r\n')
        reg = ('Windows Registry Editor Version 5.00\r\n\r\n' + session('Night%20shift') +
               session('Console', 'telnet') + session('Route', extra='"ProxyMethod"=dword:00000001\r\n'))
        panel = review('PuTTY', b'\xff\xfe' + reg.encode('utf-16le'), 3, 1)
        inspect(panel, 1, 'протокол')
        inspect(panel, 2, 'прокси')
        save(panel, ('Night shift', 'ops@putty.invalid', 'PuTTY'))

        def bookmark(name, **changes):
            fields = f'0%{name}.invalid%22%lab%%-1%-1%%%%%0%0%0%%%-1%0%0%0%%1080%%0%0%1'.split('%')
            for key, value in changes.items():
                fields[{'command': 7, 'gateway': 8, 'key': 14}[key]] = value
            return name + '=#109#' + '%'.join(fields) + '#Font#0\n'
        moba = ('[Bookmarks_1]\nSubRep=Work\\Build\nImgNum=42\n' + bookmark('build', command=CANARY) +
                bookmark('manual', key=CANARY) + bookmark('via', gateway='jump.invalid'))
        panel = review('MobaXterm', moba, 3, 1)
        inspect(panel, 2, 'шлюз')
        inspect(panel, 1, 'вручную')
        space(panel, 1)
        wait(lambda: text(ctrl(panel, APPLY)) == 'Добавить (2)', 'manual key consent')
        save(panel, ('build', 'lab@build.invalid', r'Work\Build'), ('manual', 'lab@manual.invalid', r'Work\Build'))

        tabby = ('groups:\n  - id: main\n    name: Архив\nprofiles:\n  - type: ssh\n    name: backup\n'
                 '    group: main\n    options:\n      host: backup.invalid\n      user: sync\n      port: 2222\n'
                 f'      password: {CANARY}\n      scripts:\n        - send: {CANARY}\n')
        panel = review('Tabby', tabby, 1, 1)
        inspect(panel, 0, 'Подключения')
        save(panel, ('backup', 'sync@backup.invalid:2222', 'Архив'))
        refused('encrypted Tabby', f'encrypted: true\ncontent: {CANARY}\n', 'зашифрован')
        termius = '# Termius export\nHost edge-west\n  HostName edge.invalid\n  User ops\n'
        panel = review('OpenSSH', termius, 1, 1)
        save(panel, ('edge-west', 'ops@edge.invalid', 'OpenSSH'))

        # Simulate another manager changing the preferred view after preview.
        panel = review('CSV', line.format('stale'), 1, 1)
        other = bytearray(book.read_bytes())
        struct.pack_into('<H', other, 8, 1)
        book.write_bytes(other)
        before = snapshot()
        send(ctrl(panel, APPLY), wc.BM_CLICK)
        assert 'Не сохранено' in text(ctrl(panel, STATUS))
        dismiss(panel)
        unchanged(before)
        assert manager_controls() == controls and send(controls[1], wc.LB_GETCOUNT) == len(expected)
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
    print('VP_SOURCES_PASS')
