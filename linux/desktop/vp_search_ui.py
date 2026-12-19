"""Temporary GTK viewer. Read rendered text, never interact with the PTY."""

from html import escape

from vp_gtk import GLib, Gtk, Pango, Vte, label, pack, style
from vp_manager import control
from vp_search import LEVELS, accepted, matches, render, snapshot

VERTICAL = Gtk.Orientation.VERTICAL
HORIZONTAL = Gtk.Orientation.HORIZONTAL


class Query(Gtk.Entry):
    """Single-line entry without selection exports (including X11 PRIMARY)."""

    def __init__(self):
        super().__init__(placeholder_text='Найти текст', max_length=256, width_chars=6)
        self.get_accessible().set_name('Поиск по выводу')
        self.set_input_hints(Gtk.InputHints.NO_SPELLCHECK)
        self.set_input_purpose(Gtk.InputPurpose.PASSWORD)
        self.set_icon_from_icon_name(Gtk.EntryIconPosition.PRIMARY, 'system-search-symbolic')
        self.drag_dest_unset()

    def do_grab_focus(self):
        Gtk.Widget.do_grab_focus(self)

    def do_move_cursor(self, step, count, extend):
        Gtk.Entry.do_move_cursor(self, step, count, False)

    def do_copy_clipboard(self):
        pass

    def do_cut_clipboard(self):
        pass

    def do_button_press_event(self, event):
        self.grab_focus_without_selecting()
        return True

    def do_popup_menu(self):
        return True


