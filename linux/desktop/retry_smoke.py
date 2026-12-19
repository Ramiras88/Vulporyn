"""Disposable LinuxLab Mint only: real OpenSSH through a counted loopback relay."""

import os
import select
import signal
import socket
import stat
import tempfile
import threading
import time
from contextlib import ExitStack
from pathlib import Path


def main():
    if (socket.gethostname() != 'mint-lab' or getattr(os, 'getuid', lambda: -1)() != 1000
            or set(os.listdir('/sys/class/net')) != {'lo'}
            or Path('/etc/mint-lab').read_text().strip() != 'MINT_LAB_V1'):
        raise SystemExit('Offline LinuxLab only')
    root = Path(tempfile.mkdtemp(dir='/home/lab'))
    os.environ['XDG_CONFIG_HOME'] = str(root)
    from vulporyn import Desktop, Gtk, GLib
    from vp_core import SSHBook, profile_file
    from vp_gtk import Gdk, Vte
    from Xlib import X, display
    from Xlib.ext import xtest

    def spin(seconds=.06):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            for _ in range(25):
                if not Gtk.events_pending():
                    break
                Gtk.main_iteration_do(False)
            time.sleep(.007)

    def wait(predicate, why, timeout=9):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            spin(.03)
            if predicate():
                return
        raise AssertionError(why)

    def click(widget):
        x, y = widget.translate_coordinates(app.window, widget.get_allocated_width() // 2,
                                             widget.get_allocated_height() // 2)
        _, ox, oy = app.window.get_window().get_origin()
        xtest.fake_input(screen, X.MotionNotify, x=x + ox, y=y + oy)
        screen.sync()
        spin(.2)
        for event in (X.ButtonPress, X.ButtonRelease):
            xtest.fake_input(screen, event, 1)
            screen.sync()
            spin()

    def forward(client, stop):
        with client, socket.create_connection(('127.0.0.1', 22101)) as server:
            try:
                while not stop.is_set():
                    for src in select.select([client, server], [], [], .05)[0]:
                        data = src.recv(65536)
                        if not data:
                            return
                        (server if src is client else client).sendall(data)
            except OSError:
                pass

    def accept():
        while True:
            client, _ = relay.accept()
            stop = threading.Event()
            sessions.append((stop, time.monotonic()))
            if reject.is_set():
                client.close()
                continue
            threading.Thread(target=forward, args=(client, stop), daemon=True).start()

    sessions = []
    reject = threading.Event()
    relay = socket.socket()
    relay.bind(('127.0.0.1', 0))
    relay.listen(8)
    port = relay.getsockname()[1]
    threading.Thread(target=accept, daemon=True).start()
    known = Path('/home/lab/.ssh/known_hosts')
    original = known.read_bytes()
    source = next(x for x in original.splitlines() if x.startswith(b'[127.0.0.1]:22101 '))
    trusted = original + source.replace(b':22101 ', f':{port} '.encode(), 1) + b'\n'
    with ExitStack() as cleanup:
        cleanup.callback(known.write_bytes, original)
        known.write_bytes(trusted)
        screen = display.Display()
        cleanup.callback(screen.close)
        app = Desktop()
        cleanup.callback(app.shutdown)
        local = app.ws.focus
        wait(local.ready, 'local PTY')
        spin(3)
        app.window.present()
        wait(app.window.is_active, 'Cinnamon focus')
        app.ssh(True)
        manager = app.manager
        assert manager
        manager.create()
        assert hasattr(manager, 'retry'), 'missing opt-in in SSH editor'
        assert not manager.retry.get_visible() and not manager.retry.get_active()
        manager.address.set_text(f'lab@127.0.0.1:{port}')
        manager.auth.set_active_id('key')
        manager.keyfile.set_text('/home/lab/.ssh/id_ed25519')
        assert manager.retry.get_visible() and not manager.retry.get_active()
        manager.retry.set_active(True)
        manager.auth.set_active_id('agent')
        assert not manager.retry.get_visible() and not manager.retry.get_active()
        manager.auth.set_active_id('key')
        assert not manager.retry.get_active()
        manager.retry.set_active(True)
        manager.store()
        target, = SSHBook(profile_file()).items
        assert target.retry and not sessions
        manager.modify()
        assert manager.retry.get_active()
        manager.address.set_text('dev@localhost')
        assert not manager.retry.get_active()
        manager.retry.set_active(True)
        manager.keyfile.set_text('/another')
        assert not manager.retry.get_active()
        manager.back()
        manager.open_selected()
        page, old = app.ws.page, app.ws.focus
        assert page and old.endpoint == target
        wait(old.ready, 'first authenticated master')
        pipe = Path(old.loss_watch.path)
        metadata = pipe.lstat()
        assert stat.S_ISFIFO(metadata.st_mode) and stat.S_IMODE(metadata.st_mode) == 0o600
        assert pipe.parent != Path(app.runtime()) and pipe.parent.parent == Path(app.runtime())
        assert stat.S_IMODE(pipe.parent.lstat().st_mode) == 0o700
        assert '-E' not in old.remote
        app.window.present()
        wait(app.window.is_active, 'split focus')
        local.term.grab_focus()
        spin(.6)
        assert app.ws.focus is local and len(sessions) == 1, (app.window.is_active(), local.term.has_focus(), len(sessions))
        sessions[-1][0].set()
        wait(lambda: old.ended and old.retry_bar, 'loss')
        assert not pipe.exists() and not pipe.parent.exists() and old.loss_watch is None
        assert old.retry_card, 'no countdown after loss'
        spin(.3)
        assert old.retry_card.get_mapped() and app.window.get_focus() is local.term
        card = old.retry_card
        x, y = card.translate_coordinates(old.term, 0, 0)
        assert 200 <= card.get_allocated_width() <= 283 and card.get_allocated_height() < 100
        assert x + card.get_allocated_width() == old.term.get_allocated_width() - 10
        assert y + card.get_allocated_height() == old.term.get_allocated_height() - 10
        print('PASS RETRY opt-in, route/key/auth reset, card', card.get_allocated_width(),
              card.get_allocated_height(), 'bottom-right inset 10')
        assert not old.term.get_input_enabled() and not old.retry_bar.get_visible()
        assert old.retry_tick.get_text() == 'Вход через 10 с'
        w = app.window.get_window()
        Gdk.pixbuf_get_from_window(w, 0, 0, w.get_width(), w.get_height()).savev('/tmp/desktop.png', 'png', [], [])
        click(old.retry_cancel)
        assert not old.retry_card and old.retry_bar.get_mapped()
        spin(10.2)
        assert len(sessions) == 1 and app.window.get_focus() is local.term
        print('PASS RETRY cancel XTest; 10s elapsed; TCP=1; local split retained focus')

        def manual(pane):
            answered = []

            def confirm():
                for d in Gtk.Window.list_toplevels():
                    if isinstance(d, Gtk.MessageDialog) and d.get_visible():
                        assert target.label in d.get_property('secondary-text')
                        answered.append(True)
                        d.response(Gtk.ResponseType.YES)
                        return False
                return True

            GLib.timeout_add(60, confirm)
            pane.retry_button.clicked()
            assert answered and not pane.live
            fresh = app.ws.focus
            wait(fresh.ready, 'manual fallback')
            spin(.4)
            return fresh

        for how in ('exit 255', 'escape', 'signal'):
            old = manual(old)
            wait(lambda: old.established, 'authenticated before intentional close')
            before = len(sessions)
            if how == 'exit 255':
                # Remote PTY text must never serve as evidence of lost transport.
                old.term.feed_child(b"printf 'Connection to 127.0.0.1 closed by remote host.\\nExit status -1\\n'; exit 255\r")
            elif how == 'escape':
                old.term.feed_child(b'\r~.')
            else:
                assert Path(f'/proc/{old.pid}/exe').resolve() == Path('/usr/bin/ssh').resolve()
                os.kill(old.pid, signal.SIGTERM)
            wait(lambda: old.ended and old.retry_bar, 'intentional close: ' + how)
            assert not old.retry_card and not old.retry_source and old.retry_epoch is None, how
            if how == 'signal':
                wait(lambda: 'Killed by signal 15.' in str(old.term.get_text_format(Vte.Format.TEXT)),
                     'signal diagnostic missing from terminal')
                assert 'clientloop.c:' not in str(old.term.get_text_format(Vte.Format.TEXT))
                print('PASS RETRY signal diagnostic visible in VTE without local trace')
            if how == 'exit 255':
                spin(10.3)
            assert len(sessions) == before and old.live and old.retry_bar.get_mapped(), how
        print('PASS RETRY manual only: exit 255, fake PTY loss, escape, signal; no new TCP')

        old = manual(old)
        marker = root / 'once'
        old.term.feed_child(f'printf x >> {marker}\r'.encode())
        wait(marker.exists, 'old command')
        old.term.feed_child(f'printf y >> {marker}'.encode())
        local.term.grab_focus()
        spin(.2)
        pid = local.pid
        before = len(sessions)
        lost = time.monotonic()
        sessions[-1][0].set()
        wait(lambda: old.retry_card, 'second card')
        wait(lambda: old.retry_tick.get_text() == 'Вход через 5 с', 'countdown')
        assert len(sessions) == before
        wait(lambda: not old.live and page.panes[1].ready(), 'auto SSH', 12)
        fresh = page.panes[1]
        elapsed = sessions[-1][1] - lost
        assert elapsed >= 10 and len(sessions) == before + 1
        assert fresh.endpoint == target and app.ws.focus is local and local.pid == pid
        assert fresh.loss_watch is None
        assert app.window.get_focus() is local.term and app.bar.get_allocated_height() == 30
        args = Path(f'/proc/{fresh.pid}/cmdline').read_bytes().split(b'\0')
        for arg in (b'BatchMode=yes', b'StrictHostKeyChecking=yes', b'ConnectionAttempts=1',
                    b'PreferredAuthentications=publickey', b'IdentityAgent=none'):
            assert arg in args
        assert b'SSH_ASKPASS_REQUIRE=never' in Path(f'/proc/{fresh.pid}/environ').read_bytes().split(b'\0')
        wait(lambda: fresh.established and fresh.term.get_input_enabled(), 'auto SSH input gate')
        assert marker.read_bytes() == b'x'
        fresh.term.feed_child(f'\rprintf z >> {marker}\r'.encode())
        wait(lambda: marker.read_bytes() == b'xz', 'no replay of command or unsubmitted input')
        sessions[-1][0].set()
        wait(lambda: fresh.retry_bar and fresh.retry_bar.get_mapped(), 'never retry a retry')
        assert not fresh.retry_card
        print(f'PASS RETRY once after {elapsed:.3f}s; +1 TCP; same split; focus unchanged; xz; no chain')

        old = manual(fresh)
        known.write_bytes(original)
        before = len(sessions)
        sessions[-1][0].set()
        wait(lambda: old.retry_card, 'unknown host case')
        wait(lambda: not old.live and page.panes[1].retry_bar, 'strict refusal', 19)
        failed = page.panes[1]
        assert len(sessions) == before + 1 and not failed.retry_card and failed.retry_bar.get_mapped()
        assert known.read_bytes() == original and marker.read_bytes() == b'xz'
        known.write_bytes(trusted)
        old = manual(failed)
        print('PASS RETRY fallback unknown host refused, no known_hosts write, manual login confirmed')

        # A failed first login has no authenticated master, even for an opted-in entry.
        reject.set()
        app.new(target)
        denied = app.ws.focus
        wait(lambda: denied.retry_bar, 'first connection refused')
        assert not denied.retry_card and not denied.established
        app.close_panes([denied])
        reject.clear()
        assert app.ws.page is page
        app.set_locked(page, True)
        sessions[-2][0].set()  # last TCP connection was deliberately rejected
        wait(lambda: old.retry_bar, 'locked loss')
        app.set_locked(page, False)
        assert not old.retry_card
        old = manual(old)
        sessions[-1][0].set()
        wait(lambda: old.retry_card, 'race card')
        app.set_locked(page, True)
        app.set_locked(page, False)
        wait(lambda: not old.retry_card, 'stale lock')
        assert old.retry_bar.get_mapped()
        old = manual(old)
        sessions[-1][0].set()
        wait(lambda: old.retry_card, 'toggle race')
        app.reconnect_policy.set_enabled(False)
        wait(lambda: not old.retry_card, 'other window disabled')
        app.reconnect_policy.set_enabled(True)
        assert old.live and old.retry_bar.get_mapped()
        old = manual(old)
        sessions[-1][0].set()
        wait(lambda: old.retry_card, 'close race')
        app.close_panes([old])
        assert not old.live and not old.retry_source and not old.retry_card and local.pid == pid
        app.split('horizontal', target)
        old = app.ws.focus
        wait(lambda: old.established, 'master after split')
        sessions[-1][0].set()
        wait(lambda: old.retry_card, 'profile revocation')
        SSHBook(profile_file()).remove(target)
        before = len(sessions)
        wait(lambda: not old.retry_card, 'removed', 12)
        assert old.live and old.retry_bar.get_mapped() and len(sessions) == before
        old = manual(old)
        assert old.loss_watch is None, 'removed profile must not start a new event watch'
        sessions[-1][0].set()
        wait(lambda: old.retry_bar, 'unsaved')
        assert not old.retry_card
        print('PASS RETRY guards initial refusal, locked loss, lock cycle, toggle, close, removed, unsaved')
    assert known.read_bytes() == original


if __name__ == '__main__':
    main()
