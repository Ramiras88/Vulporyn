"""On-demand GTK SSH picker and profile editor. No session starts on save."""

import os
import time
from dataclasses import replace

from vp_core import (
    AUTH, ENVIRONMENTS, PROFILE_COLORS, Endpoint, SSHProfile, editor_layout,
    filter_layout, parse_tags, profile_file, set_filter_layout,
)
from vp_gtk import GLib, Gtk, Pango, alert, label, pack, style

VIEWS = {"palette": "Палитра", "drawer": "Панель", "catalog": "Каталог"}
TITLES = {"palette": "Быстрое подключение", "drawer": "Серверы", "catalog": "SSH-подключения"}

VERTICAL = Gtk.Orientation.VERTICAL
ENV_KEYS = tuple(ENVIRONMENTS)


def open_profiles(workspace):
    # Only managed panes: ready() then checks the local OpenSSH control socket,
    # never the foreground process of a local shell or the remote server.
    return {
        pane.endpoint.endpoint.identity
        for page in workspace.pages for pane in page.panes
        if isinstance(pane.endpoint, SSHProfile) and pane.live and not pane.ended
        and pane.pid and pane.socket and pane.ready()
    }


def catalog_layout(preference, width):
    """Effective left rail and wrapped top row; never mutate the preference."""
    return preference == "left" and width >= 730, width < 680


def detail_position(expanded, width, rail):
    if not expanded:
        return "compact"
    return "right" if width >= (850 if rail else 720) else "below"


def seen_time(profile):
    if profile.last_seen:
        try:
            return time.strftime("%d.%m.%Y %H:%M", time.localtime(profile.last_seen))
        except (OSError, OverflowError, ValueError):
            pass
    return "—"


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


def filter_combo(box, title):
    combo = pack(box, Gtk.ComboBoxText(), True)
    combo.get_accessible().set_name(title)
    for cell in combo.get_cells():
        cell.set_property("ellipsize", Pango.EllipsizeMode.END)
        cell.set_property("max-width-chars", 14)
    return combo


def text(widget, value):
    widget.set_text(value)
    widget.set_tooltip_text(value or None)


