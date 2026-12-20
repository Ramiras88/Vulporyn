"""Disposable LinuxLab only. Real GTK, XTest and unbuffered Bash PTYs; no network."""

import gc
import os
import sys
import tempfile
import time
import weakref
from pathlib import Path

if not (sys.platform == 'linux' and os.getuid() == 1000 and os.uname().nodename == 'mint-lab'
        and Path('/etc/mint-lab').read_text().strip() == 'MINT_LAB_V1'
        and os.listdir('/sys/class/net') == ['lo'] and Path('/app/case').read_text().strip() == 'keys'):
    raise SystemExit('Use only a disposable offline Mint LinuxLab test snapshot')

from Xlib import X, XK, display
from Xlib.ext import xtest
from vp_core import Endpoint, SSHBook, SSHProfile, profile_file
from vp_gtk import Gdk, GdkPixbuf, GLib, Gtk
from vulporyn import Desktop

root = Path(tempfile.mkdtemp(dir='/home/lab'))
os.environ['XDG_CONFIG_HOME'] = str(root)
path = profile_file()
context = GLib.MainContext.default()
keyboard = display.Display()


def pump(seconds=.12):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not context.iteration(False):
            time.sleep(.005)


def wait(test, why):
    end = time.monotonic() + 10
    while not test():
        assert time.monotonic() < end, why
        pump(.04)


def key(*names, hold=.01):
    codes = [keyboard.keysym_to_keycode(XK.string_to_keysym(n)) for n in names]
    for code in codes:
        xtest.fake_input(keyboard, X.KeyPress, code)
    keyboard.sync()
    pump(hold)
    for code in reversed(codes):
        xtest.fake_input(keyboard, X.KeyRelease, code)
    keyboard.sync()
    pump()


def click(button):
    device = Gdk.Display.get_default().get_default_seat().get_pointer()

    def pointer_ready():
        _, x, y = app.window.get_window().get_origin()
        dx, dy = button.translate_coordinates(app.window, 12, 12)
        xtest.fake_input(keyboard, X.MotionNotify, x=x + dx, y=y + dy)
        keyboard.sync()
        pump(.06)
        return device.get_window_at_position()[0] == button.get_event_window()

    wait(pointer_ready, 'Cinnamon has not released pointer')
    xtest.fake_input(keyboard, X.ButtonPress, 1)
    xtest.fake_input(keyboard, X.ButtonRelease, 1)
    keyboard.sync()
    pump()


def capture():
    pump(.3)
    x, y = app.bar.translate_coordinates(app.window, 0, 0)
    return Gdk.pixbuf_get_from_window(app.window.get_window(), x, y,
                                      app.overlay.get_allocated_width(),
                                      app.overlay.get_allocated_height() + 30)


def proof(*pictures):
    out = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8,
                               max(p.get_width() for p in pictures), sum(p.get_height() for p in pictures))
    out.fill(0x101421ff)
    y = 0
    for pic in pictures:
        pic.copy_area(0, 0, pic.get_width(), pic.get_height(), out, 0, y)
        y += pic.get_height()
    out.savev('/tmp/desktop.png', 'png', [], [])


def raw(pane, name):
    # Bash itself remains the foreground receiver. Record each byte, including CR.
    dest = root / name
    pane.term.feed_child((f'stty raw -echo; : >{dest}; while IFS= read -r -N1 ch; do '
                          f'printf %s "$ch" >>{dest}; done\r').encode())
    wait(dest.exists, 'raw reader')
    return dest


def choose(manager, path=None):
    click(manager.import_button)
    dialog = manager.chooser
    assert dialog.get_modal() and dialog.get_local_only() and not dialog.get_select_multiple()
    wait(dialog.is_active, 'native file chooser')
    if path is None:
        key('Escape')
    else:
        assert dialog.set_filename(str(path))
        wait(lambda: dialog.get_filename() == str(path), 'chooser selection')
        pump(.25)
        dialog.response(Gtk.ResponseType.OK)
    wait(lambda: manager.chooser is None and app.window.is_active(), 'back from chooser')
    pump(.4)
    return manager.preview


