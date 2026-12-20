"""Private SSH Bash history. The only insertion target is this overlay's field."""
from vp_commands_ui import Field  # Single-line editor without clipboard/PRIMARY transfers.
from vp_gtk import ALT, CTRL, SHIFT, Gdk, GLib, Gtk, Pango, label, pack, shortcut_key, style
from vp_history import Reader
from vp_manager import control
from vp_suggest import allowed


class BashHistory:
    inline = False

    def __init__(self, pane, route):
        self.origin, self.app, self.route = pane, pane.app, route
        self.epoch = self.app.ws.lock_epoch
        target = getattr(route[-1], 'endpoint', route[-1])
        self.host = target.label + (':22' if target.port == 22 else '')
        self.state, self.worker = 'ask', None
        self.items = self.hits = ()
        self.index = 0
        self.buttons, self.labels = [], []
        self.panel = None
        self.draft = Field('Черновик SSH · без отправки' if self.inline else 'Черновик команды',
                           search=not self.inline)
        self.draft.set_max_length(512)
        self.build()
        self.timer = GLib.timeout_add(100, self.tick)

    def ask_box(self):
        self.panel = box = style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6), 'ssh-manager')
        box.set_halign(Gtk.Align.CENTER)
        box.set_valign(Gtk.Align.CENTER)
        box.set_size_request(424, -1)
        box.get_accessible().set_name('История Bash')
        head = pack(box, Gtk.Box(spacing=8))
        pack(head, style(label('История Bash'), 'heading'), True)
        self.cancel = control(head, 'Не сейчас', self.cancel_action, 'Не читать историю')
        address = pack(box, style(Gtk.Label(label=self.host, xalign=0), 'jade'))
        address.set_line_wrap(True)
        address.set_line_wrap_mode(Pango.WrapMode.CHAR)
        address.set_max_width_chars(44)
        self.status = pack(box, Gtk.Label(xalign=0))
        self.status.set_line_wrap(True)
        self.status.set_max_width_chars(46)
        self.status.set_text('История выключена. Прочитать ~/.bash_history через открытый SSH? '
                             'Там могут быть личные команды и секреты. Фильтр скроет не всё.')
        self.grant = style(control(box, 'Разрешить для черновика' if self.inline else 'Разрешить на сеанс',
                                   self.allow), 'primary')
        return box

    def cancel_action(self):
        self.close()

    def build(self):
        box = self.ask_box()
        pack(box, self.draft)
        self.draft.connect('changed', self.refresh)
        # Reuse three rows and page by index. No signal closures holding text,
        # retained list models, tooltips or labels with untrusted markup.
        for i in range(3):
            button = pack(box, Gtk.Button())
            text = label()
            button.add(text)
            button.set_can_focus(False)
            button.connect('clicked', lambda _, row=i: self.insert(self.first + row))
            self.buttons.append(button)
            self.labels.append(text)
        self.help = pack(box, style(label('↑ ↓ выбор · Tab или щелчок — в черновик · Esc — очистить'), 'muted'))
        self.app.overlay.add_overlay(box)
        box.show_all()
        for widget in (self.draft, *self.buttons, self.help):
            widget.hide()
        box.grab_add()
        self.cancel.grab_focus()

    def valid(self):
        if self.app.history is not self:
            return False
        if (self.app.closed or self.epoch != self.app.ws.lock_epoch or self.app.ws.focus is not self.origin
                or not self.origin.history_eligible() or self.origin.monitor_route() != self.route):
            self.close(False)
            return False
        return True

    def allow(self):
        if self.state != 'ask' or not self.valid():
            return
        self.state = 'loading'
        self.grant.hide()
        self.cancel.set_label('Отмена')
        self.cancel.grab_focus()
        self.status.set_text('Читаем сохранённую историю…')
        self.worker = Reader(self.route[:3], ranked=True) if self.inline else Reader(self.route[:3])
        try:
            self.worker.start()
        except RuntimeError:
            self.tick()  # No worker started: same unavailable state as a failed read.

    def tick(self):
        if not self.valid():
            return False
        if self.state == 'loading' and self.worker and not self.worker.is_alive():
            result = self.worker.result
            self.worker.close()
            self.ready(result)
        return self.state != 'off'

    def ready(self, result):
        self.cancel.set_label('Отключить')
        if result is None:
            self.state = 'unavailable'
            self.status.set_text('История недоступна. Проверьте файл, права, размер и Python 3 на сервере.')
        elif not result:
            self.state = 'empty'
            self.status.set_text('В сохранённой истории нет подходящих команд.')
        else:
            self.state, self.items = 'ready', result
            self.draft.show()
            self.help.show()
            self.draft.grab_focus_without_selecting()
            self.refresh()

    def refresh(self, *_):
        if self.state != 'ready' or not self.valid():
            return
        needle = self.draft.get_text().strip().casefold()
        self.hits = tuple(s for s in self.items if needle in s.casefold()) if len(needle) >= 2 else ()
        self.index = 0
        self.render()

    @property
    def first(self):
        return self.index // len(self.buttons) * len(self.buttons)

    def render(self):
        if self.hits:
            message = f'Черновик · {self.index + 1} из {len(self.hits)} · Enter не отправляет команду'
        elif len(self.draft.get_text().strip()) < 2:
            message = 'Черновик · введите хотя бы два символа'
        else:
            message = 'Черновик · совпадений нет'
        self.status.set_text(message)
        for n, (button, text) in enumerate(zip(self.buttons, self.labels), self.first):
            text.set_text(self.hits[n] if n < len(self.hits) else '')
            style(button, 'chosen', n == self.index)
            button.set_visible(n < len(self.hits))

    def insert(self, index):
        if self.valid() and 0 <= index < len(self.hits):
            self.draft.set_text(self.hits[index])
            self.draft.set_position(-1)
            self.draft.grab_focus_without_selecting()

    def keyboard(self, focus, event):
        if not self.valid():
            return True
        key = Gdk.keyval_name(event.keyval)
        if key == 'Escape':
            self.close()
            return True
        if not focus or not focus.is_ancestor(self.panel) or event.state & (CTRL | ALT):
            return True
        if key in ('Return', 'KP_Enter', 'ISO_Enter'):
            if focus == self.grant:
                self.allow()
            return True
        if focus == self.draft:
            if key in ('Up', 'Down'):
                if self.hits:
                    self.index = (self.index + (1 if key == 'Down' else -1)) % len(self.hits)
                    self.render()
                return True
            if key == 'Tab' and not event.state & SHIFT:
                self.insert(self.index)
                return True
        if key in ('Tab', 'ISO_Left_Tab'):
            other = self.grant if self.state == 'ask' else self.draft
            if self.state in ('ask', 'ready') and focus == self.cancel:
                other.grab_focus()
            else:
                self.cancel.grab_focus()
            return True
        return False

    def close(self, restore=True):
        if self.app.history is not self:
            return
        self.state = 'off'
        self.app.history = None
        GLib.source_remove(self.timer)
        if self.worker:
            self.worker.close()
        self.items = self.hits = ()
        self.draft.set_text('')
        for text in self.labels:
            text.set_text('')
        self.panel.grab_remove()
        self.panel.destroy()
        if restore and not self.app.closed and self.app.ws.focus is self.origin and self.origin.live:
            self.origin.term.grab_focus()