class Manager:
    def __init__(self, app, book, beside, view):
        self.app, self.book, self.beside = app, book, beside
        self.origin = app.ws.focus
        self.portable = getattr(app, 'portable', None)
        self.preference = self.portable.state.filters if self.portable else filter_layout(book.legacy)
        self.open_watch = None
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
        self.pending_layout = None
        self.resize_id = app.overlay.connect("size-allocate", self.resized)
        self.switch(view)

    def build(self):
        head = pack(self.panel, Gtk.Box(spacing=4))
        self.title = pack(head, style(label(), "heading"), True)
        self.import_button = control(head, "Импорт…", self.choose_import,
                                     "Импорт SSH: OpenSSH, CSV, PuTTY, MobaXterm или Tabby")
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
        search = pack(self.browser, Gtk.Box(spacing=6))
        self.query = pack(search, field("Поиск или адрес", "Имя, адрес или #тег", 342), True)
        self.query.set_tooltip_text("Имя, группа, user@host:22 или #тег. Все условия одновременно.")
        self.query.set_icon_from_icon_name(Gtk.EntryIconPosition.PRIMARY, "system-search-symbolic")
        self.query_signal = self.query.connect("changed", lambda *_: self.refresh())
        self.query.connect("activate", lambda *_: self.open_selected())
        self.stars = pack(search, Gtk.ToggleButton(label="Избранное"))
        self.star_signal = self.stars.connect("toggled", lambda *_: self.refresh())
        self.recent = pack(search, Gtk.ToggleButton(label="Недавние"))
        self.recent.set_tooltip_text("Последние подтверждённые входы, сначала новые")
        self.recent_signal = self.recent.connect("toggled", lambda *_: self.refresh(self.current()))
        self.forget = control(search, "Очистить недавние входы", self.clear_recent,
                              "Убрать все отметки времени, не удаляя профили", "edit-delete-symbolic")
        self.expanded = pack(search, Gtk.ToggleButton(label="Подробно"))
        self.expanded.connect("toggled", lambda *_: self.toggle_details())
        self.area = pack(self.browser, Gtk.Box(orientation=VERTICAL, spacing=7), True)
        self.filters = pack(self.area, Gtk.Box(spacing=6, valign=Gtk.Align.START))
        self.criteria = pack(self.filters, Gtk.Box(spacing=6), True)
        self.groups = filter_combo(self.criteria, "Фильтр по группе")
        self.group_signal = self.groups.connect("changed", lambda *_: self.refresh())
        self.env_filter = filter_combo(self.criteria, "Фильтр по окружению")
        self.env_buttons = pack(self.criteria, Gtk.Box(orientation=VERTICAL, spacing=3))
        self.env_choices = []
        for i, name in enumerate(("Все окружения", *ENVIRONMENTS.values())):
            self.env_filter.append_text(name)
            choice = control(self.env_buttons, name, lambda n=i: self.env_filter.set_active(n))
            self.env_choices.append(choice)
        self.env_filter.set_active(0)
        self.env_signal = self.env_filter.connect("changed", lambda *_: self.refresh())
        self.tag_filter = filter_combo(self.criteria, "Фильтр по тегу")
        self.tag_signal = self.tag_filter.connect("changed", lambda *_: self.refresh())
        self.tools = pack(self.filters, Gtk.Box(spacing=6))
        self.only_open = pack(self.tools, Gtk.ToggleButton(label="Только открытые"))
        self.only_open.set_tooltip_text("Открытые SSH-сеансы Vulporyn в этом окне, без опроса серверов")
        self.open_signal = self.only_open.connect("toggled", lambda *_: self.refresh())
        self.left = pack(self.tools, Gtk.ToggleButton(label="Фильтры слева"))
        self.left.set_tooltip_text("В узком окне фильтры временно остаются над списком")
        self.left.set_active(self.preference == "left")
        self.left_signal = self.left.connect("toggled", self.choose_layout)
        self.clear = control(self.tools, "Сбросить фильтры", self.reset, icon="edit-clear-symbolic")
        self.body = pack(self.area, Gtk.Box(spacing=6), True)
        self.scroll = pack(self.body, Gtk.ScrolledWindow(), True)
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.rows = Gtk.ListBox(activate_on_single_click=False)
        self.rows.get_accessible().set_name("Серверы")
        self.selection_signal = self.rows.connect("row-selected", self.selected)
        self.activation_signal = self.rows.connect("row-activated", self.activate_row)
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
        self.allocation_signal = self.results.connect_after("size-allocate", self.allocated)
        # A smaller viewport need not resize the virtual results themselves.
        self.viewport_signal = self.scroll.connect_after("size-allocate", self.viewport_allocated)
        self.visible_height = 0
        self.details = pack(
            self.body, style(Gtk.Box(orientation=VERTICAL, spacing=6), "ssh-details")
        )
        self.detail_name = pack(self.details, style(label(), "heading"))
        self.detail_meta = pack(self.details, style(label(), "muted"))
        note_scroll = pack(self.details, Gtk.ScrolledWindow(), True)
        note_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.full_note = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self.full_note.get_accessible().set_name("Заметка о сервере")
        note_scroll.add(self.full_note)
        self.compact_note = pack(self.browser, style(label(), "muted"))
        actions = pack(self.browser, Gtk.Box(spacing=5))
        self.star = control(
            actions, "Избранное", self.toggle, "Добавить в избранное", "non-starred-symbolic"
        )
        self.edit = control(
            actions, "Изменить", self.modify, self.app.keys.hint("Изменить профиль", "profile_edit")
        )
        self.target = pack(actions, style(label(), "muted"), True)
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
        self.wide = (self.portable.state.editor if self.portable else editor_layout(profile_file())) == 'wide'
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
        self.tags = field("Теги", "Через запятую или пробел", 1024)
        self.tags.set_tooltip_text("До 12 тегов по 32 символа. Например: nginx, docker")
        self.environment = Gtk.ComboBoxText()
        self.environment.get_accessible().set_name("Окружение")
        for name in ENVIRONMENTS.values():
            self.environment.append_text(name)
        self.keyfile = field("Путь к ключу", "Абсолютный путь к файлу", 4096)
        self.auth = Gtk.ComboBoxText()
        self.auth.get_accessible().set_name("Способ входа")
        for k, v in AUTH.items():
            if not self.portable or k == 'auto':
                self.auth.append(k, v)
        self.auth.set_sensitive(not self.portable)
        for title, widget in [
            ("Название", self.name),
            ("Адрес", self.address),
            ("Группа", self.group_combo),
            ("Окружение", self.environment),
            ("Теги", self.tags),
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
        for entry in (self.name, self.address, self.group, self.tags, self.keyfile):
            entry.connect("activate", lambda *_: self.store())
        self.hint = pack(form, style(Gtk.Label(xalign=0, wrap=True, margin_start=82), "muted"))
        self.guard = pack(form, Gtk.CheckButton(label="PROD · Открывать в режиме «Только просмотр»"))
        self.guard.set_tooltip_text("Блокируется вся вкладка, включая соседнюю область")
        self.environment.connect("changed", self.environment_changed)
        pack(form, style(Gtk.Label(label="Заметка о сервере · не указывайте пароли и ключи", xalign=0), "muted"))
        note_scroll = pack(form, Gtk.ScrolledWindow(height_request=70))
        note_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.note = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False,
                                 left_margin=6, right_margin=6, top_margin=4, bottom_margin=4)
        self.note.get_accessible().set_name("Заметка о сервере")
        self.note.set_tooltip_text("До 512 единиц UTF-16. Для очистки удалите текст и сохраните профиль.")
        note_scroll.add(self.note)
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
            if not self.preview and (self.editing or self.view != "catalog"):
                self.layout()
            elif self.pending_layout is None:
                # The overlay has already allocated the previous wide child. Defer
                # changes to its orientation and size request until after allocation.
                self.pending_layout = GLib.idle_add(self.resize_browser)

    def resize_browser(self):
        self.pending_layout = None
        if self.app.manager is self and not self.editing:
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
        self.panel.set_halign(Gtk.Align.START if drawer else Gtk.Align.CENTER)
        self.panel.set_valign(
            Gtk.Align.FILL if drawer else Gtk.Align.START if palette else Gtk.Align.CENTER
        )
        self.panel.set_margin_top(min(64, max(0, (h - 354) // 3)) if palette else 0)
        width = 346 if drawer else 540 if palette else min(940, w - 40) if catalog else 454
        width = min(width, max(1, w - 12))
        height = -1 if drawer or self.editing else min(354 if palette else 700, h - 16)
        self.panel.set_size_request(width, height)
        if not self.editing:
            side, wrap = catalog_layout(self.preference, width) if catalog else (False, False)
            horizontal = Gtk.Orientation.HORIZONTAL
            if side != (self.area.get_orientation() == horizontal):
                self.pending_reveal = True
            self.area.set_orientation(horizontal if side else VERTICAL)
            self.filters.set_orientation(VERTICAL if side or wrap else horizontal)
            self.criteria.set_orientation(VERTICAL if side else horizontal)
            self.tools.set_orientation(VERTICAL if side else horizontal)
            self.filters.set_size_request(168 if side else -1, -1)
            self.filters.set_visible(not palette)
            self.stars.set_visible(not palette)
            self.tools.set_visible(catalog)
            self.tag_filter.set_visible(catalog)
            show_choices = side and h >= 550
            self.env_filter.set_visible(catalog and not show_choices)
            self.env_buttons.set_visible(show_choices)
            self.recent.set_visible(catalog)
            self.forget.set_visible(catalog and self.recent.get_active())
            self.expanded.set_visible(catalog)
            mode = detail_position(catalog and self.expanded.get_active(), width, side)
            self.body.set_orientation(VERTICAL if mode == "below" else horizontal)
            self.details.set_size_request(240 if mode == "right" else -1,
                                          min(144, max(54, h // 5)) if mode == "below" else -1)
            self.detail_name.set_visible(mode == "right" or h >= 500)
            self.detail_meta.set_visible(mode == "right" or h >= 420)
            self.details.set_visible(mode != "compact")
            self.compact_note.set_visible(catalog and mode == "compact")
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
        style(self.browser, "short-catalog", catalog and h < 410)

    def toggle_details(self):
        # Do not rebuild the virtual list or reset the adjustment on a layout change.
        self.layout()
        self.app.overlay.queue_resize()

    def clear_recent(self):
        if self.commit(self.book.clear_recent):
            self.refresh()
            self.query.grab_focus()

    def login_recorded(self, fresh, before):
        # Adopt only a time update to our exact snapshot. An import preview keeps
        # its original snapshot and the normal stale-write checks must still fire.
        if self.book.snapshot != before or self.preview or self.chooser:
            return
        self.book = fresh

        def updated(old):
            return next((p for p in fresh.items if old and p.endpoint == old.endpoint), old)

        if self.editing:
            self.original = updated(self.original)
            self.previous = updated(self.previous)
        else:
            self.refresh(updated(self.current()))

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
        if view == "catalog":
            self.rebuild_tags()
            if self.open_watch is None and any(
                isinstance(p.endpoint, SSHProfile) for page in self.app.ws.pages for p in page.panes
            ):
                self.open_watch = GLib.timeout_add(750, self.sessions_changed)
        elif self.open_watch is not None:
            GLib.source_remove(self.open_watch)
            self.open_watch = None
        self.layout()
        self.refresh(keep or self.current())
        self.query.grab_focus()

    def sessions_changed(self):
        if (not (self.editing or self.preview or self.chooser)
                and open_profiles(self.app.ws) != self.opened):
            self.refresh(self.current())
        return True

    def choose_layout(self, button):
        preference = "left" if button.get_active() else "row"
        if self.commit(lambda: self.portable.change(filters=preference) if self.portable
                       else set_filter_layout(self.book.legacy, preference)):
            self.preference = preference
            self.layout()
            self.app.overlay.queue_resize()
        else:
            with button.handler_block(self.left_signal):
                button.set_active(self.preference == "left")

    def clear_filters(self):
        with self.query.handler_block(self.query_signal):
            self.query.set_text("")
        with self.stars.handler_block(self.star_signal):
            self.stars.set_active(False)
        with self.recent.handler_block(self.recent_signal):
            self.recent.set_active(False)
        with self.only_open.handler_block(self.open_signal):
            self.only_open.set_active(False)
        for combo, signal in ((self.groups, self.group_signal), (self.env_filter, self.env_signal),
                              (self.tag_filter, self.tag_signal)):
            if combo.get_active() > 0:
                with combo.handler_block(signal):
                    combo.set_active(0)

    def reset(self):
        self.clear_filters()
        self.refresh(self.current())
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

    def rebuild_tags(self):
        names = self.book.tags()
        if names == getattr(self, "tag_names", None):
            return
        self.tag_names = names
        with self.tag_filter.handler_block(self.tag_signal):
            model = Gtk.ListStore(str, str)
            model.append(["Все теги", None])
            for name in names:
                model.append([name, None])
            self.tag_filter.set_model(model)
            self.tag_filter.set_active(0)

    def filter_group(self):
        if self.view != "palette" and self.groups.get_active() > 0:
            return self.groups.get_active_text()
        return ""

    def current(self):
        return self.matches[self.index] if self.matches else None

    def refresh(self, keep=None):
        self.error.hide()
        query = self.query.get_text().strip()
        catalog = self.view == "catalog"
        self.opened = open_profiles(self.app.ws) if catalog else set()
        env = self.env_filter.get_active() if catalog else 0
        recent = catalog and self.recent.get_active()
        self.forget.set_visible(recent)
        self.forget.set_sensitive(any(p.last_seen for p in self.book.items))
        self.matches = self.book.choices(
            query, self.view != "palette" and self.stars.get_active(), self.filter_group(),
            tag=self.tag_filter.get_active_text() if catalog and self.tag_filter.get_active() > 0 else "",
            environment=ENV_KEYS[env - 1] if env > 0 else None,
            opened=self.opened if catalog and self.only_open.get_active() else None, recent=recent,
        )
        self.empty.set_text(
            "Нет недавних входов." if recent and not self.forget.get_sensitive() else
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
        env = ENVIRONMENTS[profile.environment]
        if profile.environment == "prod":
            env = "PROD · замок" if profile.guard else "PROD"
        tags = " ".join("#" + tag for tag in profile.tags)
        row.set_tooltip_text(" · ".join(filter(None, (env, profile.label, profile.group,
                                                   AUTH[profile.auth], tags))))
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
        if self.view in ("drawer", "catalog"):
            content = pack(line, Gtk.Box(orientation=VERTICAL, spacing=1), True)
            pack(content, label(profile.name or profile.label))
            subtitle = profile.label if profile.name else AUTH[profile.auth]
            if profile not in self.saved:
                subtitle = "Без сохранения"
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
        if self.view == "catalog" or profile.environment:
            caption = Gtk.Label(label=env, xalign=0, width_chars=11)
            pack(line, style(caption, "env-" + profile.environment if profile.environment else "muted"))
        if self.view == "catalog":
            pack(line, style(label(tags or "—"), "muted"), True)
            opened = profile.endpoint.identity in self.opened
            when = seen_time(profile)
            state = Gtk.Label(label="Открыта" if opened else when[:5], xalign=1, width_chars=8)
            state.set_tooltip_text("Последний вход: " + when)
            pack(line, style(state, "session-open" if opened else "muted"))
        return row

    def allocated(self, *_):
        if self.pending_reveal:
            self.pending_reveal = False
            self.reveal()

    def viewport_allocated(self, *_):
        height = self.adjustment.get_page_size()
        if height != self.visible_height:
            self.visible_height = height
            if self.view == "catalog" and not self.editing and height > 0:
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
        for i, button in enumerate(self.env_choices):
            style(button, "chosen", self.env_filter.get_active() == i)
        target = f"{ENVIRONMENTS[selected.environment]} · {selected.label}" if selected else ""
        text(self.target, target)
        self.connect_button.set_tooltip_text(target or None)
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
        meta = ""
        note = ""
        if selected and self.view == "catalog":
            meta = " · ".join(filter(None, (selected.label, selected.group, AUTH[selected.auth])))
            if selected.last_seen:
                meta += " · Вход: " + seen_time(selected)
            note = selected.note or "Нет заметки"
        text(self.detail_meta, meta)
        prefix = "PROD · Только просмотр  —  " if selected and selected.guard else ""
        style(self.compact_note, "env-prod", bool(prefix))
        self.compact_note.set_text(prefix + note.replace("\n", " · "))
        self.full_note.get_buffer().set_text(prefix + note)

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
        query = self.query.get_text().strip()
        self.address.set_text(profile.label if profile else "" if "#" in query else query)
        self.tags.set_text(", ".join(profile.tags) if profile else "")
        self.environment.set_active(ENV_KEYS.index(profile.environment) if profile else 0)
        self.guard.set_active(bool(profile and profile.guard))
        self.environment_changed()
        self.note.get_buffer().set_text(profile.note if profile else "")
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

    def environment_changed(self, *_):
        self.guard.set_visible(self.environment.get_active() == ENV_KEYS.index("prod"))

    def auth_changed(self, *_):
        mode = self.auth.get_active_id()
        self.keyrow.set_visible(mode == "key")
        self.retry.set_active(False)
        self.retry.set_visible(mode == "key")
        if self.portable:
            self.hint.set_text('Вход вручную, без местных ключей и агента.')
            return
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
            endpoint = Endpoint.parse(self.address.get_text().strip())
            environment = ENV_KEYS[self.environment.get_active()]
            buf = self.note.get_buffer()
            if buf.get_char_count() > 1024:
                raise ValueError("Заметка: до 512 единиц UTF-16.")
            note = buf.get_text(*buf.get_bounds(), True).replace("\r\n", "\n")
            old = self.original
            record = SSHProfile(
                endpoint,
                self.name.get_text().strip(),
                self.group.get_text().strip(),
                auth,
                self.keyfile.get_text() if auth == "key" else "",
                self.favorite.get_active(),
                next(k for k, choice in self.colors.items() if choice.get_active()),
                tags=parse_tags(self.tags.get_text()),
                environment=environment, note=note, guard=environment == "prod" and self.guard.get_active(),
                last_seen=old.last_seen if old and old.endpoint.identity == endpoint.identity else 0,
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
        if self.portable and selected and not selected.color:
            selected = replace(selected, color='jade')
        original = self.original if self.editing else None
        self.editing = False
        self.rebuild_groups()
        # Notes and the guard cannot affect a search, tag, group or environment.
        if (not original or not selected or original.environment != selected.environment
                or replace(original, note=selected.note, guard=selected.guard) != selected):
            self.clear_filters()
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
        if self.pending_layout is not None:
            GLib.source_remove(self.pending_layout)
            self.pending_layout = None
        if self.open_watch is not None:
            GLib.source_remove(self.open_watch)
            self.open_watch = None
        self.app.overlay.disconnect(self.resize_id)
        for signal in self.scroll_signals:
            self.adjustment.disconnect(signal)
        # The scrolled results can outlive the overlay and retain the whole profile book.
        self.rows.disconnect(self.selection_signal)
        self.rows.disconnect(self.activation_signal)
        self.results.disconnect(self.allocation_signal)
        self.scroll.disconnect(self.viewport_signal)
        self.layer.grab_remove()
        self.layer.destroy()
        if not self.app.closed and self.origin.live and self.app.ws.focus is self.origin:
            self.origin.term.grab_focus()

    def keyboard(self, focus, key, ctrl, shift, alt):
        if self.chooser:
            return True
        if self.preview and self.preview.group.get_property("popup-shown"):
            return False
        combos = ((self.group_combo, self.environment, self.auth) if self.editing
                  else (self.groups, self.tag_filter, self.env_filter))
        if any(combo.get_property("popup-shown") for combo in combos):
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