def fits(manager, *widgets):
    w, h = app.overlay.get_allocated_width(), app.overlay.get_allocated_height()
    for widget in (manager.panel, *widgets):
        x, y = widget.translate_coordinates(app.overlay, 0, 0)
        a, b = widget.get_allocated_width(), widget.get_allocated_height()
        if not (widget.get_mapped() and 0 <= x <= w-a and 0 <= y <= h-b and min(a, b) > 10):
            proof(capture())
            raise AssertionError((widget, widget.get_mapped(), x, y, a, b, w, h))
    print('PASS FRAME', w, h, manager.panel.get_allocated_width(), manager.panel.get_allocated_height())


def check_manager_lifetime(pane):
    # A closed list must not keep the manager and its profile book alive.
    closed = []
    for mode in ('palette', 'drawer', 'catalog'):
        app.ssh(view=mode)
        wait(lambda: app.manager.query.is_focus() and app.manager.rows.get_mapped(), mode)
        assert app.manager.current().name == 'dev-box'
        closed.append(weakref.ref(app.manager))
        key('Escape')
        assert app.manager is None and pane.term.is_focus()
    pump(.4)
    gc.collect()
    assert all(ref() is None for ref in closed), 'closed SSH manager retained'
    print('PASS released SSH managers: palette, drawer, catalog')