def draft_layout(w, h, x, y, cell, line, footer, row, count=5):
    """Place the editor beside the cursor; flip the list independently."""
    width = min(514, w - 8)
    left = max(4, min(x - 86, w - width - 4))
    at = y + cell + 3 if h - y - cell >= line + 6 else y - line - 3
    at = max(3, min(at, h - line - 3))
    above, below = at - 5, h - at - line - 5
    rows = min(5, count, max(1, (max(above, below) - footer) // row))
    size = footer + row * rows
    if max(above, below) < size:
        at = 3 if below >= above else h - line - 3
    top = at + line + 2 if h - at - line >= size + 5 else at - size - 2
    return left, at, width, top, rows


class InlineDraft(BashHistory):
    """An explicit private editor, never a proxy for the remote PTY."""
    inline = True

    def build(self):
        self.options = self.app.hints
        self.pending = self.handler = 0
        self.expanded = self.details = self.composing = False
        self.geometry = None
        self.rows = 5
        if self.options.history:
            box = self.ask_box()
            self.app.overlay.add_overlay(box)
            box.show_all()
            box.grab_add()
            self.cancel.grab_focus()
        else:
            self.ready(())

    def valid(self):
        if not super().valid():
            return False
        if self.app.hints is not self.options or not allowed(self.origin):
            self.close()
            return False
        return True

    def cancel_action(self):
        if self.state == 'ask' and self.options.popular and self.valid():
            self.ready(())
        else:
            self.close()

    def ready(self, result):
        if self.panel is not None:
            self.panel.grab_remove()
            self.panel.destroy()
        if not self.worker:
            self.source = 'Только справочник'
        elif result is None:
            self.source = 'История недоступна'
        elif not result:
            self.source = 'История пуста'
        else:
            self.source = 'История и справочник' if self.options.popular else 'История сервера'
        self.items = self.options.rows(result or ())
        self.panel = Gtk.Fixed()
        self.line = style(Gtk.Box(spacing=5), 'hint-card')
        self.panel.put(self.line, 0, 0)
        caption = pack(self.line, style(Gtk.Label(label='Черновик'), 'jade'))
        caption.set_tooltip_text('SSH · ' + self.host + '\n' + self.source + ' · без отправки в терминал')
        field = pack(self.line, Gtk.Overlay(), True)
        field.add(self.draft)
        # GtkEntry hides its own placeholder on focus. Keep the read outcome
        # visible until the user actually starts typing.
        self.hint = style(label(), 'muted')
        self.hint.set_text(self.source + ' · без отправки')
        self.hint.set_margin_start(9)
        field.add_overlay(self.hint)
        field.set_overlay_pass_through(self.hint, True)
        self.ghost = style(Gtk.Label(), 'hint-ghost')
        self.badge = style(Gtk.Button(), 'hint-count')
        self.badge.set_can_focus(False)
        self.badge.set_tooltip_text(self.app.keys.hint('Показать варианты', 'suggest'))
        self.badge.connect('clicked', lambda _: self.toggle_list())
        for widget in (self.ghost, self.badge):
            widget.set_halign(Gtk.Align.START)
            widget.set_valign(Gtk.Align.CENTER)
            field.add_overlay(widget)
        field.set_overlay_pass_through(self.ghost, True)
        self.cancel = control(self.line, '×', self.close, 'Закрыть и очистить · Esc')
        self.cancel.set_can_focus(False)
        self.pick = style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL), 'hint-card')
        self.panel.put(self.pick, 0, 0)
        self.tags = []
        for i in range(5):
            button = pack(self.pick, Gtk.Button())
            row = Gtk.Box(spacing=6)
            button.add(row)
            self.labels.append(pack(row, style(label(), 'hint-command'), True))
            self.tags.append(pack(row, style(label(), 'muted')))
            button.set_can_focus(False)
            button.connect('clicked', lambda _, n=i: self.insert(self.first + n))
            self.buttons.append(button)
        foot = pack(self.pick, Gtk.Box(spacing=4))
        self.status = pack(foot, style(label(), 'muted'), True)
        self.more = style(control(foot, 'Подробнее…', self.toggle_details, 'Поиск по части команды · F2'), 'jade')
        self.more.set_can_focus(False)
        self.app.overlay.add_overlay(self.panel)
        self.panel.show_all()
        self.pick.hide()
        self.ghost.hide()
        self.badge.hide()
        self.panel.grab_add()
        self.draft.grab_focus_without_selecting()
        self.state = 'ready'
        self.draft.connect('changed', self.refresh)
        self.draft.connect('notify::cursor-position', self.resized)
        self.draft.connect('preedit-changed', self.preedit)
        self.handler = self.app.overlay.connect_after('size-allocate', self.resized)
        self.resized()

    def preedit(self, _, text):
        self.composing = bool(text)
        self.resized()

    def resized(self, *_):
        if self.state == 'ready' and not self.pending:
            self.pending = GLib.idle_add(self.layout)

    def layout(self):
        self.pending = 0
        if self.state != 'ready' or self.app.history is not self:
            return False
        overlay, t = self.app.overlay, self.origin.term
        point = t.translate_coordinates(overlay, 0, 0)
        if not point:
            return False
        # Only VTE cursor geometry, never its text. Tiny splits can borrow
        # space within the overlay without changing the terminal grid.
        ox, oy = point
        w, h = t.get_allocated_width(), t.get_allocated_height()
        col, row = t.get_cursor_position()
        cell = t.get_char_height()
        cx = col * t.get_char_width() + 10
        cy = (row - int(t.get_vadjustment().get_value())) * cell + 6
        if w < 208:
            cx, ox, w = cx + ox, 0, overlay.get_allocated_width()
        if h < 128:
            cy, oy, h = cy + oy, 0, overlay.get_allocated_height()
        line = max(38, self.line.get_preferred_height()[0])
        x, y, width, top, rows = draft_layout(w, h, cx, cy, cell, line, 38, 28,
                                               len(self.hits) if self.expanded else 0)
        geometry = (ox+x, oy+y, width, oy+top, rows)
        if self.geometry != geometry:
            self.geometry = geometry
            self.line.set_size_request(width, line)
            self.pick.set_size_request(width, -1)
            self.panel.move(self.line, ox+x, oy+y)
            self.panel.move(self.pick, ox+x, oy+top)
            self.rows = max(1, rows)
            self.render()
        self.show_suffix()
        return False

    def at_end(self):
        return not self.composing and self.draft.get_position() == len(self.draft.get_text())

    def suffix(self):
        if self.details or not self.hits or not self.at_end():
            return '', 0, 0
        field = self.draft
        text = field.get_text()
        cmd = self.hits[self.index][0]
        if not cmd.startswith(text) or len(text) < self.options.minimum:
            return '', 0, 0
        start = field.get_layout_offsets()[0] + field.get_layout().get_pixel_size()[0] + 1
        suffix = cmd[len(text):]
        end = start + field.create_pango_layout(suffix).get_pixel_size()[0]
        if start < 0 or end > field.get_allocated_width() - 6:
            return '', 0, 0
        return suffix, start, end

    def show_suffix(self):
        self.hint.set_visible(not self.composing and not self.draft.get_text())
        suffix, start, end = self.suffix()
        if suffix:
            self.ghost.set_margin_start(start)
            if self.ghost.get_text() != suffix:
                self.ghost.set_text(suffix)
        self.ghost.set_visible(bool(suffix))
        count = (suffix and self.options.count and not self.expanded
                 and end + 62 <= self.draft.get_allocated_width())
        if count:
            caption = f'{len(self.hits)} ⌄'
            if self.badge.get_label() != caption:
                self.badge.set_label(caption)
            self.badge.set_margin_start(end + 6)
        self.badge.set_visible(bool(count))

    def refresh(self, *_):
        if self.state != 'ready':
            return
        self.ghost.hide()
        self.badge.hide()
        self.index = 0
        self.hits = self.options.matches(self.items, self.draft.get_text(), details=self.details)
        self.render()
        self.resized()

    @property
    def first(self):
        return max(0, min(self.index - self.rows // 2, len(self.hits) - self.rows))

    def render(self):
        self.pick.set_visible(self.expanded)
        if not self.expanded:
            return
        for i, button in enumerate(self.buttons):
            n = self.first + i
            visible = i < self.rows and n < len(self.hits)
            cmd, desc = self.hits[n] if visible else ('', '')
            self.labels[i].set_text(cmd)
            self.tags[i].set_text(desc)
            self.tags[i].set_width_chars(9 if self.geometry and self.geometry[2] < 310 else 16)
            style(button, 'chosen', n == self.index)
            button.set_visible(visible)
        if not self.items:
            message = self.source
        elif self.hits:
            mode = 'Поиск по части' if self.details else '↑ ↓ · Tab'
            message = f'{self.index+1}/{len(self.hits)} · {mode}'
        elif not self.details and len(self.draft.get_text()) < self.options.minimum:
            message = f'От {self.options.minimum} символов'
        else:
            message = 'Нет совпадений'
        self.status.set_text(message)
        self.more.set_label('К началу' if self.details else 'Подробнее…')

    def toggle_list(self):
        if self.state == 'ready' and self.valid():
            self.expanded, self.details = not self.expanded, False
            self.refresh()
            self.draft.grab_focus_without_selecting()

    def toggle_details(self):
        if self.expanded and self.valid():
            self.details = not self.details
            self.refresh()
            self.draft.grab_focus_without_selecting()

    def insert(self, index):
        if self.state != 'ready' or not self.valid() or not 0 <= index < len(self.hits):
            return
        command = self.hits[index][0]
        self.expanded = self.details = False
        self.draft.set_text(command)
        self.draft.set_position(-1)
        self.draft.grab_focus_without_selecting()
        self.hits = ()
        self.ghost.hide()
        self.badge.hide()
        self.pick.hide()

    def keyboard(self, focus, event):
        if self.state != 'ready':
            return super().keyboard(focus, event)
        if not self.valid():
            return True
        key = shortcut_key(self.app.window, event)
        if key == 'Escape':
            if self.expanded:
                self.toggle_list()
            else:
                self.close()
            return True
        if not key or focus != self.draft or key in ('Return', 'KP_Enter', 'ISO_Enter'):
            return True
        ctrl, shift, alt = (bool(event.state & mod) for mod in (CTRL, SHIFT, ALT))
        if self.app.keys.lookup(key, ctrl, shift, alt) == 'suggest':
            self.toggle_list()
            return True
        if ctrl or alt or key == 'ISO_Left_Tab':
            return True
        if key == 'Tab':
            if self.expanded and not shift:
                self.insert(self.index)
            return True
        if not shift and key == 'Right' and self.ghost.get_visible() and self.suffix()[0]:
            self.insert(self.index)
            return True
        if self.expanded and not shift:
            if key == 'F2':
                self.toggle_details()
                return True
            if key in ('Up', 'Down'):
                if self.hits:
                    self.index = (self.index + (1 if key == 'Down' else -1)) % len(self.hits)
                    self.render()
                    self.resized()
                return True
        return False

    def close(self, restore=True):
        if self.app.history is not self:
            return
        if self.pending:
            GLib.source_remove(self.pending)
        if self.handler:
            self.app.overlay.disconnect(self.handler)
        if self.state == 'ready':
            self.ghost.set_text('')
            for tag in self.tags:
                tag.set_text('')
        super().close(restore)
