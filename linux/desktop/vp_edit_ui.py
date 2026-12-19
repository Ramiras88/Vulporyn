"""One on-demand, memory-only GTK editor, scoped to the invoking SSH pane."""

import posixpath
from codecs import BOM_UTF8

from vp_edit import Changed, File, LIMIT, Recovery, differences
from vp_files import notice, worker
from vp_gtk import ALT, CTRL, SHIFT, Gdk, Gtk, Pango, alert, button, label, pack, style


class PrivateView(Gtk.TextView):
    # GTK normally exports every selection via PRIMARY, even without Ctrl+C.
    def do_realize(self):
        Gtk.TextView.do_realize(self)
        self.get_buffer().remove_selection_clipboard(self.get_clipboard(Gdk.SELECTION_PRIMARY))

    def do_unrealize(self):
        buf = self.get_buffer()
        buf.place_cursor(buf.get_start_iter())
        buf.add_selection_clipboard(self.get_clipboard(Gdk.SELECTION_PRIMARY))
        Gtk.TextView.do_unrealize(self)

    def do_copy_clipboard(self):
        pass

    def do_cut_clipboard(self):
        pass

    def do_populate_popup(self, popup):
        for item in popup.get_children():
            item.destroy()
        paste = Gtk.MenuItem(label='Вставить текст')
        paste.connect('activate', lambda _: self.emit('paste-clipboard'))
        popup.append(paste)
        paste.show()


def action(row, caption, fn, primary=False):
    widget = pack(row, button(caption, fn))
    widget.set_can_focus(True)
    if primary:
        style(widget, 'primary')
    return widget


