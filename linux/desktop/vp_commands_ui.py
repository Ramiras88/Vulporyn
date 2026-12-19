"""Transient, single-target command palette. Only the Insert button can write."""

from dataclasses import replace
from html import escape

from vp_commands import Command, parts, visible
from vp_files import notice
from vp_gtk import ALT, CTRL, SHIFT, GLib, Gtk, Pango, alert, label, pack, style
from vp_manager import control
from vp_search_ui import Query

VERTICAL = Gtk.Orientation.VERTICAL
LABELS = {'container': 'Контейнер', 'lines': 'Строк', 'service': 'Служба'}
DEFAULTS = {'container': 'api', 'lines': '50', 'service': 'nginx'}


class Field(Query):
    """No PRIMARY exports, clipboard imports or silent max_length clipping."""

    def __init__(self, title, text='', search=False):
        super().__init__()
        self.set_max_length(0)
        self.set_width_chars(4)
        self.get_accessible().set_name(title)
        self.set_placeholder_text(title if search else '')
        if not search:
            self.set_icon_from_icon_name(Gtk.EntryIconPosition.PRIMARY, None)
        self.set_text(text)
        self.set_position(-1)

    def do_paste_clipboard(self):
        pass

    def do_button_press_event(self, event):
        self.grab_focus_without_selecting()
        if event.button == 1:
            layout = self.get_layout()
            x, _ = self.get_layout_offsets()
            _, index, trailing = layout.xy_to_index(int((event.x - x) * Pango.SCALE), 0)
            pos = self.layout_index_to_text_index(index)
            self.set_position(len(self.get_text().encode()[:pos].decode()) + trailing)
        return True


