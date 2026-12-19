"""Transient quick list and details drawer for one live SSH pane."""

import threading
import time

from vp_core import _atomic_setting, _lock_directory, _read_book, profile_file
from vp_gtk import GLib, Gtk, label, pack, style
from vp_manager import control, field
from vp_sessions import UNKNOWN, creation, identity, request
from vp_spaces_ui import VERTICAL, caption, note


def clients(item):
    n = item.clients
    if not n:
        return 'Без клиентов'
    suffix = 'ов' if 11 <= n % 100 <= 14 else {1: '', 2: 'а', 3: 'а', 4: 'а'}.get(n % 10, 'ов')
    return f'{n} клиент{suffix}'


class SessionPanel:
    def __init__(self, app, pane, target, mux):
        self.app, self.origin, self.target, self.mux = app, pane, target, mux
        self.setting = profile_file().with_name('session-view')
        try:
            self.wide = _read_book(self.setting, 16) == b'drawer'
        except (OSError, ValueError):
            self.wide = False
        self.cancel = threading.Event()
        self.busy = False
        self.snap = self.scroll = None
        self.index = 0
        self.draft = None
        self.layer = Gtk.EventBox()
        self.layer.set_visible_window(False)
        self.panel = style(style(Gtk.Box(orientation=VERTICAL, spacing=6), 'ssh-manager'), 'spaces')
        self.panel.set_halign(Gtk.Align.END)
        self.layer.add(self.panel)
        app.overlay.add_overlay(self.layer)
        self.layer.connect('button-press-event', self.outside)
        self.resize_id = app.overlay.connect('size-allocate', self.resize)
        self.layer.show_all()
        self.layer.grab_add()

    def valid(self):
        p = self.origin
        try:
            return (self.app.sessions is self and not self.app.closed and p.live and not p.ended
                    and p.pid and self.app.ws.focus is p and p.foreground()[0] == self.mux[0]
                    and identity(self.mux[0]) == self.mux[1])
        except (OSError, ValueError):
            return False

    def close(self):
        if self.app.sessions is self:
            self.cancel.set()
            self.draft = self.app.sessions = None
            self.app.overlay.disconnect(self.resize_id)
            self.layer.grab_remove()
            self.layer.destroy()
            if not self.app.closed and self.origin.live and self.app.ws.focus is self.origin:
                self.origin.term.grab_focus()

    def outside(self, _, event):
        x, y = event.get_root_coords()
        origin = self.app.window.get_window().get_origin()
        left, top = self.panel.translate_coordinates(self.app.window, 0, 0)
        if not (left <= x - origin[-2] < left + self.panel.get_allocated_width()
                and top <= y - origin[-1] < top + self.panel.get_allocated_height()):
            self.close()
            return True
        return False

    def keyboard(self, focus, key, ctrl, shift, alt):
        if key == 'Escape':
            self.close()
            return True
        if key in ('Tab', 'ISO_Left_Tab') and not (ctrl or alt):
            direction = Gtk.DirectionType.TAB_BACKWARD if shift else Gtk.DirectionType.TAB_FORWARD
            if not self.panel.child_focus(direction):
                self.app.window.set_focus(None)
                self.panel.child_focus(direction)
            return True
        if focus in self.rows and not (ctrl or alt or shift):
            if key in ('Up', 'Down'):
                self.choose((self.index + (1 if key == 'Down' else -1)) % len(self.rows))
                return True
            if key in ('Return', 'KP_Enter'):
                self.join()
                return True
        return not focus or not focus.is_ancestor(self.panel)

    def refresh(self, create=False):
        self.start('list', edit=create)

    def start(self, mode, *, edit=False, item=None, payload=b'', interactive=False):
        if self.busy or self.cancel.is_set():
            return
        if not self.valid():
            return self.render('error')
        self.busy = True
        # Closing the panel cancels work but does not join the SSH worker.
        self.app.session_workers += 1
        self.draft = None
        self.render('busy')

        def complete(ok, result):
            self.app.session_workers -= 1
            if self.cancel.is_set():
                return False
            self.busy = False
            if not ok or not self.valid():
                self.render('error')
            elif mode == 'list':
                self.snap, self.index = result, 0
                self.render('edit' if edit and not result.missing else 'list')
            elif mode == 'create' and interactive:
                self.open_tab(result)
            else:
                self.render('created' if mode == 'create' else 'ended')
            return False

        def worker():
            try:
                result = request(self.mux[0], mode, self.cancel, item=item,
                                 payload=payload, expected=self.mux[1])
            except (OSError, ValueError):
                GLib.idle_add(complete, False, None)
            else:
                GLib.idle_add(complete, True, result)

        threading.Thread(target=worker, daemon=True).start()

    def open_tab(self, item=None):
        if self.busy or not self.valid():
            return self.render('error')
        self.close()
        self.app.new(self.target, self.origin.cwd(), self.origin.program,
                     adjacent=True, mux=self.mux, join=item)

    def join(self):
        assert self.snap is not None
        self.open_tab(self.snap.items[self.index])

    def switch(self):
        try:
            self.setting.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with _lock_directory(self.setting.parent):
                _read_book(self.setting, 16)
                _atomic_setting(self.setting, b'list' if self.wide else b'drawer')
        except (ValueError, OSError):
            self.switch_button.set_label('Ошибка записи')
            return
        self.wide = not self.wide
        self.render()

    def resize(self, _, allocation):
        if self.scroll and self.height != allocation.height:
            self.height = allocation.height
            cap = self.height // 3 if self.preview else self.height - 132
            self.scroll.set_max_content_height(max(52, cap))

    def choose(self, i):
        style(self.rows[self.index], 'chosen', False)
        self.index = i
        row = style(self.rows[i], 'chosen')
        row.grab_focus()
        if self.wide:
            self.describe()

    def describe(self):
        assert self.snap is not None and self.preview is not None
        item = self.snap.items[self.index]
        date = time.strftime('%d.%m.%Y %H:%M', time.localtime(int(item.created)))
        self.details.set_text(f'{item.name} · {item.sid}\nПапка: {item.path or "неизвестна"}\n'
                              f'Создана: {date} · {clients(item)}\n'
                              'Число клиентов не показывает, работает ли команда.')
        self.preview.get_vadjustment().set_value(0)

    def review(self):
        name, cwd, task = (entry.get_text() for entry in self.entries)
        try:
            creation(self.snap, name, cwd, task)
        except ValueError as exc:
            self.warning.set_text(str(exc))
            return
        self.draft = name, cwd, task
        self.render('review')

    def create(self):
        if self.draft and not self.busy:
            payload = creation(self.snap, *self.draft)
            self.start('create', payload=payload, interactive=not self.draft[2])

    def listing(self, body, foot):
        assert self.snap is not None
        if self.snap.missing:
            pack(body, note('tmux не найден. Для Debian/Ubuntu можно вручную выполнить на сервере:'))
            pack(body, Gtk.Label(label='sudo apt install tmux', selectable=True, xalign=0))
            pack(body, note('Могут потребоваться права администратора. Без tmux задача может '
                            'остановиться при отключении. Обычная вкладка откроется без команды.'))
            cancel = control(foot, 'Отмена', self.close)
            pack(foot, Gtk.Box(), True)
            control(foot, 'Обычный SSH', self.open_tab)
            return cancel
        for i, item in enumerate(self.snap.items):
            row = style(pack(body, Gtk.Button()), 'space-row')
            line = Gtk.Box(spacing=8)
            row.add(line)
            icon = 'system-users-symbolic' if item.clients else 'utilities-terminal-symbolic'
            pack(line, Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.MENU))
            pack(line, caption(item.name), True)
            pack(line, style(Gtk.Label(label=clients(item)), 'muted'))
            row.get_accessible().set_name(f'{item.name}, {clients(item)}')
            row.connect('clicked', lambda _, idx=i: self.choose(idx))
            row.connect('focus-in-event', lambda _, event, idx=i: self.choose(idx))
            self.rows.append(row)
        add = style(control(foot, '＋ Фоновая сессия', lambda: self.render('edit')), 'jade')
        if not self.rows:
            pack(body, note('У этого пользователя пока нет сессий tmux.'))
            return add
        style(self.rows[self.index], 'chosen')
        if self.wide:
            self.details = pack(self.info, note(''))
            self.describe()
            self.end_button = style(control(self.info, 'Завершить сессию…', lambda: self.render('end')), 'danger')
        pack(foot, Gtk.Box(), True)
        self.join_button = style(control(foot, 'Вернуться', self.join,
                                         'Открыть в новой вкладке без отключения других клиентов'), 'primary')
        return self.rows[self.index]

    def render(self, page='list'):
        self.page = page
        self.rows, self.entries, self.height = [], [], None
        for widget in self.panel.get_children():
            widget.destroy()
        self.panel.set_valign(Gtk.Align.FILL if self.wide else Gtk.Align.START)
        self.panel.set_size_request(368 if self.wide else 336, -1)
        self.panel.set_margin_end(0 if self.wide else 9)
        self.panel.set_margin_top(0 if self.wide else 8)
        style(self.panel, 'drawer', self.wide)
        head = pack(self.panel, Gtk.Box(spacing=3))
        title = {'edit': 'Фоновая сессия', 'end': 'Завершить сессию?', 'review': 'Создать сессию?'}
        pack(head, style(label(title.get(page, 'Сессии')), 'heading'), True)
        if page == 'list':
            self.switch_button = style(control(head, 'Список' if self.wide else 'Подробности',
                                               self.switch, 'Сменить вид и запомнить выбор'), 'jade')
            control(head, 'Обновить', self.refresh, 'Обновить список', 'view-refresh-symbolic')
        focus = control(head, 'Закрыть', self.close, 'Закрыть · Esc', 'window-close-symbolic')
        address = self.target.label
        if self.snap:
            address = self.snap.user + '@' + address.split('@')[-1]
        pack(self.panel, style(caption(address), 'muted'))
        separate = page == 'list' and self.wide and self.snap is not None and bool(self.snap.items)
        self.preview = None
        self.scroll = pack(self.panel, Gtk.ScrolledWindow(), self.wide and not separate)
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroll.set_propagate_natural_height(True)
        body = Gtk.Box(orientation=VERTICAL, spacing=5)
        self.scroll.add(body)
        if separate:
            self.preview = pack(self.panel, Gtk.ScrolledWindow(), True)
            self.preview.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            self.info = Gtk.Box(orientation=VERTICAL, spacing=5)
            self.preview.add(self.info)
        foot = pack(self.panel, style(Gtk.Box(spacing=4), 'space-foot'))
        if page == 'list':
            self.draft = None
            focus = self.listing(body, foot)
        elif page == 'edit':
            assert self.snap is not None
            for title, hint, value in zip(('Имя', 'Папка на сервере', 'Команда · необязательно'),
                                          ('build', '/home/user', 'Пусто — открыть оболочку'),
                                          self.draft or ('', self.snap.cwd, '')):
                pack(body, Gtk.Label(label=title, xalign=0))
                entry = pack(body, field(title, hint, 0))
                entry.set_text(value)
                self.entries.append(entry)
            self.entries[-1].connect('activate', lambda _: self.review())
            self.warning = pack(body, style(note(''), 'warning'))
            control(foot, 'Назад', self.render)
            pack(foot, Gtk.Box(), True)
            self.review_button = style(control(foot, 'Проверить', self.review), 'primary')
            focus = self.entries[0]
        elif page == 'review':
            assert self.draft is not None
            name, cwd, task = self.draft
            pack(body, note(f'{address}\nСессия: {name}\nПапка: {cwd}'))
            pack(body, note(task or 'Интерактивная оболочка в новой вкладке'))
            pack(body, note('Команда выполнится в фоне через /bin/sh. Не вводите секреты.' if task
                            else 'Закрытие вкладки отсоединит клиент tmux.'))
            focus = control(foot, 'Изменить', lambda: self.render('edit'))
            pack(foot, Gtk.Box(), True)
            self.confirm_button = style(control(foot, 'Запустить' if task else 'Открыть', self.create), 'primary')
        elif page == 'end':
            assert self.snap is not None
            item = self.snap.items[self.index]
            pack(body, note(f'{address}\n«{item.name}» ({item.sid}) закроется для всех клиентов. '
                            'Несохранённые данные могут пропасть.'))
            focus = control(foot, 'Отмена', self.render)
            pack(foot, Gtk.Box(), True)
            self.confirm_button = style(control(foot, 'Завершить', lambda: self.start('kill', item=item)), 'danger')
        elif page == 'busy':
            pack(body, note('Ожидание ответа SSH… Закрытие панели не отменяет отправленное действие.'))
        else:
            self.draft = None
            pack(body, note({'created': 'Сессия создана. Результат команды смотрите в ней.',
                             'ended': 'Сессия завершена.'}.get(page, UNKNOWN)))
            focus = control(foot, 'Обновить список', self.refresh)
        self.resize(None, self.app.overlay.get_allocation())
        self.panel.show_all()
        focus.grab_focus()
