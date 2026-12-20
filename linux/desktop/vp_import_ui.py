"""SSH profile preview inside the active SSH manager; no terminal actions."""

from pathlib import Path

from vp_gtk import Gtk, Pango, label, pack, style
from vp_import import Preview, read_sources
from vp_manager import VERTICAL, control, text

STATUS = {
    "new": ("Новый", "#63e1ba"),
    "duplicate": ("Уже есть", "#b0c1db"),
    "skip": ("Пропуск", "#ffbf69"),
    "key": ("Ключ вручную", "#ffbf69"),
}
NOTICE = "Без переноса паролей и ключей. Подключения не запускаются."


def choose_file(manager):
    dialog = Gtk.FileChooserDialog(
        title="Импорт SSH: OpenSSH, CSV, PuTTY, MobaXterm или Tabby", transient_for=manager.app.window,
        modal=True, destroy_with_parent=True, action=Gtk.FileChooserAction.OPEN,
    )
    dialog.set_local_only(True)
    dialog.set_select_multiple(False)
    dialog.add_buttons("Отмена", Gtk.ResponseType.CANCEL, "Выбрать", Gtk.ResponseType.OK)

    def response(dlg, result):
        path = dlg.get_filename() if result == Gtk.ResponseType.OK else None
        dlg.destroy()
        if manager.app.manager is not manager or manager.chooser is not dlg:
            return
        manager.chooser = None
        manager.import_button.grab_focus()
        if not path:
            return
        try:
            format_name, rows = read_sources(path)
            model = Preview(manager.book, rows, format_name)
        except ValueError as exc:
            manager.warn(str(exc))
            return
        if not model.rows:
            manager.warn("Нет имён Host для импорта. Маски не создают профилей."
                         if format_name == "OpenSSH" else f"Нет профилей для импорта из {format_name}.")
            return
        manager.preview = ImportPage(manager, model, Path(path).name)
        manager.layout()
        # A newly mapped stack child can remain at 1×1 after the modal chooser.
        manager.app.overlay.queue_resize()
        manager.preview.tree.grab_focus()

    dialog.connect("response", response)
    dialog.show()
    return dialog