class CommandPalette:
    def __init__(self, app, library, target):
        self.app, self.library, self.target = app, library, target
        self.origin = app.ws.focus
        self.only_favorites = self.editing = self.refreshing = False
        self.index = self.armed = None
        self.held = set()
        self.geometry = None
        self.fields, self.values = {}, {}
        self.layer = Gtk.Fixed()
        self.frame = Gtk.ScrolledWindow()
        self.frame.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.panel = style(style(Gtk.Box(orientation=VERTICAL), 'ssh-manager'), 'commands')
        self.panel.get_accessible().set_name('Команды')
        self.frame.add(self.panel)
        self.layer.put(self.frame, 0, 0)
        app.overlay.add_overlay(self.layer)
        self.build_catalog()
        self.build_form()
        self.layer.show_all()
        self.layer.grab_add()
        self.pending_layout = 0
        self.position_id = app.overlay.connect('size-allocate', self.resized)
        self.release_id = app.window.connect('key-release-event', self.release)
        self.browse()

    def build_catalog(self):
        self.catalog = pack(self.panel, Gtk.Box(orientation=VERTICAL, spacing=6))
        head = pack(self.catalog, Gtk.Box(spacing=3))
        search = pack(head, Gtk.Overlay(), True)
        caption = 'Поиск по названию или команде'
        self.query = Field(caption, search=True)
        self.query.set_placeholder_text('')  # GTK hides native hints on focus.
        search.add(self.query)
        hint = style(label(caption), 'muted')
        hint.set_margin_start(31)
        search.add_overlay(hint)
        search.set_overlay_pass_through(hint, True)
        self.query.connect('changed', lambda field: hint.set_visible(not field.get_text()))
        self.query.connect('changed', self.refresh)
        self.add = style(control(head, '＋ Добавить', lambda: self.form(True)), 'jade')
        control(head, 'Закрыть', self.close, 'Закрыть · Esc', 'window-close-symbolic')
        filters = pack(self.catalog, Gtk.Box(spacing=4))
        self.all = control(filters, 'Все', lambda: self.filter(False))
        self.favorites = control(filters, '☆ Избранное', lambda: self.filter(True))
        pack(filters, Gtk.Box(), True)
        self.folder = pack(filters, Gtk.ComboBoxText())
        self.folder.get_accessible().set_name('Папка')
        for cell in self.folder.get_cells():
            cell.set_property('ellipsize', Pango.EllipsizeMode.END)
            cell.set_property('max-width-chars', 18)
        self.folder.connect('changed', self.refresh)
        self.scroll = pack(self.catalog, style(Gtk.ScrolledWindow(), 'command-list'))
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.rows = Gtk.ListBox()
        self.rows.set_placeholder(style(Gtk.Label(label='Нет команд. Измените поиск или фильтр.'), 'muted'))
        self.rows.connect('row-selected', self.select)
        self.scroll.add(self.rows)
        self.detail = pack(self.catalog, Gtk.Box(orientation=VERTICAL, spacing=4))
        self.args = pack(self.detail, Gtk.Box(spacing=7))
        line = pack(self.detail, Gtk.Box(spacing=7))
        self.output = pack(line, Gtk.ScrolledWindow(), True)
        self.output.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        self.preview = style(Gtk.Label(xalign=0), 'preview')
        self.output.add(self.preview)
        self.insert = style(control(line, 'Вставить', self.send), 'primary')
        foot = pack(self.detail, Gtk.Box(spacing=4))
        self.hint = pack(foot, style(label(), 'muted'), True)
        self.edit = control(foot, 'Изменить', lambda: self.form(False))

    def build_form(self):
        self.editor = pack(self.panel, Gtk.Box(orientation=VERTICAL, spacing=6))
        self.heading = pack(self.editor, style(label(), 'heading'))
        entries = []
        for caption in ('Название', 'Папка', 'Шаблон команды'):
            box = pack(self.editor, Gtk.Box(orientation=VERTICAL, spacing=3))
            pack(box, style(Gtk.Label(label=caption, xalign=0), 'muted'))
            entries.append(pack(box, Field(caption)))
        self.title, self.group, self.template = entries
        self.tip = pack(self.editor, style(label(), 'muted'))
        for field in entries:
            field.connect('changed', self.form_hint)
        actions = pack(self.editor, Gtk.Box(spacing=4))
        self.delete = style(control(actions, 'Удалить…', self.remove), 'danger')
        pack(actions, Gtk.Box(), True)
        control(actions, 'Отмена', self.browse)
        self.save = style(control(actions, 'Сохранить', self.commit), 'primary')

    def resized(self, *_):
        # Move only after GtkOverlay has allocated the VTE and its overlay.
        # A move during allocation can leave the frame at the pre-resize Y.
        if not self.pending_layout:
            self.pending_layout = GLib.idle_add(self.after_resize)

    def after_resize(self):
        self.pending_layout = 0
        self.layout()
        return False

    def layout(self):
        # Reserve a line for the prompt. A very narrow split can borrow horizontal
        # room from its neighbour, but the palette never reallocates either VTE.
        overlay, term = self.app.overlay, self.origin.term
        w, h = overlay.get_allocated_width(), overlay.get_allocated_height()
        point = term.translate_coordinates(overlay, 0, 0)
        if not point or w < 2 or h < 2:
            return
        tx, ty = point
        cell = max(1, term.get_char_height())
        row = term.get_cursor_position()[1] - int(term.get_vadjustment().get_value())
        cursor = ty + 6 + min(max(0, row), max(0, term.get_row_count() - 1)) * cell
        width = min(462, max(380, term.get_allocated_width() - 22), w - 12)
        above, below = cursor - 9, h - cursor - cell - 9
        room = max(above, below)
        rows = max(1, min(3, (room - 186) // 30))
        self.scroll.set_size_request(-1, rows * 30 + 2)
        height = min(max(120, room - 4), self.panel.get_preferred_height_for_width(width)[0])
        x = max(6, min(tx + 11, w - width - 6))
        y = cursor + cell + 7 if below >= height + 4 or below > above else cursor - height - 7
        y = max(3, min(y, h - height - 3))
        # Gtk.Fixed.move queues another allocation even for the same coordinates.
        # Do not keep invalidating newly shown children while switching views.
        if self.geometry != (x, y, width, height):
            self.geometry = x, y, width, height
            self.frame.set_size_request(width, height)
            self.layer.move(self.frame, x, y)

    def filter(self, favorite):
        self.only_favorites = favorite
        self.refresh()
        self.query.grab_focus_without_selecting()

    def browse(self, reset=False):
        self.editing = False
        self.editor.hide()
        self.catalog.show()
        self.refreshing = True
        folder = None if reset or self.folder.get_active() <= 0 else self.folder.get_active_text()
        if reset:
            self.only_favorites = False
            self.query.set_text('')
        groups = list(dict.fromkeys(cmd.group for cmd in self.library.items))
        self.folder.remove_all()
        self.folder.append_text('Все папки')
        for group in groups:
            self.folder.append_text(group)
        self.folder.set_active(groups.index(folder) + 1 if folder in groups else 0)
        self.refreshing = False
        self.refresh()
        self.query.grab_focus_without_selecting()

    def refresh(self, *_):
        if self.refreshing:
            return
        self.refreshing = True
        style(self.all, 'chosen', not self.only_favorites)
        style(self.favorites, 'chosen', self.only_favorites)
        for row in self.rows.get_children():
            row.destroy()
        folder = self.folder.get_active_text() if self.folder.get_active() > 0 else None
        text = self.query.get_text()
        query = text.strip().casefold()
        valid = visible(text, 1024)
        picked = None
        for i, cmd in enumerate(self.library.items):
            if not valid or (folder and cmd.group != folder) or (self.only_favorites and not cmd.favorite):
                continue
            if query not in cmd.title.casefold() and query not in cmd.template.casefold():
                continue
            row = Gtk.ListBoxRow()
            row.index = i
            box = Gtk.Box(spacing=6)
            row.add(box)
            tip = 'Убрать из избранного' if cmd.favorite else 'В избранное'
            row.star = control(box, '★' if cmd.favorite else '☆', lambda i=i: self.star(i), tip)
            row.star.get_accessible().set_name(tip + ': ' + cmd.title)
            style(row.star, 'favorite', cmd.favorite)
            pack(box, label(cmd.title), True)
            group = pack(box, style(label(cmd.group), 'muted'))
            group.set_max_width_chars(15)
            row.set_tooltip_text(cmd.title + ' · ' + cmd.group)
            self.rows.add(row)
            if picked is None or i == self.index:
                picked = row
        self.rows.show_all()
        self.rows.select_row(picked)
        self.refreshing = False
        self.select(self.rows, picked)

    def select(self, _, row):
        if self.refreshing:
            return
        self.armed = None
        self.index = row.index if row else None
        for child in self.args.get_children():
            child.destroy()
        self.fields.clear()
        self.detail.set_visible(row is not None)
        if row:
            cmd = self.library.items[self.index]
            for key in reversed(cmd.names):
                caption = LABELS.get(key, key)
                title = pack(self.args, style(label(caption), 'muted'))
                title.set_max_width_chars(11)
                title.set_tooltip_text(key)
                field = Field(caption, self.values.get((self.index, key), DEFAULTS.get(key, '')))
                self.fields[key] = pack(self.args, field, True)
                field.connect('changed', self.update)
            self.args.show_all()
            self.args.set_visible(bool(self.fields))
            GLib.idle_add(self.reveal)
        self.update()
        self.layout()

    def reveal(self):
        if self.app.commands is self:
            row = self.rows.get_selected_row()
            if row:
                area = row.get_allocation()
                self.scroll.get_vadjustment().clamp_page(area.y, area.y + area.height)
        return False

    def update(self, *_):
        self.armed = None
        values = {key: entry.get_text() for key, entry in self.fields.items()}
        for key, value in values.items():
            self.values[self.index, key] = value
        text = ''
        message = 'Только вставка, без запуска'
        self.preview.set_text('')
        if self.index is not None:
            cmd = self.library.items[self.index]
            try:
                text = cmd.render(values)
            except ValueError as exc:
                message = str(exc)
            else:
                self.preview.set_markup(''.join(
                    f'<span foreground="#80e7c2">{values[key]}</span>' if key else escape(item)
                    for item, key in parts(cmd.template)))
        self.output.get_hadjustment().set_value(0)
        self.insert.set_sensitive(bool(text))
        self.hint.set_text(message)
        style(self.hint, 'warning', not text)
        return text

    def form(self, adding):
        self.editing, self.adding = True, adding
        self.catalog.hide()
        self.editor.show()
        self.delete.set_visible(not adding)
        self.heading.set_text('Новая команда' if adding else 'Изменить команду')
        folder = self.folder.get_active_text() if self.folder.get_active() > 0 else 'Мои'
        cmd = None if adding else self.library.items[self.index]
        for field, value in [(self.title, cmd.title if cmd else ''), (self.group, cmd.group if cmd else folder),
                             (self.template, cmd.template if cmd else '')]:
            field.set_text(value)
            field.set_position(-1)
        self.form_hint()
        self.layout()
        self.title.grab_focus_without_selecting()

    def form_hint(self, *_):
        self.tip.set_text('До двух параметров, например {container} и {lines}')
        style(self.tip, 'warning', False)

    def persist(self, items):
        if self.app.commands is not self:
            return False
        try:
            self.library.save(items)
        except (ValueError, OSError):
            alert(self.app.window, 'Не удалось сохранить команды',
                  'Проверьте доступ и размер файла. Если он изменился, откройте палитру заново.')
            return False
        return True

    def star(self, index):
        items = list(self.library.items)
        items[index] = replace(items[index], favorite=not items[index].favorite)
        if self.persist(items):
            self.refresh()
            self.query.grab_focus_without_selecting()

    def commit(self):
        if not self.editing or (not self.adding and self.index is None):
            return
        items = list(self.library.items)
        try:
            if self.adding and len(items) >= 256:
                raise ValueError('Не более 256 команд')
            index = 0 if self.adding or self.index is None else self.index
            cmd = Command(self.group.get_text(), self.title.get_text(), self.template.get_text(),
                          not self.adding and items[index].favorite)
        except ValueError as exc:
            self.tip.set_text(str(exc))
            style(self.tip, 'warning', True)
            return
        if self.adding:
            items.insert(0, cmd)
        else:
            items[index] = cmd
        if self.persist(items):
            self.index = index
            self.values.clear()
            self.browse(True)

    def remove(self):
        if not self.editing or self.adding or self.index is None:
            return
        items = list(self.library.items)
        item = items.pop(self.index)
        if alert(self.app.window, 'Удалить команду?', item.title, True) and self.persist(items):
            self.values.clear()
            self.browse(True)

    def keyboard(self, focus, event, key):
        enter = key in ('Return', 'KP_Enter')
        if enter or (focus == self.insert and key == 'space'):
            if event.hardware_keycode in self.held:
                return True  # Never arm a repeat, even if focus has moved.
            self.held.add(event.hardware_keycode)
        if key == 'Escape':
            self.browse() if self.editing else self.close()
            return True
        if not focus or not focus.is_ancestor(self.layer):
            return True
        if event.state & CTRL and key and key.lower() == 'a':
            return True  # GTK's select-all binding would take ownership of PRIMARY.
        if key in ('Tab', 'ISO_Left_Tab'):
            backward = event.state & SHIFT or key == 'ISO_Left_Tab'
            direction = Gtk.DirectionType.TAB_BACKWARD if backward else Gtk.DirectionType.TAB_FORWARD
            if not self.panel.child_focus(direction):
                self.app.window.set_focus(None)
                self.panel.child_focus(direction)
            return True
        if focus == self.query and key in ('Down', 'Up'):
            row = self.rows.get_selected_row()
            if row:
                other = self.rows.get_row_at_index(row.get_index() + (1 if key == 'Down' else -1))
                if other:
                    self.rows.select_row(other)
            return True
        if enter and isinstance(focus, Gtk.Entry):
            if focus == self.query and self.fields:
                next(iter(self.fields.values())).grab_focus_without_selecting()
            return True
        if focus == self.insert and (enter or key == 'space'):
            # Commit on release only. During auto-repeat the terminal never gets
            # focus, and reselecting a row or changing any field disarms the key.
            if not event.state & (CTRL | ALT | SHIFT) and self.insert.is_sensitive():
                self.armed = event.hardware_keycode
            return True
        return False

    def release(self, window, event):
        self.held.discard(event.hardware_keycode)
        if self.armed is None or self.armed != event.hardware_keycode:
            return False
        self.armed = None
        if window.get_focus() == self.insert and self.insert.has_focus():
            self.send()
        return True

    def send(self):
        if (self.app.commands is not self or self.held or self.editing or self.index is None
                or not self.insert.get_mapped() or not self.insert.is_sensitive()):
            return
        text = self.update()
        if not text or self.preview.get_text() != text:
            return
        target, self.target = self.target, None
        if target and self.origin.command_target() == target:
            if self.origin.suggest:
                self.origin.suggest.reset()
            self.origin.term.feed_child(text.encode('utf-8'))
            self.close()
        else:
            self.close()
            notice(self.app, 'Сеанс изменился. Команда не вставлена')

    def close(self):
        if self.app.commands is not self:
            return
        self.app.commands = self.target = self.armed = None
        self.values.clear()
        self.fields.clear()
        self.app.overlay.disconnect(self.position_id)
        if self.pending_layout:
            GLib.source_remove(self.pending_layout)
        self.app.window.disconnect(self.release_id)
        self.layer.grab_remove()
        self.layer.destroy()
        if not self.app.closed and self.app.ws.focus is self.origin and self.origin.live:
            self.origin.term.grab_focus()