def exercise_catalog():
    """Catalog and lock policy on two local PTYs. No SSH process or socket."""
    from dataclasses import replace
    from vp_manager import ENV_KEYS
    from vulporyn import prod_prompt

    pane = app.ws.focus
    app.window.present()
    app.window.resize(900, 650)
    wait(lambda: pane.command_target() and app.window.is_active(), 'local terminal')
    data = raw(pane, 'catalog-input')
    book = SSHBook(path)
    note = '<plain>\n$(not-a-command) 😀'
    profiles = [SSHProfile(Endpoint.parse(f'ops@web{i}.example'), f'web-{i}', 'QA',
                           favorite=True, tags=('Nginx',), environment='home',
                           note=note + str(i), last_seen=1700000000 + i) for i in range(60)]
    book._write(profiles, 'palette')
    before = book.snapshot
    app.ssh(view='catalog')
    m = app.manager
    wait(lambda: m.query.is_focus() and m.rows.get_mapped(), 'catalog')
    m.query.set_text('web #nGiNx')
    m.groups.set_active(1)
    m.tag_filter.set_active(1)
    m.env_filter.set_active(ENV_KEYS.index('home') + 1)
    m.stars.set_active(True)
    pump(.3)
    assert not m.expanded.get_active() and not m.details.get_mapped()
    m.query.grab_focus()
    wait(lambda: app.window.is_active() and m.query.is_focus() and not m.pending_reveal
         and m.page_size() > 1 and len(m.matches) == len(profiles), 'catalog input and allocation')
    for _ in range(2):
        previous = m.index
        key('Next')
        wait(lambda: m.index > previous and not m.pending_reveal, 'PageDown selection')
    wait(lambda: m.adjustment.get_value() > 0, 'catalog scrolled')
    pump(.3)
    selected, scroll = m.current(), m.adjustment.get_value()
    assert scroll > 0 and selected.note.replace('\n', ' · ') in m.compact_note.get_text()
    fits(m, m.scroll, m.compact_note, m.expanded, m.recent)
    compact = capture()
    click(m.expanded)
    pump(.3)
    assert abs(m.adjustment.get_value() - scroll) < 2
    for width, height, orientation in ((900, 650, Gtk.Orientation.HORIZONTAL),
                                       (480, 400, Gtk.Orientation.VERTICAL),
                                       (900, 650, Gtk.Orientation.HORIZONTAL)):
        app.window.resize(width, height)
        wait(lambda: app.overlay.get_allocated_width() == width, 'catalog width')
        pump(.4)
        fits(m, m.scroll, m.expanded, m.recent, m.details, m.full_note, m.connect_button)
        assert m.body.get_orientation() == orientation and m.current() == selected
        row = m.rows.get_selected_row()
        assert row.profile == selected and m.query.get_text() == 'web #nGiNx'
        y = row.translate_coordinates(m.results, 0, 0)[1] - m.adjustment.get_value()
        assert -1 <= y and y + row.get_allocated_height() <= m.adjustment.get_page_size() + 1, (
            'catalog selected row outside viewport', width, y, row.get_allocated_height(), m.adjustment.get_page_size())
        assert m.stars.get_active() and m.tag_filter.get_active_text() == 'Nginx'
        assert m.groups.get_active_text() == 'QA' and m.env_filter.get_active() == ENV_KEYS.index('home') + 1
        buf = m.full_note.get_buffer()
        assert buf.get_text(*buf.get_bounds(), True) == selected.note
        assert app.bar.get_allocated_height() == 30
        if width == 480:
            narrow = capture()
    proof(compact, capture(), narrow)
    click(m.expanded)
    assert m.current() == selected and not m.details.get_mapped()
    assert book.path.read_bytes() == before and not data.read_bytes()
    m.query.grab_focus()
    key('F2')
    assert m.editing and not m.guard.get_visible()
    m.environment.set_active(ENV_KEYS.index('prod'))
    assert m.guard.get_visible() and not m.guard.get_active()
    m.guard.set_active(True)
    m.note.get_buffer().set_text('😀' * 257)
    click(m.save)
    assert m.error.get_visible() and m.editing and book.path.read_bytes() == before
    m.note.get_buffer().set_text(note)
    click(m.save)
    guarded = replace(selected, environment='prod', guard=True, note=note)
    assert m.current() == guarded and guarded in SSHBook(path).items
    click(m.recent)
    assert m.matches == sorted(m.book.items, key=lambda p: -p.last_seen)
    click(m.forget)
    assert not m.matches and not m.connect_button.get_sensitive()
    after = SSHBook(path)
    assert len(after.items) == len(profiles) and not any(p.last_seen for p in after.items)
    click(m.recent)
    m.query.set_text(guarded.label)
    m.query.grab_focus()
    key('F2')
    assert m.guard.get_active()
    m.note.get_buffer().set_text('')
    click(m.save)
    assert replace(guarded, note='', last_seen=0) in SSHBook(path).items
    key('Escape')
    assert not app.manager and not data.read_bytes()
    del m, buf
    print('PASS CATALOG compact details narrow filters F2 guard HOME recents clear no-input')

    # Exercise the actual GTK prompt and cancellation, not a network login.
    checked = []
    def cancel():
        for dlg in Gtk.Window.list_toplevels():
            if isinstance(dlg, Gtk.Dialog) and dlg.get_visible() and 'PROD' in dlg.get_title():
                entries = [w for w in dlg.get_content_area().get_children() if isinstance(w, Gtk.Entry)]
                checked.append(len(entries) == 1 and not entries[0].get_visibility())
                dlg.response(Gtk.ResponseType.CANCEL)
                return False
        return True
    GLib.timeout_add(100, cancel)
    assert prod_prompt('synthetic.invalid', 'Synthetic prompt', '') == 1 and checked == [True]
    app.window.present()
    wait(app.window.is_active, 'return to terminal')
    app.split('horizontal')
    page, other = app.ws.page, app.ws.focus
    wait(lambda: other.command_target() and other.term.get_mapped(), 'local split')
    right = raw(other, 'catalog-second')
    other.endpoint = guarded.for_session()  # Inject only policy, never spawn this endpoint.
    try:
        assert app.guard_start(other) and page.locked
        assert 'PROD' in app.tab_title(page)
    finally:
        other.endpoint = None
    for p in page.panes:
        p.term.grab_focus()
        wait(p.term.is_focus, 'locked pane focus')
        assert not p.term.get_input_enabled()
        key('x')
    pump(.3)
    assert not data.read_bytes() and not right.read_bytes()
    app.set_locked(page, False)
    for p in page.panes:
        p.term.grab_focus()
        wait(p.term.is_focus, 'unlocked pane focus')
        key('y')
    pump(.3)
    assert data.read_bytes() == right.read_bytes() == b'y'
    print('VP_CATALOG_PASS GTK prompt cancel and PROD policy on two local raw PTYs')


def exercise_guard_login():
    app.window.present()
    wait(lambda: app.ws.focus.command_target() and app.window.is_active(), 'local terminal')
    profile = SSHProfile(Endpoint.parse('lab@127.0.0.1:22101'), 'Loopback',
                         environment='prod', guard=True, note='fixture')
    SSHBook(path).save(profile)
    app.split('horizontal', profile)
    page, remote = app.ws.page, app.ws.focus
    wait(lambda: remote.established, 'guarded OpenSSH login')
    assert remote.ready() and page.locked and len(page.panes) == 2
    assert all(not p.term.get_input_enabled() for p in page.panes)
    saved, = SSHBook(path).items
    assert saved.last_seen and saved.note == profile.note
    app.set_locked(page, False)
    assert all(p.term.get_input_enabled() for p in page.panes)
    print('VP_GUARD_LOGIN_PASS OpenSSH key login, recent, both panes')


