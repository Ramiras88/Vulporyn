"""One modal keyboard editor, two presentations, no terminal input replay."""

import re

from vp_core import DEFAULT_KEYS, MANAGER_KEYS, SHORTCUTS, chord
from vp_gtk import GLib, Gtk, alert, label, pack, style
from vp_manager import control, field


class KeyEditor:
    def __init__(self, app):
        self.app, self.keys = app, app.keys
        self.origin = app.ws.focus
        self.focus = app.window.get_focus()
        self.view = self.keys.view
        self.group = "Все"
        self.recording = False
        self.layer = style(Gtk.EventBox(), "ssh-shade")
        self.panel = style(style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7),
                                 "ssh-manager"), "key-editor")
        self.layer.add(self.panel)
        app.overlay.add_overlay(self.layer)
        head = pack(self.panel, Gtk.Box(spacing=4))
        pack(head, style(label("Горячие клавиши"), "heading"), True)
        self.switcher = control(head, "", self.switch)
        control(head, "Закрыть", self.close, "Закрыть · Esc", "window-close-symbolic")
        self.query = pack(self.panel, field("Поиск действий", "Найти действие или сочетание", 80))
        self.query.set_icon_from_icon_name(Gtk.EntryIconPosition.PRIMARY, "system-search-symbolic")
        self.query.connect("changed", lambda *_: self.refresh())
        self.filters = pack(self.panel, Gtk.Box(spacing=2))
        self.groups = {}
        for name in ("Все", "Вкладки", "Области", "SSH", "SFTP", "Текст"):
            self.groups[name] = control(self.filters, name, lambda g=name: self.filter(g))
        self.scroll = pack(self.panel, Gtk.ScrolledWindow(), True)
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.rows = Gtk.ListBox(activate_on_single_click=True)
        self.rows.get_accessible().set_name("Действия и сочетания")
        self.rows.connect("row-activated", self.begin)
        self.rows.set_placeholder(style(Gtk.Label(label="Нет совпадений"), "muted"))
        self.scroll.add(self.rows)
        self.note = pack(self.panel, style(label(), "muted"))
        foot = pack(self.panel, Gtk.Box(spacing=5))
        self.prefer_button = control(foot, "", self.prefer)
        pack(foot, Gtk.Box(), True)
        self.reset = control(foot, "Сбросить всё", self.reset_all, "Вернуть все сочетания · Ctrl+R")
        self.layer.show_all()
        self.layer.grab_add()
        self.resize_id = app.overlay.connect("size-allocate", self.layout)
        self.present()

    def layout(self, *_):
        w, h = self.app.overlay.get_allocated_width(), self.app.overlay.get_allocated_height()
        drawer = self.view == "drawer"
        self.panel.set_halign(Gtk.Align.END if drawer else Gtk.Align.CENTER)
        self.panel.set_valign(Gtk.Align.FILL if drawer else Gtk.Align.CENTER)
        self.panel.set_size_request(min(362 if drawer else 510, max(1, w - 12)),
                                    -1 if drawer else min(386, max(1, h - 12)))
        style(self.panel, "drawer", drawer)

    def present(self):
        drawer = self.view == "drawer"
        self.switcher.set_label("Компактно" if drawer else "Панель справа")
        self.switcher.set_tooltip_text("Переключить вид без изменения основного")
        self.filters.set_visible(drawer)
        same = self.keys.view == self.view
        self.prefer_button.set_label("Основной вид" if same else "Сделать основным")
        self.prefer_button.set_sensitive(not same)
        self.prefer_button.set_tooltip_text("В каком виде открывать редактор")
        self.layout()
        self.refresh()
        self.query.grab_focus_without_selecting()

    def switch(self):
        cmd = self.current()
        if self.view == "palette" and cmd and self.group not in ("Все", SHORTCUTS[cmd][0]):
            self.group = "Все"
        self.view = "palette" if self.view == "drawer" else "drawer"
        self.present()

    def filter(self, name):
        self.group = name
        self.refresh()
        self.query.grab_focus_without_selecting()

    def current(self):
        row = self.rows.get_selected_row()
        return row.cmd if row else None

    def reveal(self):
        if self.app.editor is self:
            row = self.rows.get_selected_row()
            if row:
                area = row.get_allocation()
                self.scroll.get_vadjustment().clamp_page(area.y, area.y + area.height)
        return False

    def message(self, text, warn=False):
        self.note.set_text(text)
        self.note.set_tooltip_text(text)
        style(self.note, "warning", warn)

    def refresh(self):
        keep = self.current()
        self.recording = False
        self.query.set_editable(True)
        self.rows.set_can_focus(True)
        for child in self.rows.get_children():
            child.destroy()
        for name, btn in self.groups.items():
            style(btn, "chosen", self.group == name)
        query = self.query.get_text().casefold().replace(" ", "")
        selected = None
        for cmd, (category, title, default) in SHORTCUTS.items():
            value = self.keys.mapping[cmd]
            if self.view == "drawer" and self.group not in ("Все", category):
                continue
            if query not in (title + value).casefold().replace(" ", ""):
                continue
            row = Gtk.ListBoxRow()
            row.cmd = cmd
            box = Gtk.Box(spacing=6)
            row.add(box)
            pack(box, label(title), True)
            row.key_label = pack(box, style(Gtk.Label(label=value or "Не задано"), "chord"))
            style(row.key_label, "modified", value != default)
            row.set_tooltip_text(f"{title} · Исходное: {default}")
            self.rows.add(row)
            if cmd == keep or selected is None:
                selected = row
        self.rows.show_all()
        self.rows.select_row(selected)
        GLib.idle_add(self.reveal)
        self.message("Enter — изменить · Del — убрать · ⌫ — вернуть")

    def begin(self, _, row):
        if row is None:
            return
        if self.recording:
            old = self.rows.get_row_at_index(self.record_index)
            old.key_label.set_text(self.keys.mapping[old.cmd] or "Не задано")
        self.rows.select_row(row)
        self.record_index = row.get_index()
        self.recording = True
        self.query.set_editable(False)
        row.grab_focus()
        row.key_label.set_text("Нажмите клавиши…")
        self.message("Esc — отменить запись")

    def commit(self, op, message):
        try:
            op()
        except ValueError as exc:
            self.message(str(exc), True)
            return
        except OSError:
            self.message("Не удалось записать настройки", True)
            return
        self.app.update_hints()
        self.present()
        self.message(message)

    def assign(self, cmd, value):
        message = "Сохранено"
        if (cmd not in MANAGER_KEYS and cmd != "selection" and value != self.keys.mapping[cmd]
                and re.fullmatch(r"Ctrl\+[A-Z]|F(?:[1-9]|1[0-2])", value)):
            message += f" · {value} → Vulporyn, не терминал"
        self.commit(lambda: self.keys.assign(cmd, value), message)

    def prefer(self):
        self.commit(lambda: self.keys.prefer(self.view), "Основной вид сохранён")

    def reset_all(self):
        if alert(self.app.window, "Вернуть все исходные сочетания?", ask=True):
            if self.app.editor is self:
                self.commit(self.keys.reset, "Исходные сочетания восстановлены")

    def keyboard(self, focus, key, ctrl, shift, alt):
        if key == "Escape":
            if self.recording:
                self.present()
            else:
                self.close()
            return True
        if self.recording:
            if key.startswith(("Shift_", "Control_", "Alt_", "Meta_", "Super_")):
                return True
            cmd = self.rows.get_row_at_index(self.record_index).cmd
            value = chord(key, ctrl, shift, alt)
            if key == "Delete":
                value = ""
            elif key == "BackSpace":
                value = DEFAULT_KEYS[cmd]
            self.assign(cmd, value)
            return True
        if key in ("Tab", "ISO_Left_Tab") and not ctrl and not alt:
            direction = Gtk.DirectionType.TAB_BACKWARD if shift else Gtk.DirectionType.TAB_FORWARD
            if not self.panel.child_focus(direction):
                self.app.window.set_focus(None)
                self.panel.child_focus(direction)
            return True
        if chord(key, ctrl, shift, alt) == "Ctrl+R":
            self.reset_all()
            return True
        if focus != self.query and not isinstance(focus, Gtk.ListBoxRow):
            return False
        row = self.rows.get_selected_row()
        if row and key in ("Down", "Up"):
            target = self.rows.get_row_at_index(row.get_index() + (1 if key == "Down" else -1))
            if target:
                self.rows.select_row(target)
                if focus != self.query:
                    target.grab_focus()
                self.reveal()
            return True
        if key in ("Return", "KP_Enter"):
            self.begin(None, row)
            return True
        if row and key in ("Delete", "BackSpace") and (
            focus != self.query or not self.query.get_text()
        ):
            value = "" if key == "Delete" else DEFAULT_KEYS[row.cmd]
            self.assign(row.cmd, value)
            return True
        return False

    def close(self):
        if self.app.editor is not self:
            return
        self.app.editor = None
        self.app.overlay.disconnect(self.resize_id)
        self.layer.grab_remove()
        self.layer.destroy()
        if not self.app.closed:
            if self.focus and self.focus.get_mapped() and self.app.ws.focus is self.origin:
                self.focus.grab_focus()
            else:
                self.app.activate()