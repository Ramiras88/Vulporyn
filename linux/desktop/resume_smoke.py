"""Disposable LinuxLab only: cut our own OpenSSH master, then click through GTK."""

import os
import signal
import socket
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch


def main():
    if (socket.gethostname() != 'mint-lab' or getattr(os, 'getuid', lambda: -1)() != 1000
            or set(os.listdir('/sys/class/net')) != {'lo'}
            or Path('/etc/mint-lab').read_text().strip() != 'MINT_LAB_V1'):
        raise SystemExit('Offline LinuxLab only')
    root = Path(tempfile.mkdtemp(dir='/home/lab'))
    os.environ['XDG_CONFIG_HOME'] = str(root)
    from vulporyn import Desktop, Gtk
    from vp_core import Endpoint, SSHProfile
    from vp_files import Job
    from vp_gtk import Gdk
    import vp_sftp as s

    def wait(predicate, why):
        until = time.monotonic() + 12
        while time.monotonic() < until:
            for _ in range(25):
                if not Gtk.events_pending():
                    break
                Gtk.main_iteration_do(False)
            if predicate():
                return
            time.sleep(.015)
        raise AssertionError(why)

    def widgets(widget):
        yield widget
        if isinstance(widget, Gtk.Container):
            for child in widget.get_children():
                yield from widgets(child)

    def click(widget, caption):
        btn, = [w for w in widgets(widget) if isinstance(w, Gtk.Button) and w.get_label() == caption]
        assert btn.get_sensitive() and btn.get_visible(), caption
        btn.clicked()

    src, dst = root / 'src', root / 'dst'
    src.mkdir()
    dst.mkdir()
    data = os.urandom(3 * 2**20 + 213)
    name = 'архив 046.tar.zst'
    (src / name).write_bytes(data)
    app = Desktop()
    tr = app.transfers
    profile = SSHProfile(Endpoint.parse('lab@127.0.0.1:22101'))
    app.new(profile)
    pane = app.ws.focus
    wait(pane.ready, 'first master')
    job = Job(None, str(src), (name,), pane, str(dst))
    writes = []
    original = s._Remote.write
    cut = threading.Event()
    go = threading.Event()
    alerts = []

    def interrupt(side, handle, offset, part):
        writes.append(offset)
        original(side, handle, offset, part)
        if not cut.is_set():
            cut.set()
            assert go.wait(8)

    with patch('vp_files.alert', lambda *args: alerts.append(args)), patch.object(s._Remote, 'write', interrupt):
        tr.pending.append(job)
        tr.dispatch()
        wait(cut.is_set, 'first SFTP window')
        assert Path(f'/proc/{pane.pid}/exe').samefile('/usr/bin/ssh')
        os.kill(pane.pid, signal.SIGTERM)
        wait(lambda: not pane.pid, 'SSH closed')
        go.set()
        wait(lambda: not tr.pending, 'job paused')
        assert getattr(tr, 'paused', None), ('missing paused queue', alerts, tr.history)
        wait(lambda: tr.corner and tr.corner.get_allocated_width() > 2, 'resume corner')
        assert tr.corner is not None
        assert tr.corner.get_halign() == tr.corner.get_valign() == Gtk.Align.END
        assert tr.corner.get_allocated_width() <= 380 and tr.corner.get_allocated_height() <= 175
        assert not alerts and not tr.popup
        stage, = dst.glob('.vp-*.part')
        assert stage.read_bytes() == data[:2**20] and not (dst / name).exists()
        app.new(Endpoint.parse('lab@127.0.0.1:22102'))
        wait(app.ws.focus.ready, 'other master')
        other = app.ws.focus
        click(tr.corner, 'Продолжить')
        assert not tr.pending and tr.paused and writes == [0], 'accepted wrong port'
        app.new(SSHProfile(profile.endpoint, auth='key', key='/home/lab/.ssh/id_ed25519'))
        wait(app.ws.focus.ready, 'different auth at same address')
        click(tr.corner, 'Продолжить')
        assert not tr.pending and tr.paused and writes == [0], 'accepted different auth'
        print('PASS RESUME different profile auth refused')
        app.new(profile)
        wait(app.ws.focus.ready, 'new matching master')
        wait(lambda: app.ws.focus.term.has_focus(), 'terminal focus')
        assert writes == [0] and not tr.pending, 'automatic transfer'
        w = app.window.get_window()
        Gdk.pixbuf_get_from_window(w, 0, 0, w.get_width(), w.get_height()).savev('/tmp/desktop.png', 'png', [], [])
        print('PASS RESUME corner', tr.corner.get_allocated_width(), tr.corner.get_allocated_height())
        click(tr.corner, 'Подробнее')
        wait(lambda: tr.popup and tr.popup.get_mapped(), 'queue')
        labels = [w.get_text() for w in widgets(tr.popup) if isinstance(w, Gtk.Label)]
        assert all(any(str(p) in t for t in labels) for p in (src, dst)), labels
        click(tr.popup, 'Продолжить')
        wait(lambda: not tr.pending, 'resume')
        assert not tr.paused and not stage.exists() and (dst / name).read_bytes() == data, alerts
        assert writes == [0, 2**20, 2 * 2**20, 3 * 2**20], writes
        assert tr.history[0][0] == 'Готово'
        print('PASS RESUME GTK manual-only, wrong port refused, upload offsets', writes)
    assert tr.popup is not None
    tr.popup.destroy()
    for mode in ('download', 'relay', 'same'):
        send = app.ws.focus
        receive = {'download': None, 'relay': other, 'same': send}[mode]
        out = root / mode
        out.mkdir()
        job = Job(send, str(dst), (name,), receive, str(out))
        advance = job.progress
        cut.clear()
        go.clear()

        def after_first(n):
            advance(n)
            if not cut.is_set():
                cut.set()
                assert go.wait(8)

        with patch.object(job, 'progress', after_first), patch('vp_files.alert', lambda *args: alerts.append(args)):
            tr.pending.append(job)
            tr.dispatch()
            wait(cut.is_set, 'first ' + mode)
            assert Path(f'/proc/{send.pid}/exe').samefile('/usr/bin/ssh')
            os.kill(send.pid, signal.SIGTERM)
            wait(lambda: not send.pid, 'source closed')
            go.set()
            wait(lambda: not tr.pending, 'paused ' + mode)
            assert tr.paused and not job.source and not job.target and not job.pins, alerts
            stage, = out.glob('.vp-*.part')
            assert stage.read_bytes() == data[:2**20]
            app.new(profile)
            wait(app.ws.focus.ready, 'reconnected ' + mode)
            if mode == 'relay':
                # Real SFTP lstat: a link to the *correct bytes* is still unsafe.
                saved = stage.rename(out / 'saved')
                stage.symlink_to(saved)
                click(tr.corner, 'Продолжить')
                wait(lambda: not tr.pending, 'refused symlink')
                assert tr.paused and stage.is_symlink() and saved.read_bytes() == data[:2**20]
                stage.unlink()
                saved.rename(stage)
                print('PASS RESUME real symlink refused')
            click(tr.corner, 'Продолжить')
            wait(lambda: not tr.pending, 'completion ' + mode)
            assert not tr.paused and not stage.exists() and (out / name).read_bytes() == data, alerts
            print('PASS RESUME bytes', mode)

    # A new login with identical Bash argv still isn't the original master.
    app.new()
    manual = app.ws.focus
    wait(manual.ready, 'local shell')

    def login():
        manual.term.feed_child(b'ssh lab-one\r')
        wait(lambda: manual.sync_files() and manual.manual, 'manual alias')
        return manual.socket

    first = login()
    out = root / 'manual'
    out.mkdir()
    job = Job(manual, str(dst), (name,), None, str(out))
    with patch('vp_files.alert', lambda *args: alerts.append(args)):
        with patch.object(job, 'progress', side_effect=ConnectionError('lost SFTP channel')):
            tr.pending.append(job)
            tr.dispatch()
            wait(lambda: not tr.pending, 'paused manual download')
        assert tr.paused == [job] and tr.corner
        stage, = out.glob('.vp-*.part')
        manual.term.feed_child(b'exit\r')
        wait(lambda: manual.sync_files() and manual.socket is None, 'back to local shell')
        second = login()
        assert first != second
        click(tr.corner, 'Продолжить')
        assert not tr.pending and tr.paused == [job] and stage.read_bytes() == data[:2**20]
        print('PASS RESUME replacement manual alias refused')
    app.shutdown()


if __name__ == '__main__':
    main()