def exercise_guard_askpass():
    # The disposable lab pins the numeric address, not the name localhost.
    # Never accept a key here. Confirm that Escape reaches the separate prompt.
    app.window.present()
    wait(lambda: app.ws.focus.command_target() and app.window.is_active(), 'local terminal')
    profile = SSHProfile(Endpoint.parse('lab@localhost:22102'), 'Askpass', environment='prod', guard=True)
    SSHBook(path).save(profile)
    app.new(profile)
    page, remote = app.ws.page, app.ws.focus
    title = keyboard.intern_atom('_NET_WM_NAME')
    active = keyboard.intern_atom('_NET_ACTIVE_WINDOW')
    def prompt_active():
        value = keyboard.screen().root.get_full_property(active, X.AnyPropertyType)
        if not value or not value.value[0]:
            return False
        top = keyboard.create_resource_object('window', value.value[0])
        prop = top.get_full_property(title, X.AnyPropertyType)
        return prop and bytes(prop.value).decode('utf8', 'replace') == 'Vulporyn · Вход SSH · PROD'
    wait(prompt_active, 'OpenSSH askpass child')
    assert page.locked and not remote.term.get_input_enabled() and not remote.established
    key('Escape')
    wait(lambda: remote.ended or not remote.live, 'cancel host check')
    assert not remote.established and not SSHBook(path).items[0].last_seen
    print('VP_ASKPASS_PASS real SSH child, cancellation, no login recorded')


def exercise_tags():
    # Separate --tags gate: no import exercise, SSH child or remote probes.
    from vp_core import filter_layout

    pane = app.ws.focus
    app.window.present()
    app.window.resize(900, 650)
    wait(lambda: pane.command_target() and app.window.is_active(), 'local terminal')
    data = raw(pane, 'tags-input')
    book = SSHBook(path)
    for i, env in enumerate(('test', 'prod', 'prod')):
        book.save(SSHProfile(Endpoint.parse(f'ops@web{i}.example'), f'web-{i}', 'QA',
                             favorite=True, tags=('Nginx', 'db'), environment=env))
    before = book.snapshot
    app.ssh(view='catalog')
    m = app.manager
    wait(lambda: m.query.is_focus() and m.rows.get_mapped(), 'catalog')
    pump(.3)
    assert m.preference == 'row' and not m.left.get_active()
    assert app.bar.get_allocated_height() == 30
    fits(m, m.groups, m.tag_filter, m.env_filter, m.only_open, m.left, m.clear, m.scroll)
    m.query.set_text('web #nGiNx')
    m.groups.set_active(1)
    m.tag_filter.set_active(1)
    m.env_filter.set_active(2)
    m.stars.set_active(True)
    pump()
    assert len(m.matches) == 2
    m.query.grab_focus()
    key('Down')
    selected = m.current()
    assert selected.name == 'web-1' and m.target.get_text() == 'Рабочее · ops@web1.example'

    def frame(side):
        pump(.4)
        assert m.area.get_orientation() == (Gtk.Orientation.HORIZONTAL if side else Gtk.Orientation.VERTICAL)
        assert m.query.get_text() == 'web #nGiNx' and m.current() == selected
        assert m.groups.get_active_text() == 'QA' and m.tag_filter.get_active_text() == 'db'
        assert m.env_filter.get_active_text() == 'Рабочее' and m.stars.get_active()
        assert m.rows.get_selected_row().profile == selected and filter_layout(path) == 'left'
        assert book.path.read_bytes() == before and not data.read_bytes()
        fits(m, m.groups, m.tag_filter, m.only_open, m.left, m.clear, m.scroll, m.connect_button,
             m.env_choices[2] if side else m.env_filter)

    click(m.left)
    frame(True)
    app.window.resize(480, 360)
    wait(lambda: app.overlay.get_allocated_width() == 480, 'narrow catalog')
    frame(False)
    app.window.resize(900, 650)
    wait(lambda: app.overlay.get_allocated_width() == 900, 'wide catalog')
    frame(True)
    click(m.only_open)
    assert not m.matches and not m.connect_button.get_sensitive()
    click(m.only_open)
    click(m.env_choices[3])
    assert len(m.matches) == 1 and m.current().environment == 'test'
    click(m.edit)
    assert m.tags.get_text() == 'Nginx, db' and m.environment.get_active_text() == 'Тестовое'
    m.tags.set_text('x' * 33)
    click(m.save)
    assert m.editing and m.error.get_visible() and book.path.read_bytes() == before
    m.tags.set_text('cache, #REDIS cache')
    m.environment.set_active(3)
    click(m.save)
    assert not m.editing and m.current().tags == ('cache', 'REDIS')
    assert m.target.get_text().startswith('Разработка · ')
    key('Escape')
    assert app.manager is None and pane.term.is_focus()
    closed = weakref.ref(m)
    del m
    pump(.4)
    gc.collect()
    assert closed() is None, 'tag catalog retained after close'
    assert SSHBook(path).view == 'palette'
    app.ssh(view='catalog')
    wait(lambda: app.manager.query.is_focus(), 'reopen catalog')
    m = app.manager
    assert m.left.get_active()
    m.query.set_text('#redis')
    assert len(m.matches) == 1 and m.current().environment == 'dev'
    click(m.left)
    assert filter_layout(path) == 'row' and m.current().environment == 'dev'
    m.query.set_text('#missing')
    m.query.grab_focus()
    key('Return')
    assert not m.matches and app.manager is m
    click(m.add)
    assert m.editing and not m.address.get_text()
    key('Escape')
    key('Escape')
    assert app.manager is None and pane.term.is_focus() and not data.read_bytes()
    print('VP_TAGS_PASS row left narrow selection filters edit persistence release no-input')


