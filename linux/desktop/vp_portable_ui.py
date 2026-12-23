"""One compact copy panel. The separate opener never loads a local Desktop."""

import sys
from pathlib import Path

from vp_core import DEFAULT_KEYS, SSHBook, Shortcuts, _read_book
from vp_gtk import Gdk, Gio, GLib, Gtk, SHIFT, alert, pack, style
from vp_manager import VERTICAL, control
from vp_portable import EDITORS, FILTERS, LOGS, OCCUPIED, _validate_folder, attach, create, export, protected

HERE = Path(__file__).resolve().parent
WARNING = 'Без шифрования адреса и логины видны без пароля.'
NOTE = 'Исходные настройки останутся на этом ПК.'
BAD_SOURCE = 'Не удалось прочитать выбранные настройки на этом ПК.'


def spawn(window):
    try:
        if getattr(sys, 'frozen', False) and sys.platform == 'darwin':
            # Start an independent bundle instance, not a Python worker. Only
            # the fixed mode switch crosses the boundary; never invoke a shell.
            launcher = Gio.SubprocessLauncher.new(Gio.SubprocessFlags.NONE)
            launcher.setenv('PYINSTALLER_RESET_ENVIRONMENT', '1', True)
            return launcher.spawnv([sys.executable, '--portable-open'])
        if sys.flags.no_site and (HERE / 'bootstrap.py').is_file():
            # AppImage needs its own preloaded GI/VTE libraries. Do not change
            # this process's environment or pass paths/passwords to the child.
            launcher = Gio.SubprocessLauncher.new(Gio.SubprocessFlags.NONE)
            launcher.setenv('VULPORYN_OPEN_PORTABLE', '1', True)
            return launcher.spawnv([str(HERE.parents[2] / 'AppRun')])
        return Gio.Subprocess.new([sys.executable, '-IB', str(HERE / 'vulporyn.py'),
                                   '--portable-open'], Gio.SubprocessFlags.NONE)
    except (OSError, GLib.Error):
        alert(window, 'Не удалось открыть отдельное окно.')
        return None


def _note(box, text='', kind='muted'):
    return pack(box, style(Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=42), kind))


def _password(box, hint):
    entry = pack(box, Gtk.Entry(placeholder_text=hint, visibility=False,
                                 input_purpose=Gtk.InputPurpose.PASSWORD))
    entry.get_accessible().set_name(hint)
    return entry


def _location(box, window, opening, selected=None):
    row = pack(box, Gtk.Box(spacing=7))
    entry = pack(row, Gtk.Entry(placeholder_text='Полный путь к папке', width_chars=12), True)
    entry.get_accessible().set_name('Переносная папка')

    def choose():
        chooser = Gtk.FileChooserDialog(title='Выберите папку с копией' if opening else 'Новая или пустая папка',
                                        transient_for=window, modal=True, destroy_with_parent=True,
                                        action=Gtk.FileChooserAction.SELECT_FOLDER)
        chooser.set_local_only(True)
        chooser.set_create_folders(not opening)
        chooser.add_buttons('Отмена', Gtk.ResponseType.CANCEL, 'Выбрать', Gtk.ResponseType.OK)
        try:
            if chooser.run() == Gtk.ResponseType.OK and chooser.get_filename():
                path = Path(chooser.get_filename())
                try:
                    info = _validate_folder(path) if sys.platform == 'darwin' else path.lstat()
                except (OSError, ValueError):
                    alert(window, 'Папка недоступна. Выберите её заново.')
                    return
                entry.set_text(str(path))
                entry.set_position(-1)
                if selected:
                    selected(path, info)
        finally:
            chooser.destroy()

    return entry, control(row, 'Обзор…', choose)


def open_folder():
    dialog = Gtk.Dialog(title='Открыть переносную папку', modal=True)
    dialog.set_default_size(448, -1)
    dialog.add_buttons('Отмена', Gtk.ResponseType.CANCEL, 'Открыть', Gtk.ResponseType.OK)
    dialog.set_default_response(Gtk.ResponseType.OK)
    box = pack(dialog.get_content_area(), style(Gtk.Box(orientation=VERTICAL, spacing=9), 'ssh-manager'))
    _note(box, 'Открыть в отдельном окне', 'heading')
    path, _ = _location(box, dialog, True)
    path.set_activates_default(True)
    password = _password(box, 'Мастер-пароль')
    password.set_activates_default(True)
    _note(box, 'Только с доверенного носителя. Изменения сохраняются в этой папке. Автоподключений нет.')
    warning = _note(box, WARNING, 'warning')
    error = _note(box, '', 'warning')

    def reset(*_):
        password.set_text('')
        password.hide()
        warning.show()
        error.hide()

    path.connect('changed', reset)
    dialog.show_all()
    reset()
    path.grab_focus()
    try:
        while dialog.run() == Gtk.ResponseType.OK:
            try:
                folder = Path(path.get_text())
                if not password.get_visible() and protected(folder):
                    warning.hide()
                    error.hide()
                    password.show()
                    password.grab_focus()
                    continue
                return attach(folder, password.get_text() if password.get_visible() else None)
            except (ValueError, OSError):
                error.set_text('Проверьте мастер-пароль и целостность копии.' if password.get_visible()
                               else 'Проверьте папку, файл vulporyn.vp1 и доступ к диску.')
                error.show()
                if password.get_visible():
                    password.set_text('')
                    password.grab_focus()
    finally:
        password.set_text('')
        dialog.destroy()
    return None