def read_tail(term, count):
    """Divide a bounded history budget among the open panes, including hidden tabs."""
    columns = term.get_column_count()
    if not 0 < columns <= 2048:
        return [], True
    adj = term.get_vadjustment()
    end = int(adj.get_upper()) - 1
    lower = int(adj.get_lower())
    cursor = term.get_cursor_position()[1]
    if not end - term.get_row_count() < cursor <= end:
        # Alternate screen with absolute cursor coordinates: visible text only.
        text = term.get_text_format(Vte.Format.TEXT)
        partial = True
    else:
        limit = min(12000 // count, 2_000_000 // (count * columns))
        start = max(lower, end + 1 - limit)
        partial = start > lower
        if hasattr(term, 'get_text_range_format'):
            text = term.get_text_range_format(Vte.Format.TEXT, start, 0, end, columns)
        else:
            text = term.get_text_range(start, 0, end, columns - 1, None, None)
    lines, clipped = snapshot((text if isinstance(text, str) else text[0]) or '',
                              1_000_000 // count, 12000 // count)
    return lines, partial or clipped


def combo(box, title, names):
    widget = pack(box, Gtk.ComboBoxText())
    widget.get_accessible().set_name(title)
    for name in names:
        widget.append_text(name)
    widget.set_active(0)
    return widget


class OutputSearch:
    def __init__(self, app):
        self.app = app
        self.drawer = self.paused = self.more = False
        self.rows, self.watch = {}, {}
        self.hits, self.index = [], 0
        self.dirty, self.partial = set(), set()
        self.timer = self.reveal_id = 0
        self.layout_mode = None
        self.layer = style(Gtk.EventBox(), 'output-search')
        self.body = Gtk.Box(orientation=VERTICAL)
        self.layer.add(self.body)
        self.tools = pack(self.body, style(Gtk.Box(orientation=VERTICAL, spacing=5), 'files'))
        self.heading = pack(self.tools, style(label('Поиск по выводу'), 'heading'))
        self.groups = pack(self.tools, Gtk.Box(spacing=5))
        search = pack(self.groups, Gtk.Box(spacing=5), True)
        self.query = pack(search, Query(), True)
        self.count = pack(search, style(Gtk.Label(), 'muted'))
        self.prev = control(search, 'Назад', lambda: self.move(-1), 'Назад · Shift+Enter', 'go-up-symbolic')
        self.next = control(search, 'Дальше', lambda: self.move(1), 'Дальше · Enter', 'go-down-symbolic')
        opts = pack(self.groups, Gtk.Box(spacing=3))
        self.scope = combo(opts, 'Где искать', ['Эта область', 'Все вкладки'])
        self.level = combo(opts, 'Уровни', ['Все уровни', 'WARN и выше', 'Ошибки', 'INFO', 'DEBUG'])
        self.pause = control(opts, 'Ⅱ  Пауза', self.hold, 'Остановить только просмотр, не процесс')
        pack(opts, Gtk.Box(), True)
        self.switcher = control(opts, 'Список', self.switch, 'Список совпадений')
        control(opts, 'Закрыть', self.close, 'Закрыть · Esc', 'window-close-symbolic')
        self.results = pack(self.tools, Gtk.ScrolledWindow(), True)
        self.results.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.store = Gtk.ListStore(str)
        self.tree = Gtk.TreeView(model=self.store, headers_visible=False, enable_search=False,
                                 activate_on_single_click=True)
        self.tree.get_accessible().set_name('Совпадения')
        cell = Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.END, xpad=7, ypad=6)
        self.tree.append_column(Gtk.TreeViewColumn('', cell, markup=0))
        self.tree.connect('row-activated', self.pick)
        self.results.add(self.tree)
        self.screen = pack(self.body, Gtk.Box(orientation=VERTICAL), True)
        self.scroll = pack(self.screen, Gtk.ScrolledWindow(), True)
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.preview = style(Gtk.Label(xalign=0, yalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR), 'context')
        self.preview.set_max_width_chars(1)
        self.preview.connect('size-allocate', self.request_reveal)
        self.scroll.add(self.preview)
        self.note = pack(self.screen, style(label(), 'caption'))
        for widget in self.query, self.scope, self.level:
            widget.connect('changed', self.changed)
        app.overlay.add_overlay(self.layer)
        self.layer.show_all()
        self.layer.grab_add()
        self.resize_id = app.overlay.connect('size-allocate', self.layout)
        self.layout()
        self.query.grab_focus_without_selecting()
        panes = [p for page in app.ws.pages for p in page.panes]
        if len(panes) > 128:
            panes = [app.ws.focus] + [p for p in panes if p is not app.ws.focus][:127]
        self.limited = len(panes) < sum(len(page.panes) for page in app.ws.pages)
        for pane in panes:
            self.watch[pane] = pane.term.connect('contents-changed', self.output, pane)
        self.capture(self.watch)
        self.refresh()

    def layout(self, *_):
        width = self.app.overlay.get_allocated_width()
        side = self.drawer and width >= 800
        mode = (self.drawer, side, width < 735)
        if self.layout_mode == mode:
            return
        self.layout_mode = mode
        self.body.set_orientation(HORIZONTAL if side else VERTICAL)
        self.body.reorder_child(self.tools, 1 if side else 0)
        self.groups.set_orientation(VERTICAL if side or width < 735 else HORIZONTAL)
        self.heading.set_visible(side)
        self.tools.set_size_request(385 if side else -1, -1)
        self.results.set_size_request(-1, -1 if side else 108)
        self.results.set_visible(self.drawer)

    def capture(self, panes):
        for pane in panes:
            try:
                self.rows[pane], clipped = read_tail(pane.term, len(self.watch))
            except (GLib.Error, AttributeError, TypeError, RuntimeError, OverflowError, ValueError):
                self.rows[pane], clipped = [], True
            if clipped:
                self.partial.add(pane)
            else:
                self.partial.discard(pane)

    def forget(self, pane):
        # Keep the keyboard grab: an asynchronous shell exit must never redirect
        # the user's remaining query into another terminal.
        if pane in self.watch:
            pane.term.disconnect(self.watch.pop(pane))
        self.rows.pop(pane, None)
        self.dirty.discard(pane)
        self.partial.discard(pane)
        if self.app.ws.focus:
            self.refresh()
            self.query.grab_focus_without_selecting()

    def output(self, term, pane):
        if pane not in self.dirty:
            self.dirty.add(pane)
            self.status()
        if not self.paused and not self.timer:
            self.timer = GLib.timeout_add(350, self.flush)

    def flush(self):
        self.timer = 0
        if self.dirty and not self.paused:
            self.capture(self.dirty)
            self.dirty.clear()
            self.refresh(reset=False)
        return False

    def hold(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
        self.paused = not self.paused
        self.pause.set_label('▷  Продолжить' if self.paused else 'Ⅱ  Пауза')
        style(self.pause, 'hold', self.paused)
        self.flush()
        self.status()
        self.query.grab_focus_without_selecting()

    def switch(self):
        self.drawer = not self.drawer
        self.switcher.set_label('Строка' if self.drawer else 'Список')
        self.switcher.set_tooltip_text('Свернуть список' if self.drawer else 'Список совпадений')
        style(self.switcher, 'jade', self.drawer)
        self.layout()
        self.refresh(reset=False)
        self.query.grab_focus_without_selecting()

    def changed(self, widget):
        if self.app.search is self:
            self.refresh()
            if widget is not self.query:
                self.query.grab_focus_without_selecting()

    def title(self, pane):
        page = self.app.ws.owner(pane)
        if not page:
            return 'Область закрыта'
        text = page.title or (pane.manual.label if pane.manual else pane.title)
        if len(page.panes) > 1:
            text += ' · ' + str(page.panes.index(pane) + 1)
        return text

    def refresh(self, reset=True):
        focus = self.app.ws.focus
        rows = self.rows if self.scope.get_active() else {focus: self.rows.get(focus, [])}
        self.group = tuple(LEVELS)[self.level.get_active()]
        previous = self.hits[self.index] if self.hits and not reset else None
        self.hits, self.more = matches(rows, self.query.get_text(), self.group)
        self.index = self.hits.index(previous) if previous in self.hits else 0
        self.store.clear()
        if self.drawer:
            for pane, i, a, b in self.hits:
                name = escape(self.title(pane))
                text = render(self.rows[pane][i], [(a, b)], a, 62, self.app.log_mode != 'off')
                self.store.append([f'<span font_desc="Sans 9" foreground="#91c9bc">{name}</span>\n{text}'])
        self.show()

    def pick(self, tree, path, column):
        index = path.get_indices()[0]
        if index < len(self.hits):
            self.index = index
            self.show()
            self.query.grab_focus_without_selecting()

    def move(self, delta):
        if self.hits:
            self.index = (self.index + delta) % len(self.hits)
            self.show()
        self.query.grab_focus_without_selecting()

    def show(self):
        ws = self.app.ws
        pane = ws.focus
        active = target = None
        marks = {}
        if self.hits:
            pane, active, target, _ = self.hits[self.index]
            page = ws.owner(pane)
            if not page or not pane.live:
                self.forget(pane)
                return
            if pane is not ws.focus:
                ws.page, page.current = page, pane
                self.app.activate()
            if self.drawer:
                path = Gtk.TreePath.new_from_indices([self.index])
                self.tree.get_selection().select_path(path)
                self.tree.scroll_to_cell(path, None, True, .5, 0)
            for source, i, a, b in self.hits:
                if source is pane:
                    marks.setdefault(i, []).append((a, b))
        count = f'{self.index+1} / {len(self.hits)}' + ('+' if self.more else '') if self.hits else ''
        self.count.set_text(count or ('Не найдено' if self.query.get_text() or self.group else ''))
        self.prev.set_sensitive(bool(self.hits))
        self.next.set_sensitive(bool(self.hits))
        lines = self.rows.get(pane, [])
        indexes = [i for i, line in enumerate(lines) if accepted(line, self.group)]
        mid = indexes.index(active) if active is not None else len(indexes)
        first = max(0, mid - (18 if self.hits else 40))
        fragments = []
        # Pango uses UTF-8 byte indices. Aim at the match, not the beginning
        # of its line: a single soft-wrapped record can span several screens.
        self.anchor = None
        if active is not None:
            prefix = sum(len(lines[j].encode()) + 1 for j in indexes[first:mid])
            self.anchor = prefix + len(lines[active][:target].encode())
        for i in indexes[first:mid + 21]:
            chosen = i == active
            text = render(lines[i], marks.get(i, []), target if chosen else None, 2048, self.app.log_mode != 'off')
            fragments.append('<span background="#19383c">' + text + '</span>' if chosen else text)
        self.preview.set_markup('\n'.join(fragments) or 'Нет строк для просмотра')
        self.request_reveal()
        self.status()

    def request_reveal(self, *_):
        if not self.reveal_id:
            self.reveal_id = GLib.idle_add(self.reveal, priority=GLib.PRIORITY_LOW)

    def reveal(self):
        self.reveal_id = 0
        adj = self.scroll.get_vadjustment()
        if self.anchor is None:
            adj.set_value(adj.get_upper())
        else:
            pos = self.preview.get_layout().index_to_pos(self.anchor)
            adj.set_value(pos.y / Pango.SCALE - adj.get_page_size() / 2 + 16)
        return False

    def status(self):
        parts = []
        if self.dirty:
            parts.append('Новый вывод')
        parts.append('Просмотр на паузе' if self.paused else 'Снимок')
        if self.partial or self.limited:
            parts.append('Часть истории')
        if self.group:
            parts.append(self.level.get_active_text())
        parts.append(self.title(self.app.ws.focus))
        parts.append('Esc — в терминал')
        self.note.set_text('   /   '.join(parts))

    def keyboard(self, focus, key, ctrl, shift, alt):
        if key == 'Escape':
            self.close()
            return True
        if not focus or not focus.is_ancestor(self.layer):
            return True
        if focus == self.query and key in ('Return', 'KP_Enter', 'Up', 'Down'):
            self.move(-1 if shift or key == 'Up' else 1)
            return True
        if key in ('Tab', 'ISO_Left_Tab'):
            direction = Gtk.DirectionType.TAB_BACKWARD if shift else Gtk.DirectionType.TAB_FORWARD
            if not self.layer.child_focus(direction):
                self.app.window.set_focus(None)
                self.layer.child_focus(direction)
            return True
        return ctrl and key.lower() == 'a'

    def close(self):
        if self.app.search is not self:
            return
        self.app.search = None
        for timer in self.timer, self.reveal_id:
            if timer:
                GLib.source_remove(timer)
        self.app.overlay.disconnect(self.resize_id)
        for pane, handler in self.watch.items():
            pane.term.disconnect(handler)
        self.watch.clear()
        self.rows.clear()
        self.hits.clear()
        self.partial.clear()
        self.dirty.clear()
        # Stop GTK 3's fading scroll indicators before their widgets go away.
        # A quick reopen can otherwise dispatch a frame on a destroyed bar.
        self.scroll.set_overlay_scrolling(False)
        self.results.set_overlay_scrolling(False)
        self.store.clear()
        self.query.set_text('')
        self.preview.set_text('')
        self.note.set_text('')
        self.layer.grab_remove()
        self.layer.destroy()
        if not self.app.closed:
            self.app.activate()