def exercise():
    pane = app.ws.focus
    app.window.present()
    app.window.resize(850, 530)
    wait(lambda: pane.command_target() and app.window.is_active(), 'local terminal')
    data = raw(pane, 'input')
    book = SSHBook(path)
    book.save(SSHProfile(Endpoint.parse('dev@dev.example'), 'dev-box', 'Работа'))
    before = book.path.read_bytes()
    check_manager_lifetime(pane)
    source = root / 'config'
    source.write_text('Host web-prod\n User ops\n HostName web.example\n Port 2222\n'
                      'Host backup\n User sync\n HostName 192.0.2.24\n'
                      'Host dev-box\n User dev\n HostName dev.example\n'
                      'Host staging\n User qa\n HostName stage.example\n'
                      'Host db-internal\n User db\n HostName db.example\n ProxyJump jump\n'
                      'Host files\n User ops\n IdentityFile HIDDEN\nHost no-user\n')
    invalid = root / 'unsupported'
    invalid.write_text('Host hidden\nMatch exec HIDDEN\n')
    pictures = []
    for mode in ('palette', 'drawer', 'catalog'):
        app.ssh(view=mode)
        manager = app.manager
        pump(.4)
        assert manager.query.is_focus() and manager.add.get_mapped()
        assert hasattr(manager, 'import_button'), 'missing manager import entry'
        assert manager.import_button.get_mapped() and app.bar.get_allocated_height() == 30
        fits(manager, manager.import_button, manager.add)
        if mode == 'palette':
            assert choose(manager) is None
            assert choose(manager, invalid) is None
            assert manager.error.get_visible() and 'Match' in manager.error.get_text()
            assert 'HIDDEN' not in manager.error.get_text()
            click(manager.add)
            assert manager.editing and not manager.import_button.get_mapped()
            key('Escape')
        view = choose(manager, source)
        assert view and view.tree.is_focus() and not view.expanded
        assert view.model.selected == {0, 1, 3} and view.group.get_active_text() == 'OpenSSH'
        assert view.filename.get_text() == 'config'
        fits(manager, view.tree, view.save, view.group, view.mode)
        if mode == 'palette':
            pictures.append(capture())
            proof(*pictures)
        key('space')
        assert view.model.selected == {1, 3}
        view.group.set_active(1)
        for _ in range(4):
            key('Down')
        assert view.index == 4 and 'ProxyJump' in view.message.get_text()
        key('space')
        key('Return')
        key('Control_L', 'n')
        assert manager.preview is view and not manager.editing and view.model.selected == {1, 3}
        click(view.mode)
        assert view.expanded and view.index == 4 and view.group.get_active_text() == 'Работа'
        assert 'ProxyJump' in view.reason.get_text() and view.address.get_text() == 'db@db.example'
        assert view.filename.get_text() == 'config' and view.model.selected == {1, 3}
        if mode == 'palette':
            pictures.append(capture())
            proof(*pictures)
            app.window.resize(480, 300)
            wait(lambda: app.overlay.get_allocated_width() == 480, 'narrow width')
            pump(.5)
            pictures.append(capture())
            proof(*pictures)
            fits(manager, view.tree, view.mode, view.save, view.group, view.reason)
            # Details must not describe a row scrolled out of the shrunken list.
            start, end = view.tree.get_visible_range()
            assert start.get_indices()[0] <= view.index <= end.get_indices()[0], (
                'selection outside viewport', start.to_string(), end.to_string(), view.index)
        click(view.mode)
        assert not view.expanded and view.index == 4 and view.model.selected == {1, 3}
        assert view.filename.get_text() == 'config' and view.group.get_active_text() == 'Работа'
        fits(manager, view.tree, view.mode, view.save)
        click(view.bulk)
        assert not view.model.selected and not view.save.get_sensitive()
        click(view.bulk)
        assert view.model.selected == {0, 1, 3}
        view.tree.grab_focus()
        key('Down')
        assert 'ключ' in view.message.get_text() and 'HIDDEN' not in view.message.get_text()
        key('space')
        assert view.model.selected == {0, 1, 3, 5}
        key('Down')
        key('space')
        assert 'Не указан User' in view.message.get_text() and 6 not in view.model.selected
        assert book.path.read_bytes() == before and not data.read_bytes()
        if mode == 'catalog':
            click(view.save)
            after = SSHBook(path)
            assert [p.name for p in after.items] == ['dev-box', 'web-prod', 'backup', 'staging', 'files']
            assert all(p.group == 'Работа' and not p.key for p in after.items)
            assert b'HIDDEN' not in book.path.read_bytes() and manager.current().name == 'web-prod'
        else:
            if mode == 'drawer':
                click(view.cancel)
            else:
                key('Escape')
            assert book.path.read_bytes() == before
        assert manager.preview is None and manager.view == mode and manager.import_button.is_focus()
        key('Escape')
        assert not app.manager and pane.term.is_focus() and app.ws.focus is pane and pane.live
        assert len(app.ws.pages) == len(app.ws.page.panes) == 1 and not data.read_bytes()
        print('PASS MODE', mode, 'no PTY input, no connect, focus restored')
        app.window.resize(850, 530)
        pump(.4)
    # Exercise a stale successful-looking selection against a newly written book.
    app.ssh(view='palette')
    pump(.4)
    manager = app.manager
    source.write_text('User qa\nHost ' + ' '.join(f'n{i}' for i in range(4096)))
    view = choose(manager, source)
    assert len(view.model.selected) == 4096
    key('End')
    assert view.index == 4095
    click(view.bulk)
    key_before = book.path.read_bytes()
    assert not view.model.selected and not view.save.get_sensitive()
    view.tree.grab_focus()
    key('space')
    assert view.model.selected == {4095}
    other = SSHBook(path)
    other.set_view('drawer')
    assert key_before != other.snapshot
    click(view.save)
    assert manager.preview is view and manager.error.get_visible() and 'изменен' in manager.error.get_text()
    assert book.path.read_bytes() == other.snapshot and not data.read_bytes()
    key('Escape')
    key('Escape')
    assert not app.manager and pane.term.is_focus()
    print('PASS IMPORT chooser cancel, invalid, compact, details, narrow, opt-in, saved selection, 4096, stale')
    exercise_sources(pane, data)