def _appearance(path):
    # The normal UI tolerates a broken setting by displaying a default. Never
    # silently export that default when the user requested their saved value.
    for name, options, default in (('ssh-editor-layout', EDITORS, 'inline'),
                                   ('ssh-filter-layout', FILTERS, 'row'), ('log-mode', LOGS, 'text')):
        raw = _read_book(path.with_name(name), 16)
        if raw is None:
            yield default
        elif raw in {(value + '\n').encode() for value in options}:
            yield raw[:-1].decode('ascii')
        else:
            raise ValueError(BAD_SOURCE)


class CopyPanel:
    def __init__(self, app):
        self.app, self.expanded, self.done = app, False, False
        self.book = self.keys = self.appearance = None
        try:
            self.book = SSHBook(app.flags_path)
        except (ValueError, OSError):
            pass
        try:
            self.keys = Shortcuts(app.key_path)
        except (ValueError, OSError):
            pass
        try:
            self.appearance = tuple(_appearance(app.flags_path))
        except (ValueError, OSError):
            pass
        self.layer = Gtk.EventBox()
        self.layer.set_visible_window(False)
        app.overlay.add_overlay(self.layer)
        self.panel = style(style(Gtk.Box(orientation=VERTICAL, spacing=8, margin_top=7, margin_end=9),
                                 'ssh-manager'), 'portable')
        self.layer.add(self.panel)
        self.panel.set_halign(Gtk.Align.END)
        self.panel.set_valign(Gtk.Align.START)
        head = pack(self.panel, Gtk.Box(spacing=8))
        pack(head, style(Gtk.Image.new_from_icon_name('drive-removable-media-symbolic', Gtk.IconSize.MENU), 'jade'))
        pack(head, style(Gtk.Label(label='Переносная папка', xalign=0), 'heading'), True)
        control(head, 'Закрыть', self.close, 'Закрыть · Esc', 'window-close-symbolic')
        self.scroll = pack(self.panel, Gtk.ScrolledWindow(), True)
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroll.set_propagate_natural_height(True)
        body = Gtk.Box(orientation=VERTICAL, spacing=7)
        self.scroll.add(body)
        self.caption = _note(body, 'Создать копию данных этого ПК в новой или пустой папке')
        self.chosen = None
        self.path, self.browse = _location(body, app.window, False, self.remember)
        self.summary = _note(body, '', 'summary')
        self.inspect = style(control(body, 'Выбрать данные ▾', self.toggle), 'link-action')
        self.inspect.set_halign(Gtk.Align.START)
        self.listing = pack(body, style(Gtk.Box(orientation=VERTICAL, spacing=3), 'data-list'))
        self.checks = []
        changed = sum(self.keys.mapping[k] != v for k, v in DEFAULT_KEYS.items()) if self.keys else None
        self.count = len(self.book.items) if self.book else None
        for name, detail in (('Профили SSH', f'Серверов: {self.count}' if self.book else 'Ошибка чтения'),
                             ('Группы, теги и избранное', f'Групп: {len(self.book.groups())}' if self.book else '—'),
                             ('Оформление', 'Jade' if self.appearance and self.book else 'Ошибка чтения'),
                             ('Горячие клавиши', f'Изменений: {changed}' if self.keys else 'Ошибка чтения')):
            row = pack(self.listing, Gtk.Box(spacing=4))
            check = pack(row, Gtk.CheckButton(label=name, active=True), True)
            self.checks.append(check)
            pack(row, style(Gtk.Label(label=detail), 'muted'))
        self.encrypt = pack(body, Gtk.CheckButton(label='Зашифровать мастер-паролем'))
        self.password = _password(body, 'Мастер-пароль · 8–1024 байта UTF-8')
        self.confirm = _password(body, 'Повторите мастер-пароль')
        self.safe = _note(body, 'Заметки, недавние входы, пароли, ключи, история, команды и доверие к узлам не копируются. Защита PROD сохраняется.')
        self.warning = _note(body, WARNING, 'warning')
        self.note = _note(body, NOTE)
        foot = pack(self.panel, style(Gtk.Box(spacing=6), 'inline-actions'))
        self.open = style(control(foot, 'Открыть готовую…', self.launch), 'link-action')
        pack(foot, Gtk.Box(), True)
        self.action = style(control(foot, 'Создать копию', self.save), 'primary')
        self.layer.show_all()
        for check in [*self.checks, self.encrypt]:
            check.connect('toggled', self.refresh)
        self.path.connect('changed', self.refresh)
        self.password.connect('activate', lambda *_: self.confirm.grab_focus())
        self.confirm.connect('activate', lambda *_: self.action.grab_focus())
        self.resize_id = app.overlay.connect('size-allocate', self.layout)
        self.refresh()
        self.layer.grab_add()
        self.path.grab_focus()

    def layout(self, *_):
        w, h = self.app.overlay.get_allocated_width(), self.app.overlay.get_allocated_height()
        self.panel.set_size_request(min(486 if self.expanded else 404, max(1, w - 18)), -1)
        self.scroll.set_max_content_height(max(72, h - 132))

    def toggle(self):
        self.expanded = not self.expanded
        self.refresh()

    def remember(self, path, info):
        self.chosen = path, info

    def mask(self):
        return sum(1 << i for i, check in enumerate(self.checks) if check.get_active() and check.get_sensitive())

    def refresh(self, *_):
        self.checks[1].set_sensitive(self.checks[0].get_active())
        mask = self.mask()
        choices = (f'Профилей SSH: {self.count}' if self.book else 'Профили SSH',
                   'группы и метки', 'тема Jade', 'горячие клавиши')
        self.summary.set_text(', '.join(v for i, v in enumerate(choices) if mask & (1 << i)) or 'Ничего не выбрано')
        self.summary.set_visible(not self.expanded)
        self.listing.set_visible(self.expanded)
        self.inspect.set_label('Свернуть список ▴' if self.expanded else 'Выбрать данные ▾')
        locked = self.encrypt.get_active()
        for entry in (self.password, self.confirm):
            if not locked:
                entry.set_text('')
            entry.set_visible(locked)
        self.warning.set_visible(not locked and bool(mask & 1))
        failed = (mask & 5 and not self.book) or (mask & 4 and not self.appearance) or (mask & 8 and not self.keys)
        self.message(BAD_SOURCE if failed else ('Мастер-пароль не сохраняется.' if locked else NOTE), bool(failed))
        self.action.set_sensitive(bool(mask and self.path.get_text() and not failed))
        self.layout()
        self.app.overlay.queue_resize()

    def message(self, text, failed=False):
        self.note.set_text(text)
        style(self.note, 'warning', failed)
        if failed:
            self.note.show()
            self.note.get_parent().queue_resize()
            self.scroll.get_vadjustment().set_value(self.scroll.get_vadjustment().get_upper())

    def save(self):
        if self.done:
            return self.close()
        if not self.action.get_sensitive() or self.app.closed:
            return
        password = None
        if self.encrypt.get_active():
            password = self.password.get_text()
            if password != self.confirm.get_text():
                return self.message('Мастер-пароли не совпадают.', True)
            if not 8 <= len(password.encode('utf-8')) <= 1024:
                return self.message('Мастер-пароль: от 8 до 1024 байт UTF-8.', True)
        try:
            state = export(self.book, self.keys, *(self.appearance or (None,) * 3), self.mask())
            folder = Path(self.path.get_text())
            selected = self.chosen[1] if self.chosen and self.chosen[0] == folder else None
            create(folder, state, password, selected=selected)
        except (OSError, ValueError) as exc:
            return self.message(OCCUPIED if str(exc) == OCCUPIED else
                                'Не удалось создать копию. Проверьте путь, доступ к диску и выбранные данные.', True)
        self.done = True
        self.expanded = False
        self.password.set_text('')
        self.confirm.set_text('')
        self.caption.set_text('Копия создана')
        self.path.set_editable(False)
        self.browse.hide()
        for widget in (self.listing, self.inspect, self.encrypt, self.password, self.confirm, self.safe):
            widget.hide()
        self.summary.show()
        self.message('Исходные настройки не изменены. Откройте копию через меню «Переносная папка».')
        style(self.note, 'jade')
        self.action.set_label('Закрыть')
        self.action.grab_focus()
        self.layout()

    def launch(self):
        if spawn(self.app.window):
            self.close()

    def keyboard(self, event):
        if event.keyval == Gdk.KEY_Escape:
            self.close()
            return True
        if event.keyval in (Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab):
            direction = Gtk.DirectionType.TAB_BACKWARD if event.state & SHIFT else Gtk.DirectionType.TAB_FORWARD
            if not self.panel.child_focus(direction):
                self.app.window.set_focus(None)
                self.panel.child_focus(direction)
            return True
        focus = self.app.window.get_focus()
        return not focus or not focus.is_ancestor(self.panel)

    def close(self):
        if self.app.portable_panel is self:
            self.password.set_text('')
            self.confirm.set_text('')
            self.app.portable_panel = None
            self.app.overlay.disconnect(self.resize_id)
            self.layer.grab_remove()
            self.layer.destroy()
            if not self.app.closed:
                self.app.activate()