class ImportPage:
    def __init__(self, manager, model, filename):
        self.manager, self.model = manager, model
        self.index, self.expanded, self.narrow = 0, False, False
        manager.add.hide()
        manager.import_button.hide()
        manager.title.set_text(f"Импорт из {model.format_name}")
        self.mode = manager.import_mode
        self.mode.show()
        self.box = style(Gtk.Box(orientation=VERTICAL, spacing=8), "import-page")
        manager.pages.add_named(self.box, "import")
        source = pack(self.box, Gtk.Box(spacing=7))
        pack(source, Gtk.Image.new_from_icon_name("text-x-generic-symbolic", Gtk.IconSize.MENU))
        self.filename = pack(source, style(label(), "import-file"), True)
        text(self.filename, filename if filename.isprintable() else f"Файл {model.format_name}")
        pack(source, style(Gtk.Label(label="Группа"), "muted"))
        self.group = pack(source, Gtk.ComboBoxText())
        self.group.get_accessible().set_name("Группа для импорта")
        for cell in self.group.get_cells():
            cell.set_property("ellipsize", Pango.EllipsizeMode.END)
            cell.set_property("max-width-chars", 16)
        self.group.set_size_request(118, -1)
        for group in model.group_labels:
            self.group.append_text(group)
        self.group.set_active(0)
        self.body = pack(self.box, Gtk.Box(spacing=8), True)
        self.scroll = pack(self.body, Gtk.ScrolledWindow(), True)
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.build_tree()
        self.details = pack(self.body, style(Gtk.Box(orientation=VERTICAL, spacing=6), "import-info"))
        self.name = pack(self.details, style(label(), "heading"))
        self.connection = pack(self.details, style(Gtk.Label(label="Подключение", xalign=0), "muted"))
        self.address = pack(self.details, style(label(), "import-file"))
        self.caption = pack(self.details, style(Gtk.Label(label="Группа", xalign=0), "muted"))
        self.destination = pack(self.details, label())
        self.reason = pack(self.details, Gtk.Label(xalign=0, wrap=True, max_width_chars=32))
        self.message = pack(self.box, style(label(), "muted"))
        actions = pack(self.box, Gtk.Box(spacing=6))
        self.bulk = control(actions, "Снять все", self.toggle_bulk, "Выбрать новые без ручной настройки или снять отметки")
        pack(actions, Gtk.Box(), True)
        self.cancel = control(actions, "Отмена", manager.back)
        self.save = style(control(actions, "Добавить", self.commit), "primary")
        self.group.connect("changed", self.update)
        self.tree.get_selection().connect("changed", self.update)
        self.box.show_all()
        manager.pages.set_visible_child_name("import")
        self.tree.set_cursor(Gtk.TreePath.new_from_indices([0]))
        self.update()

    def build_tree(self):
        # A fixed-height view keeps the 4096-row case independent of widget count.
        self.store = Gtk.ListStore(bool, bool, str, str, str, str)
        for i, row in enumerate(self.model.rows):
            address = row.endpoint.label if row.endpoint else "—"
            self.store.append([i in self.model.selected, i in self.model.allowed, row.name,
                               address, *STATUS[row.status]])
        self.tree = Gtk.TreeView(model=self.store, headers_visible=False, enable_search=False)
        self.tree.get_accessible().set_name("Профили для импорта. Пробел меняет отметку")
        self.scroll.add(self.tree)

        def column(title, renderer, width, **attributes):
            item = Gtk.TreeViewColumn(title, renderer, **attributes)
            item.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
            item.set_fixed_width(width)
            self.tree.append_column(item)
            return item

        check = Gtk.CellRendererToggle()
        check.connect("toggled", lambda _, path: self.toggle(int(path)))
        column("Выбрать", check, 32, active=0, sensitive=1, activatable=1)
        self.alias = column("Имя", Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.END, height=37), 118, text=2)
        self.target = column("Адрес", Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.END,
                             font="Monospace 9", foreground="#c2d6ee"), 60, text=3)
        self.target.set_expand(True)
        column("Статус", Gtk.CellRendererText(xalign=1, xpad=9), 128, text=4, foreground=5)
        self.tree.set_fixed_height_mode(True)
        self.tree.get_selection().set_mode(Gtk.SelectionMode.BROWSE)
        self.tree_height = 0
        self.tree.connect_after("size-allocate", self.reveal_after_resize)

    def reveal_after_resize(self, tree, allocation):
        # Only the new allocation knows which rows fit below the details panel.
        # Don't pull the viewport back when a user scrolls without resizing it.
        if allocation.height == self.tree_height:
            return
        self.tree_height = allocation.height
        cursor, _ = tree.get_cursor()
        if cursor is not None:
            tree.scroll_to_cell(cursor, None, True, 0.5, 0)

    def layout(self, w, h):
        panel = self.manager.panel
        style(panel, "drawer", False)
        panel.set_halign(Gtk.Align.CENTER)
        panel.set_valign(Gtk.Align.CENTER)
        panel.set_margin_top(0)
        width = min(w - 12, 710 if self.expanded else 528)
        height = min(h - 12, 190 + 39 * min(8, max(4, len(self.model.rows))))
        panel.set_size_request(width, height)
        narrow = width < 654 or h < 390
        self.narrow = narrow
        self.mode.set_label("Компактно" if self.expanded else "Подробно")
        self.mode.set_tooltip_text(self.mode.get_label())
        self.details.set_visible(self.expanded)
        self.body.set_orientation(VERTICAL if narrow else Gtk.Orientation.HORIZONTAL)
        self.details.set_size_request(-1 if narrow else 282, -1)
        self.details.set_spacing(2 if narrow else 6)
        for field in (self.name, self.connection, self.caption, self.destination):
            field.set_visible(not narrow)
        self.alias.set_expand(self.expanded)
        self.target.set_visible(not self.expanded)
        self.update()

    def toggle_mode(self):
        self.expanded = not self.expanded
        self.manager.layout()
        self.tree.grab_focus()

    def toggle(self, index):
        self.tree.set_cursor(Gtk.TreePath.new_from_indices([index]))
        self.model.toggle(index)
        self.store[index][0] = index in self.model.selected
        self.update()

    def toggle_bulk(self):
        self.model.toggle_bulk()
        for i in self.model.allowed:
            self.store[i][0] = i in self.model.selected
        self.update()

    def update(self, *_):
        cursor = self.tree.get_selection().get_selected_rows()[1]
        if not cursor:
            return
        self.index = cursor[0].get_indices()[0]
        row = self.model.rows[self.index]
        text(self.name, row.name)
        text(self.address, row.endpoint.label if row.endpoint else "—")
        allowed = self.index in self.model.allowed
        choice = self.group.get_active()
        destination = self.model.destination(row, choice) if choice >= 0 else ""
        text(self.caption, "Группа" if allowed else "Импорт")
        text(self.destination, (destination or "Без группы") if allowed else "Не добавляется")
        text(self.reason, row.reason or "Будет создан новый профиль SSH.")
        note = NOTICE if self.expanded or not row.reason else row.reason
        if self.expanded and self.narrow and allowed:
            note = "Группа: " + self.destination.get_text()
        text(self.message, note)
        style(self.message, "warning", not self.expanded and row.status in ("skip", "key"))
        style(self.reason, "warning", row.status in ("skip", "key"))
        count = len(self.model.selected)
        self.bulk.set_label("Снять все" if count else "Выбрать все")
        self.bulk.set_sensitive(bool(count or self.model.defaults))
        self.save.set_sensitive(bool(count) and choice >= 0)
        self.save.set_label(f"Добавить ({count})")

    def commit(self):
        m = self.manager
        if m.app.manager is not m or m.preview is not self or m.app.closed:
            return
        try:
            saved = self.model.save(self.group.get_active())
        except ValueError as exc:
            m.warn(str(exc))
        except OSError:
            m.warn("Не удалось записать профили. Проверьте права доступа.")
        else:
            m.end_import(saved)
