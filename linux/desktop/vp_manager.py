"""On-demand GTK SSH picker and profile editor. No session starts on save."""

import os
from dataclasses import replace

from vp_core import AUTH, PROFILE_COLORS, Endpoint, SSHProfile, editor_layout, profile_file
from vp_gtk import GLib, Gtk, Pango, alert, label, pack, style

VIEWS = {"palette": "Палитра", "drawer": "Панель", "catalog": "Каталог"}
TITLES = {"palette": "Быстрое подключение", "drawer": "Серверы", "catalog": "SSH-подключения"}

VERTICAL = Gtk.Orientation.VERTICAL


def row_window(count, index, page):
    """Keep the viewport and a buffer on each side, aligned to whole blocks."""
    block = max(16, page)
    first = max(0, index // block - 1) * block
    return first, min(count, first + 3 * block)


def control(box, text, callback, tip=None, icon=None):
    widget = Gtk.Button()
    if icon:
        widget.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.MENU))
        widget.get_accessible().set_name(text)
    else:
        widget.set_label(text)
    widget.set_tooltip_text(tip or text)
    widget.connect("clicked", lambda _: callback())
    return pack(box, widget)


def field(title, hint, length):
    item = Gtk.Entry(placeholder_text=hint, max_length=length, width_chars=8)
    item.get_accessible().set_name(title)
    return item


def text(widget, value):
    widget.set_text(value)
    widget.set_tooltip_text(value or None)


