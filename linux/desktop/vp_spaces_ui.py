"""Transient GTK workspace chooser: compact drill-down or right-hand preview."""

import os
from pathlib import Path

from vp_core import AUTH, SSHBook, profile_file
from vp_gtk import Gtk, Pango, alert, label, pack, style
from vp_manager import control
from vp_workspaces import capture, prepare, resolve

VERTICAL = Gtk.Orientation.VERTICAL


def note(text):
    widget = style(Gtk.Label(label=text, xalign=0), "muted")
    widget.set_line_wrap(True)
    widget.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
    widget.set_max_width_chars(32)
    return widget


def caption(text):
    widget = label(text)
    widget.set_max_width_chars(14)
    widget.set_tooltip_text(text)
    return widget


def miniature(tab):
    area = Gtk.DrawingArea()
    area.set_size_request(24, 18)

    def draw(widget, cr):
        cr.translate(.5, (widget.get_allocated_height() - 16) // 2 + .5)
        cr.set_source_rgb(.50, .86, .77)
        cr.set_line_width(1)
        cr.rectangle(0, 0, 23, 16)
        cr.stroke()
        if len(tab["panes"]) == 2:
            across = tab["axis"] == "horizontal"
            pos = round((23 if across else 16) * tab["ratio"] / 1000)
            if across:
                cr.move_to(pos, 0)
                cr.line_to(pos, 16)
            else:
                cr.move_to(0, pos)
                cr.line_to(23, pos)
            cr.stroke()
            x, y = (pos, 0) if across else (0, pos)
            cr.set_source_rgba(.50, .86, .77, .25)
            if tab["focus"]:
                cr.rectangle(x, y, 23 - x, 16 - y)
            else:
                cr.rectangle(0, 0, x if across else 23, 16 if across else y)
            cr.fill()

    area.connect("draw", draw)
    return area


def profiles_for(item, session=None):
    if any("profile" in spec for tab in item["tabs"] for spec in tab["panes"]):
        return session.book().items if session is not None else SSHBook(profile_file()).items
    return []


def confirm(window, plan):
    """One bounded, cancel-by-default review, even for 64 distinct targets."""
    if not plan.targets and not plan.skipped:
        return True
    dialog = Gtk.Dialog(title="Добавить вкладки" if plan.tabs else "Нет доступных вкладок",
                        transient_for=window, modal=True, destroy_with_parent=True)
    dialog.add_button("Отмена" if plan.tabs else "Закрыть", Gtk.ResponseType.CANCEL)
    if plan.tabs:
        dialog.add_button("Подключиться по SSH" if plan.targets else "Добавить", Gtk.ResponseType.YES)
    dialog.set_default_response(Gtk.ResponseType.CANCEL)
    content = dialog.get_content_area()
    content.set_border_width(12)
    content.set_spacing(8)
    if plan.targets:
        pack(content, Gtk.Label(label=f"Новых подключений SSH: {len(plan.targets)}. Проверить цели:", xalign=0))
    scroller = pack(content, Gtk.ScrolledWindow(), True)
    scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroller.set_size_request(396, 90)
    scroller.set_propagate_natural_height(True)
    scroller.set_max_content_height(min(340, max(110, window.get_allocated_height() - 170)))
    lines = []
    for p in plan.targets:
        address = p.label + (":22" if p.endpoint.port == 22 else "")
        lines.append(address + " · " + AUTH[p.auth])
    if plan.skipped:
        lines.extend(["Будут пропущены:" if plan.tabs else "Пропущены:", *plan.skipped])
    text = Gtk.Label(label="\n".join(lines), xalign=0, yalign=0)
    text.set_line_wrap(True)
    text.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
    text.set_max_width_chars(42)
    scroller.add(text)
    dialog.show_all()
    try:
        return dialog.run() == Gtk.ResponseType.YES and bool(plan.tabs)
    finally:
        dialog.destroy()


class SpacePanel:
    def __init__(self, app, store):
        self.app, self.store, self.origin = app, store, app.ws.focus
        self.index = 0
        self.layer = Gtk.EventBox()
        self.layer.set_visible_window(False)
        self.panel = style(style(Gtk.Box(orientation=VERTICAL, spacing=6), "ssh-manager"), "spaces")
        self.panel.set_halign(Gtk.Align.END)
        self.layer.add(self.panel)
        app.overlay.add_overlay(self.layer)
        self.layer.connect("button-press-event", self.outside)
        self.resize_id = app.overlay.connect("size-allocate", self.resize)
        self.layer.show_all()
        self.layer.grab_add()
        self.render()

    @property
    def wide(self):
        return self.store.view == "layout"

    def outside(self, _, event):
        x, y = event.get_root_coords()
        origin = self.app.window.get_window().get_origin()
        left, top = self.panel.translate_coordinates(self.app.window, 0, 0)
        if not (left <= x - origin[-2] < left + self.panel.get_allocated_width()
                and top <= y - origin[-1] < top + self.panel.get_allocated_height()):
            self.close()
            return True
        return False

    def close(self):
        if self.app.spaces is self:
            self.app.spaces = None
            self.app.overlay.disconnect(self.resize_id)
            self.layer.grab_remove()
            self.layer.destroy()
            if not self.app.closed and self.origin.live and self.app.ws.focus is self.origin:
                self.origin.term.grab_focus()

    def keyboard(self, focus, key, ctrl, shift, alt):
        if key == "Escape":
            self.close()
            return True
        if key in ("Tab", "ISO_Left_Tab") and not (ctrl or alt):
            direction = Gtk.DirectionType.TAB_BACKWARD if shift else Gtk.DirectionType.TAB_FORWARD
            if not self.panel.child_focus(direction):
                self.app.window.set_focus(None)
                self.panel.child_focus(direction)
            return True
        if key in ("Up", "Down") and focus in self.rows:
            self.rows[(self.rows.index(focus) + (1 if key == "Down" else -1)) % len(self.rows)].grab_focus()
            return True
        return False

    def resize(self, _, allocation):
        if self.height == allocation.height:
            return
        self.height = allocation.height
        if self.scroller:
            # Leave room for both the header and the footer on a small window.
            cap = self.height // 3 if self.wide else self.height - 132
            self.scroller.set_max_content_height(max(46, cap))

    def switch(self):
        try:
            self.store.switch("list" if self.wide else "layout")
        except (ValueError, OSError) as exc:
            return self.error(exc)
        self.render()

    def choose(self, index):
        if self.wide:
            style(self.rows[self.index], "chosen", False)
            self.index = index
            style(self.rows[index], "chosen")
            self.rows[index].grab_focus()
            for child in self.details.get_children():
                child.destroy()
            self.preview(self.details, self.store.items[index])
            self.details.show_all()
            self.preview_scroll.get_vadjustment().set_value(0)
            return
        self.index = index
        self.render(detail=True)

    def render(self, detail=False, saving=False):
        for child in self.panel.get_children():
            child.destroy()
        self.rows, self.scroller, self.height = [], None, None
        self.panel.set_valign(Gtk.Align.FILL if self.wide else Gtk.Align.START)
        self.panel.set_size_request(360 if self.wide else 314, -1)
        self.panel.set_margin_end(0 if self.wide else 9)
        self.panel.set_margin_top(0 if self.wide else 8)
        style(self.panel, "drawer", self.wide)
        head = pack(self.panel, Gtk.Box(spacing=3))
        title = "Сохранить раскладку" if saving else "Рабочие пространства"
        pack(head, style(label(title), "heading"), True)
        if not saving:
            self.switch_button = style(control(head, "Список" if self.wide else "Раскладка", self.switch,
                                               "Сменить вид и запомнить выбор"), "jade")
        control(head, "Закрыть", self.close, "Закрыть · Esc", "window-close-symbolic")
        separate = self.wide and self.store.items and not saving
        self.scroller = pack(self.panel, Gtk.ScrolledWindow(), self.wide and not separate)
        self.scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroller.set_propagate_natural_height(True)
        body = Gtk.Box(orientation=VERTICAL, spacing=4)
        self.scroller.add(body)
        self.details = body
        if separate:
            self.preview_scroll = pack(self.panel, Gtk.ScrolledWindow(), True)
            self.preview_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            self.details = Gtk.Box(orientation=VERTICAL, spacing=4)
            self.preview_scroll.add(self.details)
        foot = pack(self.panel, style(Gtk.Box(spacing=3), "space-foot"))
        items = self.store.items
        if saving:
            pack(body, Gtk.Label(label="Название", xalign=0))
            self.entry = pack(body, Gtk.Entry(max_length=64, placeholder_text="Например, Дом"))
            self.entry.get_accessible().set_name("Название пространства")
            self.entry.connect("activate", lambda *_: self.save())
            pack(body, note(f"Вкладок: {len(self.app.ws.pages)}. Без паролей, команд и вывода. "
                            "Ручной SSH останется локальной оболочкой."))
            control(foot, "Назад", self.render)
            pack(foot, Gtk.Box(), True)
            style(control(foot, "Сохранить", self.save), "primary")
            focus = self.entry
        else:
            if not items:
                pack(body, note("Нет сохранённых пространств. Дайте имя текущей раскладке."))
            if not detail or self.wide:
                for i, item in enumerate(items):
                    row = style(pack(body, Gtk.Button()), "space-row")
                    line = Gtk.Box(spacing=10)
                    row.add(line)
                    pack(line, miniature(item["tabs"][0]))
                    pack(line, caption(item["name"]), True)
                    pack(line, style(Gtk.Label(label=f'{len(item["tabs"])} вкл.'), "muted"))
                    style(row, "chosen", self.index == i)
                    row.get_accessible().set_name(item["name"])
                    row.connect("clicked", lambda _, idx=i: self.choose(idx))
                    self.rows.append(row)
            if detail and not self.wide:
                control(foot, "Назад", self.render)
            else:
                self.save_button = style(control(foot, "＋ Сохранить текущее", lambda: self.render(saving=True)), "jade")
            pack(foot, Gtk.Box(), True)
            if items and (detail or self.wide):
                self.preview(self.details, items[self.index])
                self.delete_button = style(control(foot, "Удалить", self.delete), "danger")
                self.add_button = style(control(foot, "Добавить", self.add), "primary")
            if self.rows:
                focus = self.rows[self.index]
            else:
                focus = self.add_button if items else self.save_button
        self.resize(None, self.app.overlay.get_allocation())
        self.panel.show_all()
        focus.grab_focus()
        if self.index and self.rows:
            def reveal(widget, allocation):
                widget.disconnect(handler)
                y = focus.translate_coordinates(body, 0, 0)[1]
                widget.get_vadjustment().clamp_page(y, y + focus.get_allocated_height())
            handler = self.scroller.connect_after("size-allocate", reveal)

    def preview(self, body, item):
        try:
            known = resolve(item, profiles_for(item, self.store.session))
        except (ValueError, OSError):
            known = {}
        pack(body, style(caption(item["name"]), "space-foot"))
        for i, tab in enumerate(item["tabs"]):
            line = pack(body, Gtk.Box(spacing=9, margin=4))
            pack(line, miniature(tab))
            current = tab["panes"][tab["focus"]]
            p = known.get(current.get("profile"))
            if "profile" in current:
                name = (p.name or p.label) if p else "Нет профиля"
            else:
                name = "sh" if current["shell"] == "sh" else Path(os.environ.get("SHELL") or "bash").name
            pack(line, style(caption(tab["title"] or name), "jade", i == item["active"]), True)
            kinds = ["SSH" if "profile" in s else "Локально" for s in tab["panes"]]
            pack(line, style(Gtk.Label(label=" + ".join(kinds)), "muted"))
            line.set_tooltip_text("\n".join(
                known[s["profile"]].label if s.get("profile") in known else s.get("cwd", "Нет профиля SSH")
                for s in tab["panes"]
            ))
        pack(body, note("Вкладки добавятся к текущим. SSH — только с подтверждением. Команды не повторяются."))

    def error(self, exc):
        message = str(exc) if isinstance(exc, ValueError) else "Проверьте доступ к файлам настроек."
        alert(self.app.window, "Рабочие пространства", message)

    def position(self, page):
        pair = self.app.boxes[page]
        if getattr(pair, "pending_ratio", None) is not None:
            return pair.pending_ratio
        size = pair.get_allocated_width() if page.axis == "horizontal" else pair.get_allocated_height()
        return max(0, min(1000, round(pair.get_position() * 1000 / size))) if size > 1 else 500

    def save(self):
        ws = self.app.ws
        try:
            remote = any(p.endpoint for tab in ws.pages for p in tab.panes)
            profiles = []
            if remote:
                session = self.store.session
                profiles = session.book().items if session is not None else SSHBook(profile_file()).items
            item = capture(self.entry.get_text(), ws, self.position, profiles, self.app.compact)
            self.store.save(item)
        except (ValueError, OSError) as exc:
            return self.error(exc)
        self.index = len(self.store.items) - 1
        self.render()

    def delete(self):
        item = self.store.items[self.index]
        if not alert(self.app.window, "Удалить пространство?", item["name"] + "\nОткрытые вкладки останутся.", True):
            return
        if self.app.spaces is not self:
            return
        try:
            self.store.remove(item)
        except (ValueError, OSError) as exc:
            return self.error(exc)
        self.index = max(0, self.index - 1)
        self.render()

    def add(self):
        item = self.store.items[self.index]
        try:
            self.store.check_current()
            plan = prepare(item, profiles_for(item, self.store.session))
            if plan.targets and not os.access("/usr/bin/ssh", os.X_OK):
                raise ValueError("Не найден /usr/bin/ssh.")
            if not confirm(self.app.window, plan) or self.app.spaces is not self:
                return
            if plan.targets or plan.skipped:
                # The modal review ran a nested event loop. Never change its target list.
                self.store.check_current()
                if plan != prepare(item, profiles_for(item, self.store.session)):
                    raise ValueError("Профили или папки изменились. Проверьте раскладку заново.")
        except (ValueError, OSError) as exc:
            return self.error(exc)
        self.close()
        self.app.append_layout(plan)