def exercise_sources(pane, data):
    # The same chooser and misleading filename for every format. Never open a session.
    source = root / 'profiles.txt'
    app.ssh(view='catalog')
    m = app.manager
    wait(lambda: m.query.is_focus() and m.import_button.get_mapped(), 'source manager')
    pump(.3)
    book = SSHBook(path)
    before = book.snapshot
    for bad in ('encrypted: true\nconfig: HIDDEN', 'name,user,host,port,password\na,u,h,,HIDDEN'):
        source.write_text(bad)
        assert choose(m, source) is None and m.error.get_visible()
        assert 'HIDDEN' not in m.error.get_text() and book.path.read_bytes() == before
    reg = ('Windows Registry Editor Version 5.00\r\n\r\n'
           '[HKEY_CURRENT_USER\\Software\\SimonTatham\\PuTTY\\Sessions\\Build%20A]\r\n'
           '"Protocol"="ssh"\r\n"UserName"="qa"\r\n"HostName"="build.example"\r\n'
           '"PortNumber"=dword:00000016\r\n"PublicKeyFile"="HIDDEN"\r\n')
    moba = ('[Bookmarks_1]\nSubRep=Работа\\БД\nImgNum=42\n'
            'База=#109#0%db.example%22%ops%%-1%-1%HIDDEN%%%%0%0%0%%%-1%0%0%0%%1080%%0%0%1#Font#0\n')
    tabby = ('version: 8\nprofiles:\n  - type: ssh\n    name: Архив\n    group: g\n    options:\n'
             '      host: archive.example\n      user: ops\n      password: HIDDEN\n'
             'groups:\n  - id: g\n    name: Копии\n')
    for fmt, blob, group in (('PuTTY', b'\xff\xfe' + reg.encode('utf-16-le'), 'PuTTY'),
                             ('MobaXterm', moba.encode(), 'Работа\\БД'), ('Tabby', tabby.encode(), 'Копии')):
        source.write_bytes(blob)
        view = choose(m, source)
        assert view and view.tree.is_focus() and not view.expanded and m.title.get_text() == 'Импорт из ' + fmt
        assert view.group.get_active_text() == ('PuTTY' if fmt == 'PuTTY' else 'Из файла')
        assert 'HIDDEN' not in repr(view.model.rows) and view.model.allowed == {0}
        if fmt == 'PuTTY':
            assert not view.model.selected and not view.save.get_sensitive()
            key('space')
        click(view.mode)
        fits(m, view.tree, view.destination, view.group, view.save)
        assert view.model.selected == {0} and view.destination.get_text() == group
        view.group.set_active(len(view.model.group_labels) - 1)
        assert view.destination.get_text() == 'Без группы'
        click(view.cancel)
        assert m.preview is None and book.path.read_bytes() == before and not data.read_bytes()
    source.write_text('name,host,user,port,group\n"Сеть, A",a.example,qa,,Сеть\n'
                      'Порт,b.example,qa,65536,БД\nДругой,a.example,qa,2222,\nПовтор,a.example,qa,22,QA\n')
    view = choose(m, source)
    assert view.model.selected == {0, 2} and view.group.get_active_text() == 'Из файла'
    key('space')
    key('Down')
    assert '65535' in view.message.get_text() and view.index == 1
    view.group.set_active(1)
    click(view.mode)
    assert view.index == 1 and view.model.selected == {2} and view.group.get_active_text() == 'Работа'
    key('Up')
    assert view.destination.get_text() == 'Работа'
    view.group.set_active(0)
    assert view.destination.get_text() == 'Сеть'
    click(view.mode)
    assert view.group.get_active() == 0 and not view.expanded and view.model.selected == {2}
    key('space')
    assert view.model.selected == {0, 2} and book.path.read_bytes() == before
    click(view.save)
    after = SSHBook(path)
    assert after.items[:-2] == book.items and m.preview is None
    assert [(p.name, p.group, p.label) for p in after.items[-2:]] == [
        ('Сеть, A', 'Сеть', 'qa@a.example'), ('Другой', '', 'qa@a.example:2222')]
    key('Escape')
    assert not app.manager and pane.term.is_focus() and app.ws.focus is pane and pane.live
    assert len(app.ws.pages) == len(app.ws.page.panes) == 1 and not data.read_bytes()
    print('VP_SOURCES_PASS CSV PuTTY MobaXterm Tabby invalid cancel group selection save no-input')


app = Desktop()
try:
    if sys.argv[1:] == ['--catalog']:
        exercise_catalog()
    elif sys.argv[1:] == ['--guard-login']:
        exercise_guard_login()
    elif sys.argv[1:] == ['--guard-askpass']:
        exercise_guard_askpass()
    elif sys.argv[1:] == ['--tags']:
        exercise_tags()
    else:
        exercise()
finally:
    app.shutdown()