class Manager:
    def __init__(self, app, book, beside, view):
        self.app, self.book, self.beside = app, book, beside
        self.origin = app.ws.focus
        self.view = view
        self.editing = False
        self.chooser = self.preview = None
        self.matches = []
        self.index = 0
        self.row_height = 1
        self.pending_reveal = False
        self.layer = style(Gtk.EventBox(), "ssh-shade")
        self.panel = style(Gtk.Box(orientation=VERTICAL, spacing=8), "ssh-manager")
        self.layer.add(self.panel)
        app.overlay.add_overlay(self.layer)
        self.build()
        self.layer.show_all()
        self.layer.grab_add()
        self.viewport_size = None
        self.pending_import_layout = None
        self.resize_id = app.overlay.connect("size-allocate", self.resized)
        self.switch(view)

    def build(self):
        head = pack(self.panel, Gtk.Box(spacing=4))
        self.title = pack(head, style(label(), "heading"), True)
        self.import_button = control(head, "Импорт…", self.choose_import, "Импорт из OpenSSH")
        self.import_mode = control(head, "Подробно", self.toggle_import)
        self.import_mode.set_no_show_all(True)
        self.add = control(
            head, "+ Новый", self.create, self.app.keys.hint("Новый профиль", "profile_new")
        )
        self.remove = style(control(head, "Удалить", self.delete), "danger")
        self.remove.set_no_show_all(True)
        control(head, "Закрыть", self.back, "Назад · Esc", "window-close-symbolic")
        self.pages = pack(self.panel, Gtk.Stack(homogeneous=False), True)
        self.browser = Gtk.Box(orientation=VERTICAL, spacing=7)
        self.pages.add_named(self.browser, "browser")
        self.query = pack(
            self.browser, field("Поиск или адрес", "Имя, группа или user@host:22", 342)
        )
        self.query.set_icon_from_icon_name(Gtk.EntryIconPosition.PRIMARY, "system-search-symbolic")
        self.query_signal = self.query.connect("changed", lambda *_: self.refresh())
        self.query.connect("activate", lambda *_: self.open_selected())
        self.filters = pack(self.browser, Gtk.Box(spacing=6))
        self.stars = pack(self.filters, Gtk.ToggleButton(label="Избранное"))
        self.star_signal = self.stars.connect("toggled", lambda *_: self.refresh())
        self.groups = pack(self.filters, Gtk.ComboBoxText(), True)
        self.groups.get_accessible().set_name("Фильтр по группе")
        for cell in self.groups.get_cells():
            cell.set_property("ellipsize", Pango.EllipsizeMode.END)
            cell.set_property("max-width-chars", 16)
        self.group_signal = self.groups.connect("changed", lambda *_: self.refresh())
        self.body = pack(self.browser, Gtk.Box(spacing=12), True)
        self.scroll = pack(self.body, Gtk.ScrolledWindow(), True)
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.rows = Gtk.ListBox(activate_on_single_click=False)
        self.rows.get_accessible().set_name("Серверы")
        self.selection_signal = self.rows.connect("row-selected", self.selected)
        self.rows.connect("row-activated", self.activate_row)
        self.empty = style(
            Gtk.Label(label="Нет профилей", wrap=True, justify=Gtk.Justification.CENTER), "muted"
        )
        self.rows.set_placeholder(self.empty)
        # Spacers keep the native scroll range without a widget per saved server.
        self.results = Gtk.Box(orientation=VERTICAL)
        self.above = pack(self.results, Gtk.Box())
        pack(self.results, self.rows, True)
        self.below = pack(self.results, Gtk.Box())
        self.scroll.add(self.results)
        self.adjustment = self.scroll.get_vadjustment()
        self.scroll_signals = [
            self.adjustment.connect(signal, self.scrolled)
            for signal in ("value-changed", "changed")
        ]
        self.results.connect_after("size-allocate", self.allocated)
        self.details = pack(
            self.body, style(Gtk.Box(orientation=VERTICAL, spacing=6), "ssh-details")
        )
        self.details.set_size_request(222, -1)
        self.detail_name = pack(self.details, style(label(), "heading"))
        self.values = []
        for title in ("Адрес", "Группа", "Вход"):
            pack(self.details, style(Gtk.Label(label=title, xalign=0, margin_top=7), "muted"))
            self.values.append(pack(self.details, label()))
        actions = pack(self.browser, Gtk.Box(spacing=5))
        self.star = control(
            actions, "Избранное", self.toggle, "Добавить в избранное", "non-starred-symbolic"
        )
        self.edit = control(
            actions, "Изменить", self.modify, self.app.keys.hint("Изменить профиль", "profile_edit")
        )
        pack(actions, Gtk.Box(), True)
        self.connect_button = style(
            control(
                actions, "Открыть рядом" if self.beside else "Подключиться", self.open_selected
            ),
            "primary",
        )
        self.foot = pack(self.browser, Gtk.Box(spacing=1))
        self.views = {
            k: control(self.foot, v, lambda mode=k: self.switch(mode)) for k, v in VIEWS.items()
        }
        pack(self.foot, Gtk.Box(), True)
        self.make_default = control(
            self.foot, "Сделать осн.", self.prefer, "Открывать этот вид через меню SSH-подключение"
        )
        self.wide = editor_layout(profile_file()) == "wide"
        editor = Gtk.Box(orientation=VERTICAL, spacing=10)
        self.pages.add_named(editor, "editor")
        self.form_scroll = pack(editor, Gtk.ScrolledWindow(), True)
        self.form_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.form_scroll.set_propagate_natural_height(True)
        form = Gtk.Box(orientation=VERTICAL, spacing=6)
        self.form_scroll.add(form)
        self.name = field("Название", "Например, Сборка", 96)
        self.address = field("Адрес", "user@host:22", 342)
        self.group_combo = Gtk.ComboBoxText.new_with_entry()
        self.group_combo.get_accessible().set_name("Группа")
        self.group = self.group_combo.get_child()
        self.group.get_accessible().set_name("Группа")
        self.group.set_placeholder_text("Без группы")
        self.group.set_max_length(64)
        self.group.set_width_chars(8)
        self.keyfile = field("Путь к ключу", "Абсолютный путь к файлу", 4096)
        self.auth = Gtk.ComboBoxText()
        self.auth.get_accessible().set_name("Способ входа")
        for k, v in AUTH.items():
            self.auth.append(k, v)
        for title, widget in [
            ("Название", self.name),
            ("Адрес", self.address),
            ("Группа", self.group_combo),
            ("Вход", self.auth),
        ]:
            row = pack(form, Gtk.Box(spacing=6))
            caption = pack(row, style(Gtk.Label(label=title, xalign=0), "muted"))
            caption.set_size_request(76, -1)
            pack(row, widget, True)
        self.keyrow = pack(form, Gtk.Box(spacing=6))
        pack(self.keyrow, style(Gtk.Label(label="Ключ", xalign=0, width_request=76), "muted"))
        pack(self.keyrow, self.keyfile, True)
        control(self.keyrow, "Обзор…", self.browse)
        self.retry = pack(form, Gtk.CheckButton(label="Один автоповтор через 10 с после обрыва",
                                                margin_start=82))
        self.retry.set_tooltip_text("Только по ключу, без запросов и повтора команд. Можно отменить.")
        self.retry.show_all()
        self.retry.set_no_show_all(True)
        for entry in (self.address, self.keyfile):
            entry.connect("changed", lambda *_: self.retry.set_active(False))
        self.auth.connect("changed", self.auth_changed)
        for entry in (self.name, self.address, self.group, self.keyfile):
            entry.connect("activate", lambda *_: self.store())
        self.hint = pack(form, style(Gtk.Label(xalign=0, wrap=True, margin_start=82), "muted"))
        self.options = pack(form, Gtk.Box(spacing=8, margin_top=2))
        colors = pack(self.options, Gtk.Box(spacing=6), not self.wide)
        self.color_row = colors
        caption = pack(colors, style(Gtk.Label(label="Цвет", xalign=0), "muted"))
        caption.set_size_request(76, -1)
        default = Gtk.RadioButton.new_with_label_from_widget(None, "Авто")
        default.set_mode(False)
        self.colors = {"": pack(colors, default)}
        dots = pack(colors, Gtk.Box(spacing=5, homogeneous=True), not self.wide)
        for token, name in PROFILE_COLORS.items():
            choice = Gtk.RadioButton.new_from_widget(default)
            choice.set_mode(False)
            choice.set_tooltip_text(name)
            choice.get_accessible().set_name(name)
            style(choice, "swatch")
            style(choice, "profile-" + token)
            check = Gtk.Image.new_from_icon_name("object-select-symbolic", Gtk.IconSize.MENU)
            choice.add(check)
            check.set_opacity(0)
            choice.connect("toggled", lambda w, mark=check: mark.set_opacity(float(w.get_active())))
            choice.set_halign(Gtk.Align.CENTER)
            choice.set_valign(Gtk.Align.CENTER)
            self.colors[token] = pack(dots, choice, True)
        bar = pack(editor, style(Gtk.Box(spacing=8), "profile-actions"))
        self.favorite = Gtk.CheckButton(label="В избранном")
        self.favorite.set_valign(Gtk.Align.CENTER)
        self.cancel = Gtk.Button(label="Отмена")
        self.cancel.connect("clicked", lambda _: self.back())
        self.save = style(Gtk.Button(label="Сохранить"), "primary")
        self.save.connect("clicked", lambda _: self.store())
        if self.wide:
            pack(self.options, self.favorite, True)
            self.favorite.set_halign(Gtk.Align.END)
            grid = pack(bar, Gtk.Grid(column_homogeneous=True, column_spacing=8), True)
            grid.attach(self.cancel, 0, 0, 2, 1)
            grid.attach(self.save, 2, 0, 3, 1)
        else:
            style(bar, "inline-actions")
            pack(bar, self.favorite)
            pack(bar, Gtk.Box(), True)
            self.cancel.set_size_request(84, -1)
            self.save.set_size_request(110, -1)
            pack(bar, self.cancel)
            pack(bar, self.save)
        self.error = pack(self.panel, style(label(), "warning"))
        self.error.set_no_show_all(True)
        self.rebuild_groups()

    def resized(self, _, allocation):
        # Never change child requisitions in response to the child's own relayout.
        if self.viewport_size != (allocation.width, allocation.height):
            if not self.preview:
                self.layout()
            elif self.pending_import_layout is None:
                # The overlay has already allocated the previous wide child. Defer
                # changes to its orientation and size request until after allocation.
                self.pending_import_layout = GLib.idle_add(self.resize_import)

    def resize_import(self):
        self.pending_import_layout = None
        if self.preview and self.app.manager is self:
            self.layout()
            self.app.overlay.queue_resize()
        return False

    def layout(self):
        w, h = self.app.overlay.get_allocated_width(), self.app.overlay.get_allocated_height()
        self.viewport_size = (w, h)
        if self.preview:
            self.preview.layout(w, h)
            return
        drawer = not self.editing and self.view == "drawer"
        catalog = not self.editing and self.view == "catalog"
        palette = not self.editing and self.view == "palette"
        wide = catalog and w >= 700 and h >= 460
        self.details.set_visible(wide)
        self.panel.set_halign(Gtk.Align.START if drawer else Gtk.Align.CENTER)
        self.panel.set_valign(
            Gtk.Align.FILL if drawer else Gtk.Align.START if palette else Gtk.Align.CENTER
        )
        self.panel.set_margin_top(min(64, max(0, (h - 354) // 3)) if palette else 0)
        width = 346 if drawer else 540 if palette else min(940, w - 40) if catalog else 454
        width = min(width, max(1, w - 12))
        height = -1 if drawer or self.editing else min(354 if palette else 700, h - 16)
        self.panel.set_size_request(width, height)
        if self.editing:
            if self.wide:
                required = (
                    self.color_row.get_preferred_width()[0]
                    + self.favorite.get_preferred_width()[0]
                    + 8
                )
                wrap = required > width - 26
                self.options.set_orientation(VERTICAL if wrap else Gtk.Orientation.HORIZONTAL)
                self.favorite.set_halign(Gtk.Align.START if wrap else Gtk.Align.END)
            # Keep actions visible. Only the fields scroll on short windows.
            chrome = (
                self.panel.get_preferred_height_for_width(width)[0]
                - self.form_scroll.get_preferred_height()[0]
            )
            self.form_scroll.set_max_content_height(max(48, h - 16 - chrome))
        style(self.panel, "drawer", drawer)

    def switch(self, view, keep=None):
        if self.editing or self.preview or self.chooser:
            return
        self.view = view
        self.pages.set_visible_child_name("browser")
        self.title.set_text(TITLES[view] + (" рядом" if self.beside else ""))
        self.remove.hide()
        self.import_button.show()
        self.add.show()
        for key, btn in self.views.items():
            style(btn, "chosen", key == view)
        self.default_label()
        with self.stars.handler_block(self.star_signal):
            self.stars.set_active(False)
        with self.groups.handler_block(self.group_signal):
            self.groups.set_active(0)
        self.filters.set_visible(view != "palette")
        self.layout()
        self.refresh(keep)
        self.query.grab_focus()

    def default_label(self):
        same = self.book.view == self.view
        self.make_default.set_label("Основной" if same else "Сделать осн.")
        self.make_default.set_sensitive(not same)

    def prefer(self):
        if self.commit(lambda: self.book.set_view(self.view)):
            self.default_label()

    def rebuild_groups(self):
        names = self.book.groups()
        if names == getattr(self, "group_names", None):
            return
        self.group_names = names
        with self.groups.handler_block(self.group_signal):
            # Populate off-widget so large sets don't update two open menus per insertion.
            filters, choices = Gtk.ListStore(str, str), Gtk.ListStore(str, str)
            filters.append(["Все группы", None])
            for group in names:
                filters.append([group, None])
                choices.append([group, None])
            self.groups.set_model(filters)
            self.group_combo.set_model(choices)
            self.groups.set_active(0)

    def filter_group(self):
        return self.groups.get_active_text() if self.groups.get_active() > 0 else ""

    def current(self):
        return self.matches[self.index] if self.matches else None

    def refresh(self, keep=None):
        self.error.hide()
        query = self.query.get_text().strip()
        self.matches = self.book.choices(query, self.stars.get_active(), self.filter_group())
        self.empty.set_text(
            "Введите user@host или добавьте профиль."
            if not query and not self.book.items
            else "Нет совпадений. Проверьте адрес и фильтры."
        )
        self.saved = set(self.book.items)
        self.index = next((i for i, p in enumerate(self.matches) if p == keep), 0) if keep else 0
        self.pending_reveal = True
        self.render_rows(self.index, reset=True)
        self.update_details()

    def page_size(self):
        return max(1, int(self.adjustment.get_page_size() // self.row_height))

    def scrolled(self, *_):
        if not self.pending_reveal and self.matches and not self.editing:
            top = int(self.adjustment.get_value() // self.row_height)
            self.render_rows(min(top, len(self.matches) - 1))

    def render_rows(self, index, reset=False):
        page = 16 if reset else self.page_size() + 2
        first, stop = row_window(len(self.matches), index, page)
        if not reset and (first, stop) == (self.first, self.stop):
            return
        self.first, self.stop = first, stop
        with self.rows.handler_block(self.selection_signal):
            retained = set()
            for row in self.rows.get_children():
                if not reset and first <= row.match_index < stop:
                    retained.add(row.match_index)
                else:
                    row.destroy()
            for i in range(first, stop):
                if i not in retained:
                    row = self.make_row(self.matches[i])
                    row.match_index = i
                    self.rows.insert(row, i - first)
            self.rows.show_all()
            self.empty.show()
            if reset and self.matches:
                self.row_height = max(1, self.rows.get_row_at_index(0).get_preferred_height()[1])
            self.above.set_size_request(-1, first * self.row_height or -1)
            self.below.set_size_request(-1, (len(self.matches) - stop) * self.row_height or -1)
            if first <= self.index < stop:
                self.rows.select_row(self.rows.get_row_at_index(self.index - first))

    def make_row(self, profile):
        row = Gtk.ListBoxRow()
        row.profile = profile
        row.set_tooltip_text(profile.label + " · " + AUTH[profile.auth])
        line = Gtk.Box(spacing=7)
        row.add(line)
        icon = "starred-symbolic" if profile.favorite else "network-server-symbolic"
        pack(
            line,
            style(
                Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.MENU),
                "profile-" + profile.color
                if profile.color
                else "jade"
                if profile.favorite
                else "muted",
            ),
        )
        if self.view == "drawer":
            content = pack(line, Gtk.Box(orientation=VERTICAL, spacing=1), True)
            pack(content, label(profile.name or profile.label))
            subtitle = profile.label if profile.name else AUTH[profile.auth]
            pack(
                content,
                style(label(subtitle + (" · " + profile.group if profile.group else "")), "muted"),
            )
        else:
            pack(line, label(profile.name or profile.label), True)
            subtitle = profile.label if profile.name else (profile.group or AUTH[profile.auth])
            if profile not in self.saved:
                subtitle = "Без сохранения"
            meta = pack(line, style(label(subtitle), "muted"), True)
            meta.set_xalign(1)
        return row

    def allocated(self, *_):
        if self.pending_reveal:
            self.pending_reveal = False
            self.reveal()

    def reveal(self):
        row = self.rows.get_selected_row()
        if row:
            position = row.translate_coordinates(self.results, 0, 0)
            y = position[1] if position else self.index * self.row_height
            self.adjustment.clamp_page(y, y + row.get_allocated_height())

    def activate_row(self, _, row):
        if row.profile == self.current():
            self.open_selected()

    def selected(self, _, row):
        if row:
            self.index = row.match_index
            self.update_details()

    def update_details(self):
        selected = self.current()
        saved = selected is not None and selected in self.saved
        self.connect_button.set_sensitive(selected is not None)
        self.edit.set_sensitive(saved)
        self.star.set_sensitive(saved)
        favorite = bool(selected and selected.favorite)
        self.star.get_image().set_from_icon_name(
            "starred-symbolic" if favorite else "non-starred-symbolic", Gtk.IconSize.MENU
        )
        self.star.set_tooltip_text("Убрать из избранного" if favorite else "Добавить в избранное")
        style(self.star, "chosen", favorite)
        text(self.detail_name, (selected.name or selected.label) if selected else "Нет выбора")
        parts = (
            (selected.label, selected.group or "Без группы", AUTH[selected.auth])
            if selected
            else ("—", "—", "—")
        )
        for value, s in zip(self.values, parts):
            text(value, s)

    def warn(self, message):
        text(self.error, message)
        self.error.show()
        if self.editing:
            self.layout()

    def commit(self, change):
        self.error.hide()
        try:
            change()
        except ValueError as exc:
            self.warn(str(exc))
        except OSError:
            self.warn("Не удалось записать профили. Проверьте доступ и повторите.")
        else:
            return True
        return False

    def toggle(self):
        old = self.current()
        if old is None or old not in self.book.items:
            return
        updated = replace(old, favorite=not old.favorite)
        if self.commit(lambda: self.book.save(updated, old)):
            self.refresh(updated)

    def modify(self):
        item = self.current()
        if item and item in self.book.items:
            self.editor(item)

    def create(self):
        self.editor(None)

    def choose_import(self):
        if self.editing or self.preview or self.chooser or self.app.manager is not self:
            return
        from vp_import_ui import choose_file

        self.error.hide()
        self.chooser = choose_file(self)

    def toggle_import(self):
        if self.preview:
            self.preview.toggle_mode()

    def end_import(self, saved=None):
        if not self.preview:
            return
        page, self.preview = self.preview, None
        self.pages.set_visible_child_name("browser")
        page.box.destroy()
        self.import_mode.hide()
        self.import_button.show()
        self.add.show()
        self.error.hide()
        if saved:
            self.finish(saved[0])
        else:
            self.title.set_text(TITLES[self.view] + (" рядом" if self.beside else ""))
            self.layout()
        self.app.overlay.queue_resize()
        # Never route a held Return from confirmation to the SSH search field.
        self.import_button.grab_focus()

    def editor(self, profile):
        self.previous = self.current()
        self.editing = True
        self.original = profile
        self.error.hide()
        self.add.hide()
        self.import_button.hide()
        self.title.set_text("Профиль SSH" if profile else "Новый сервер")
        self.remove.set_visible(bool(profile))
        self.pages.set_visible_child_name("editor")
        self.name.set_text(profile.name if profile else "")
        self.address.set_text(profile.label if profile else self.query.get_text().strip())
        group = profile.group if profile else self.filter_group()
        self.group_combo.set_active(self.group_names.index(group) if group else -1)
        self.group.set_text(group)
        self.keyfile.set_text(profile.key if profile else "")
        self.colors[profile.color if profile else ""].set_active(True)
        self.favorite.set_active(bool(profile and profile.favorite))
        self.auth.set_active_id(profile.auth if profile else "auto")
        self.auth_changed()
        from vp_retry import current

        self.retry.set_active(current(profile))
        self.retry_original = profile if self.retry.get_active() else None
        self.layout()
        self.form_scroll.get_vadjustment().set_value(0)
        self.name.grab_focus()

    def auth_changed(self, *_):
        mode = self.auth.get_active_id()
        self.keyrow.set_visible(mode == "key")
        self.retry.set_active(False)
        self.retry.set_visible(mode == "key")
        self.hint.set_text(
            {
                "key": "Сохранится только путь к закрытому ключу.",
                "agent": "Нужен запущенный SSH-агент с добавленным ключом.",
                "password": "Пароль вводится в терминале и не сохраняется.",
            }.get(mode, "Способ входа выберет OpenSSH.")
        )

    def browse(self):
        dlg = Gtk.FileChooserDialog(
            title="Выберите закрытый ключ SSH",
            transient_for=self.app.window,
            modal=True,
            action=Gtk.FileChooserAction.OPEN,
        )
        dlg.set_local_only(True)
        dlg.add_buttons("Отмена", Gtk.ResponseType.CANCEL, "Выбрать", Gtk.ResponseType.OK)
        try:
            if dlg.run() == Gtk.ResponseType.OK and dlg.get_filename():
                self.keyfile.set_text(dlg.get_filename())
        finally:
            dlg.destroy()

    def store(self):
        if not self.editing:
            return
        try:
            auth = self.auth.get_active_id()
            record = SSHProfile(
                Endpoint.parse(self.address.get_text().strip()),
                self.name.get_text().strip(),
                self.group.get_text().strip(),
                auth,
                self.keyfile.get_text() if auth == "key" else "",
                self.favorite.get_active(),
                next(k for k, choice in self.colors.items() if choice.get_active()),
            )
            if self.retry.get_active() and auth == "key":
                from vp_retry import consent, current

                old = self.retry_original
                if old and (old.endpoint, old.key) == (record.endpoint, record.key):
                    if not current(old):
                        self.retry.set_active(False)
                        raise ValueError("Ключ изменился. Проверьте его и разрешите автоповтор заново.")
                    record = replace(record, retry=old.retry)
                else:
                    record = consent(record)
        except ValueError as exc:
            self.warn(str(exc))
            return
        if self.commit(lambda: self.book.save(record, self.original)):
            self.finish(record)

    def delete(self):
        if not self.original:
            return
        if alert(
            self.app.window,
            "Удалить профиль SSH?",
            self.original.label + "\nОткрытые сеансы и файл ключа останутся на месте.",
            True,
        ) and self.commit(lambda: self.book.remove(self.original)):
            self.finish(None)

    def finish(self, selected):
        self.editing = False
        self.rebuild_groups()
        with self.query.handler_block(self.query_signal):
            self.query.set_text("")
        self.switch(self.view, selected)

    def back(self):
        if self.preview:
            self.end_import()
            return
        if not self.editing:
            self.close()
            return
        self.editing = False
        self.pages.set_visible_child_name("browser")
        self.title.set_text(TITLES[self.view] + (" рядом" if self.beside else ""))
        self.remove.hide()
        self.import_button.show()
        self.add.show()
        self.layout()
        self.refresh(self.previous)
        self.query.grab_focus()

    def open_selected(self):
        profile = self.current()
        if not profile or self.editing or self.preview or self.chooser or self.app.manager is not self:
            return
        if self.beside and (
            self.app.ws.focus is not self.origin or len(self.app.ws.page.panes) != 1
        ):
            self.warn("Для открытия рядом нужна вкладка с одной областью.")
            return
        if profile.auth == "key" and not (
            os.path.isfile(profile.key) and os.access(profile.key, os.R_OK)
        ):
            self.warn("Ключ недоступен. Проверьте путь и права в профиле.")
            return
        self.close()
        if self.beside:
            self.app.split("horizontal", profile)
        else:
            self.app.new(profile)

    def close(self):
        if self.app.manager is not self:
            return
        self.app.manager = None
        if self.chooser:
            self.chooser.destroy()
            self.chooser = None
        self.preview = None
        if self.pending_import_layout is not None:
            GLib.source_remove(self.pending_import_layout)
            self.pending_import_layout = None
        self.app.overlay.disconnect(self.resize_id)
        for signal in self.scroll_signals:
            self.adjustment.disconnect(signal)
        self.layer.grab_remove()
        self.layer.destroy()
        if not self.app.closed and self.origin.live and self.app.ws.focus is self.origin:
            self.origin.term.grab_focus()

    def keyboard(self, focus, key, ctrl, shift, alt):
        if self.chooser:
            return True
        if self.preview and self.preview.group.get_property("popup-shown"):
            return False
        if self.editing and self.group_combo.get_property("popup-shown"):
            return False  # The menu owns arrows, Enter and Escape until it closes.
        if self.editing and focus is self.group and key == "Down" and not (ctrl or shift):
            if self.group_names:
                self.group_combo.popup()
            return True
        if key == "Escape":
            self.back()
            return True
        if key in ("Tab", "ISO_Left_Tab") and not ctrl and not alt:
            direction = Gtk.DirectionType.TAB_BACKWARD if shift else Gtk.DirectionType.TAB_FORWARD
            if not self.panel.child_focus(direction):
                self.app.window.set_focus(None)
                self.panel.child_focus(direction)
            return True
        if self.preview:
            if not focus or not focus.is_ancestor(self.panel):
                self.preview.tree.grab_focus()
                return True
            if focus is self.preview.tree and key in ("space", "Return", "KP_Enter"):
                if key == "space" and not (ctrl or shift or alt):
                    self.preview.toggle(self.preview.index)
                return True
            return bool(ctrl or alt)
        cmd = self.app.keys.lookup(key, ctrl, shift, alt)
        if isinstance(focus, Gtk.Entry):
            if cmd == "select_text":
                focus.select_region(0, -1)
                return True
            if ctrl and not shift and not alt and key.lower() == "a" and not cmd:
                return True
        if self.editing:
            return False
        if cmd in ("ssh", "ssh_catalog"):
            self.switch("catalog" if cmd == "ssh_catalog" else "palette")
        elif cmd == "profile_new":
            self.create()
        elif cmd == "profile_edit":
            self.modify()
        elif cmd == "favorite" and isinstance(focus, Gtk.ListBoxRow):
            self.toggle()
        elif self.matches and (focus is self.query or isinstance(focus, Gtk.ListBoxRow)):
            if (
                alt
                or shift
                or (
                    focus is self.query
                    and self.query.get_text()
                    and not ctrl
                    and key in ("Home", "End")
                )
            ):
                return False
            page = self.page_size()
            target = {
                "Up": self.index - 1,
                "Down": self.index + 1,
                "Home": 0,
                "End": len(self.matches) - 1,
                "Page_Up": self.index - page,
                "Prior": self.index - page,
                "Page_Down": self.index + page,
                "Next": self.index + page,
            }.get(key)
            if target is None:
                return False
            index = max(0, min(len(self.matches) - 1, target))
            if not self.first <= index < self.stop:
                self.pending_reveal = True
                self.render_rows(index)
            row = self.rows.get_row_at_index(index - self.first)
            self.rows.select_row(row)
            if focus is not self.query:
                row.grab_focus()
            if not self.pending_reveal:
                self.reveal()
        else:
            return False
        return True