class Editor:
    def __init__(self, panel, endpoint, pin, name):
        self.panel, self.pane, self.app = panel, panel.pane, panel.app
        self.pin = pin
        self.file = File(self.pane.remote, pin, name)
        self.doc = None
        self.busy = self.conflict = self.saved = False
        self.window = win = style(Gtk.Window(title='Редактор SFTP', transient_for=self.app.window,
                                            modal=True), 'vulp')
        style(win, 'remote-edit')
        win.set_default_size(520, 262)
        win.set_position(Gtk.WindowPosition.CENTER_ON_PARENT)
        win.set_icon(self.app.window.get_icon())
        top = style(Gtk.Box(spacing=10), 'edit-bar')
        title = endpoint + ' · ' + name
        self.caption = pack(top, style(label(title), 'edit-title'), True)
        self.caption.set_tooltip_text(title)
        self.caption.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        pack(top, style(Gtk.Label(label='UTF-8'), 'muted'))
        win.set_titlebar(top)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        win.add(box)
        self.message = pack(box, style(label(), 'edit-msg'))
        self.stack = pack(box, Gtk.Stack(), True)
        self.view = PrivateView(monospace=True, left_margin=12, right_margin=12,
                                top_margin=9, bottom_margin=9, accepts_tab=True)
        self.view.drag_source_unset()
        self.view.connect('drag-begin', lambda _, context: Gtk.drag_cancel(context))
        self.view.connect('drag-drop', lambda *_: True)
        self.buffer = self.view.get_buffer()
        self.buffer.connect('insert-text', self.before_insert)
        self.buffer.connect('changed', self.changed)
        edit = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.stack.add_named(edit, 'edit')
        pack(edit, Gtk.ScrolledWindow(), True).add(self.view)
        foot = pack(edit, style(Gtk.Box(spacing=10), 'edit-bar'))
        action(foot, 'Закрыть', win.close)
        pack(foot, style(label('Ctrl+S'), 'muted'), True)
        self.save_button = action(foot, 'Сохранить', self.save, True)
        diff = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.stack.add_named(diff, 'diff')
        pack(diff, style(Gtk.Label(label='−  На сервере       /       +  Ваш вариант', xalign=0), 'edit-key'))
        self.lines = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        pack(diff, Gtk.ScrolledWindow(), True).add(self.lines)
        foot = pack(diff, style(Gtk.Box(spacing=10), 'edit-bar'))
        self.back = action(foot, 'К правкам', self.resume)
        sibling = posixpath.basename(name) + '.mine'
        target = pack(foot, style(label(sibling), 'muted'), True)
        target.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        target.set_tooltip_text(name + '.mine')
        self.copy_button = action(foot, 'Сохранить копию', lambda: self.save(copy=True), True)
        self.copy_button.set_tooltip_text('Создать рядом, без замены: ' + name + '.mine')
        win.connect('delete-event', self.close)
        win.connect('key-press-event', self.key)
        self.app.file_editor = self
        self.lock(True)
        self.status('Чтение по SFTP…')
        win.show_all()
        win.present()
        worker(self.file.load, self.loaded)

    def status(self, text, warning=False):
        self.message.set_text(text)
        self.message.set_tooltip_text(text)
        style(self.message, 'warning', warning)

    def live(self):
        return (not self.app.closed and self.pane.live and self.pane.remote
                and tuple(self.pane.remote) == self.file.argv and self.pin == self.panel.edit_pin())

    def lock(self, busy):
        self.busy = busy
        self.view.set_editable(not busy and self.doc is not None)
        self.save_button.set_sensitive(not busy and self.doc is not None and self.buffer.get_modified())
        self.copy_button.set_sensitive(not busy)
        self.back.set_sensitive(not busy)

    def loaded(self, doc, error):
        if self.app.file_editor is not self:
            return
        self.lock(False)
        if error or not self.live():
            self.finish()
            if not self.app.closed:
                notice(self.app, 'Нужен обычный файл UTF-8 до 1 МиБ, LF или CRLF, без NUL и ссылок. Проверьте сеанс и права.')
            return
        self.doc = doc
        self.buffer.set_text(doc.text)
        self.buffer.place_cursor(self.buffer.get_start_iter())
        self.buffer.set_modified(False)
        self.resume()

    def text(self):
        return self.buffer.get_slice(*self.buffer.get_bounds(), True)

    def before_insert(self, buf, _position, text, length):
        if self.doc is None:
            buf.stop_emission_by_name('insert-text')
            return
        raw = self.doc.raw
        extra = 3 if raw.startswith(BOM_UTF8) else 0
        if b'\r\n' in raw:
            extra += buf.get_line_count() - 1 + text.count('\n')
        if ('\r' in text or '\0' in text or length + extra > LIMIT
                or length + extra + len(self.text().encode()) > LIMIT):
            buf.stop_emission_by_name('insert-text')
            self.status('Вставка отменена: нужен UTF-8 без CR и NUL, до 1 МиБ.', True)

    def changed(self, _buf):
        if self.doc and not self.busy:
            self.status('Есть несохранённые правки')
            self.save_button.set_sensitive(True)

    def resume(self):
        if self.doc is None:
            return
        self.conflict = False
        self.stack.set_visible_child_name('edit')
        self.lock(False)
        kind = 'CRLF' if b'\r\n' in self.doc.raw else 'LF'
        if self.doc.raw.startswith(BOM_UTF8):
            kind += ' · BOM'
        self.status('Есть несохранённые правки' if self.buffer.get_modified() else 'SFTP · ' + kind)
        self.view.grab_focus()

    def compare(self, rows):
        for child in self.lines.get_children():
            child.destroy()
        for sign, n, line in rows:
            color = {'−': 'edit-minus', '+': 'edit-plus'}.get(sign, 'edit-key')
            title = f'{n:>3}   {sign}  {line}' if n else line
            pack(self.lines, style(Gtk.Label(label=title, xalign=0, single_line_mode=True), color))
        self.lines.show_all()
        self.conflict = True
        self.status('На сервере новая версия. Оригинал не изменён.', True)
        self.stack.set_visible_child_name('diff')
        self.back.grab_focus()

    def save(self, copy=False):
        if self.busy or not self.doc or copy != self.conflict or not self.buffer.get_modified():
            return
        if not self.live():
            self.status('Исходный сеанс SSH закрыт. Запись недоступна.', True)
            return
        draft, original = self.text(), self.doc
        self.lock(True)
        self.status('Сохранение копии…' if copy else 'Проверка версии на сервере…')

        def run():
            try:
                return (self.file.copy if copy else self.file.save)(original, draft), None
            except Recovery as problem:
                return None, problem.backup
            except Changed as change:
                if copy:
                    raise
                try:
                    rows = differences(change.current.text, draft)
                except ValueError:
                    rows = [('…', 0, 'Новая версия не является текстом UTF-8')]
                return None, rows or [('…', 0, 'Проверьте права, время или формат файла')]

        def done(result, error):
            self.lock(False)
            if error:
                self.status('Копия не подтверждена. Проверьте .mine и права.' if copy else
                            'Запись не подтверждена. Проверьте файл, права и .vp-edit-* на сервере.', True)
            elif isinstance(result[1], str):
                self.status('Проверьте оригинал и резервный файл: ' + result[1], True)
                alert(self.window, 'Результат сохранения неизвестен',
                      'Проверьте файл на сервере и возможную резервную копию:\n' + result[1])
            elif result[1] is not None:
                self.compare(result[1])
            elif copy:
                self.saved = True
                self.finish()
                if not self.app.closed:
                    notice(self.app, 'Копия сохранена рядом: ' + posixpath.basename(self.file.name) + '.mine')
            else:
                self.saved = True
                self.doc = result[0]
                self.buffer.set_modified(False)
                self.resume()
                self.status('Сохранено на сервере')

        worker(run, done)

    def key(self, win, event):
        state = event.state & (CTRL | ALT | SHIFT)
        if not state and event.keyval == Gdk.KEY_Escape:
            if not self.busy:
                if self.conflict:
                    self.resume()
                else:
                    win.close()
            return True
        if state == CTRL:
            keymap = Gdk.Keymap.get_for_display(win.get_display())
            key = keymap.translate_keyboard_state(event.hardware_keycode, Gdk.ModifierType(0), 0)
            if (key[1] if key[0] else event.keyval) == Gdk.KEY_s:
                self.save()
                return True
        return False

    def close(self, *_):
        if self.busy and self.doc:
            self.status('Дождитесь окончания записи.', True)
            return True
        if self.buffer.get_modified() and not alert(
                self.window, 'Закрыть без сохранения?', 'Несохранённые правки будут потеряны.', True):
            return True
        self.finish()
        return True

    def finish(self):
        self.app.file_editor = None
        self.doc = None
        self.buffer.set_text('')
        self.window.destroy()
        if not self.app.ws.pages:
            self.app.shutdown()
        elif self.saved and self.live() and self.panel.usable():
            self.panel.refresh()
