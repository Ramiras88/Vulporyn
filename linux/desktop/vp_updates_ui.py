"""Modeless Jade corner. Network and artifact I/O stay off the GTK thread."""
from pathlib import Path
import threading

from vp_core import VERSION
from vp_gtk import Gdk, GLib, Gtk, Pango, label, pack, style
import vp_updates as updates
import vp_update_install as installer


def action(text, callback, tip=None):
    widget = Gtk.Button(label=text)
    widget.connect('clicked', lambda _: callback())
    if tip:
        widget.set_tooltip_text(tip)
        widget.get_accessible().set_name(tip)
    return widget


def size_text(size):
    if size < 1048576:
        return f'{max(1, round(size / 1024))} КБ'
    return f'{size / 1048576:.1f} МБ'.replace('.', ',')


class Updates:
    busy = chooser = item = path = error = None
    candidate = pending = None
    expanded = latest = syncing = disposed = False

    def __init__(self, app):
        self.app = app
        self.store = updates.Settings(None if app.portable else app.flags_path.with_name('updates.v1'))
        self.kind = updates.package()
        self.card = Gtk.EventBox(halign=Gtk.Align.END, valign=Gtk.Align.END,
                                 margin_end=7, margin_bottom=7, visible_window=False)
        self.card.set_size_request(254, 68)
        body = style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3), 'vp-update')
        self.card.add(body)
        lead = pack(body, Gtk.Box(spacing=6))
        lead.set_size_request(-1, 25)
        self.title = pack(lead, style(action('', self.toggle, 'Изменения и настройки'), 'update-title'), True)
        self.caption = self.title.get_child()
        self.caption.set_xalign(0)
        self.caption.set_ellipsize(Pango.EllipsizeMode.END)
        self.caption.set_max_width_chars(1)
        self.size = pack(lead, style(Gtk.Label(), 'update-size'))
        pack(lead, style(action('×', self.close, 'Закрыть'), 'update-icon'))
        tools = pack(body, Gtk.Box(spacing=6))
        tools.set_size_request(-1, 26)
        self.primary = pack(tools, style(action('', self.act), 'update-action'))
        # Never turn an already focused download button into consent: GTK can
        # deliver delayed clicked signals and keyboard auto-repeat after a redraw.
        self.install = pack(tools, style(action('Обновить при выходе', self.schedule), 'update-action'))
        self.undo = pack(tools, action('Отменить обновление', self.unschedule))
        self.later = pack(tools, action('Позже', self.close))
        pack(tools, Gtk.Box(), True)
        self.more = pack(tools, style(action('…', self.toggle, 'Изменения и настройки'), 'update-icon'))
        self.progress = pack(body, Gtk.ProgressBar())
        self.extra = pack(body, Gtk.ScrolledWindow())
        self.extra.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, margin_top=5, margin_end=8)
        self.extra.add(details)
        self.saved = pack(details, Gtk.Entry(editable=False, width_chars=8))
        self.notes = pack(details, Gtk.Label(xalign=0, wrap=True, max_width_chars=20,
                                             wrap_mode=Pango.WrapMode.WORD_CHAR))
        self.info = pack(details, Gtk.Label(xalign=0, wrap=True, max_width_chars=20))
        self.auto = pack(details, Gtk.CheckButton(label='Проверять раз в сутки'))
        self.pre = pack(details, Gtk.CheckButton(label='Предварительные версии'))
        self.auto.connect('toggled', lambda b: self.save(auto=b.get_active()))
        self.pre.connect('toggled', lambda b: self.save(pre=b.get_active()))
        self.skip = pack(details, action('Пропустить версию', self.skip_version))
        self.again = pack(details, action('Проверить ещё раз', self.check))
        body.show_all()
        self.card.set_no_show_all(True)
        app.overlay.add_overlay(self.card)
        app.overlay.connect('size-allocate', self.resize)
        self.resize(app.overlay, app.overlay.get_allocation())

    def resize(self, overlay, allocation):
        self.card.set_size_request(min(254, max(1, allocation.width - 14)), 68)
        self.extra.set_size_request(-1, max(60, min(205, allocation.height - 94)))

    def focused(self):
        focus = self.app.window.get_focus()
        return self.card.get_visible() and focus and focus.is_ancestor(self.card)

    def keyboard(self, event):
        key = Gdk.keyval_name(event.keyval)
        if key == 'Escape':
            if self.expanded:
                self.toggle()
            else:
                self.close()
            return True
        if key in ('Tab', 'ISO_Left_Tab'):
            chain = [b for b in (self.primary, self.install, self.undo, self.later, self.more, self.saved, self.auto,
                                  self.pre, self.skip, self.again, self.title)
                     if b.get_mapped() and b.is_sensitive()]
            current = self.app.window.get_focus()
            index = chain.index(current) if current in chain else -1
            step = -1 if key == 'ISO_Left_Tab' or event.state & Gdk.ModifierType.SHIFT_MASK else 1
            chain[(index + step) % len(chain)].grab_focus()
            return True
        return False  # Let GTK activate the focused button or copy the selectable path.

    def open(self):
        if self.chooser:
            self.chooser.present()
            return
        self.options = self.store.read()
        if not self.card.get_visible():
            self.cancel()
            self.reset()
        self.draw()
        self.card.show()
        (self.more if self.candidate else self.primary).grab_focus()

    def reset(self):
        self.expanded = False
        if self.pending:
            return
        self.candidate = None
        self.item = self.path = self.error = None
        self.expanded = self.latest = False

    def close(self):
        restore = self.focused()
        self.cancel()
        self.card.hide()
        self.reset()
        if restore and not self.app.closed:
            self.app.activate()

    def schedule(self):
        if (self.candidate and not self.pending and not self.disposed and self.install.get_mapped()
                and self.candidate.item == self.item and self.candidate.path == self.path):
            self.pending = self.candidate
            self.expanded = False
            self.draw()
            self.more.grab_focus()

    def unschedule(self):
        if self.pending and not self.disposed and self.undo.get_mapped():
            self.pending = None
            self.expanded = False
            self.draw()
            self.more.grab_focus()

    def apply_on_exit(self):
        saved, self.pending = self.pending, None
        if (saved and self.disposed and self.app.clean_exit and saved is self.candidate
                and saved.item == self.item and saved.path == self.path):
            if not installer.apply(saved):
                import sys
                print('Vulporyn: не удалось обновить AppImage. Проверьте прежний файл и копию.', file=sys.stderr)

    def dispose(self):
        self.disposed = True
        self.cancel()

    def cancel(self):
        if self.busy:
            self.busy.set()
            self.busy = None

    def toggle(self):
        if self.busy:
            return
        self.expanded = not self.expanded
        self.draw()
        if not self.expanded:
            (self.more if self.candidate else self.primary).grab_focus()
        elif self.path:
            self.saved.grab_focus()
            self.saved.select_region(0, -1)
        else:
            self.extra.get_vadjustment().set_value(0)

    def save(self, **fields):
        if self.syncing or (self.pending and 'pre' in fields):
            return
        try:
            self.options = self.store.change(**fields)
        except (ValueError, OSError):
            self.error = 'Настройки не сохранены'
            self.draw()
            return False
        if 'auto' in fields:
            self.app.schedule_updates(self.options.auto)
        if 'pre' in fields:
            self.reset()
            self.primary.grab_focus()
        self.draw()
        return True

    def skip_version(self):
        if self.item and self.save(skip='' if self.options.skip == self.item.tag else self.item.tag):
            self.close()

    def automatic(self):
        if self.pending or self.busy or self.card.get_visible() or self.app.closed:
            return
        options = self.store.reserve()
        if options:
            self.options = options
            self.check(auto=True)

    def check(self, auto=False):
        if self.pending or self.busy:
            return
        self.reset()
        if not auto:
            self.options = self.store.read()
            self.primary.grab_focus()
        pre = self.options.pre
        self.start(lambda token: updates.check(VERSION, self.kind, pre, token), auto=auto)

    def act(self):
        if self.candidate or self.disposed:
            return
        if self.busy:
            self.cancel()
            self.draw()
        elif self.path:
            self.toggle()
        elif self.item:
            self.choose()
        else:
            self.check()

    def choose(self):
        if self.chooser:
            return
        dialog = self.chooser = Gtk.FileChooserDialog(title='Папка для ' + self.item.name,
            transient_for=self.app.window, modal=True, destroy_with_parent=True,
            action=Gtk.FileChooserAction.SELECT_FOLDER)
        dialog.set_local_only(True)
        dialog.add_buttons('Отмена', Gtk.ResponseType.CANCEL, 'Скачать', Gtk.ResponseType.ACCEPT)
        dialog.connect('response', self.chosen, self.item)
        dialog.show_all()

    def chosen(self, dialog, response, item):
        folder = dialog.get_filename() if response == Gtk.ResponseType.ACCEPT else None
        self.chooser = None
        dialog.destroy()
        if not folder or self.disposed or self.item is not item or self.busy:
            return
        self.expanded = False
        self.error = None
        self.progress.set_fraction(0)

        def fetch(token):
            result = updates.fetch(item, Path(folder), token, lambda n: GLib.idle_add(self.advance, token, n))
            return result, installer.eligible(result)

        self.start(fetch, download=True)

    def advance(self, token, percent):
        if token is self.busy:
            self.progress.set_fraction(percent / 100)
            self.size.set_text(f'{percent} %')

    def start(self, operation, auto=False, download=False):
        token = self.busy = threading.Event()
        if not auto:
            self.draw()

        def work():
            result = error = None
            try:
                result = operation(token)
            except updates.UpdateError as exc:
                error = str(exc)
            except Exception:
                error = 'Не удалось обновить данные'
            GLib.idle_add(self.finish, token, result, error, auto, download)

        # Allow a cancelled download to clean its stage even during normal shutdown.
        threading.Thread(target=work, daemon=not download, name='release').start()

    def finish(self, token, result, error, auto, download):
        if self.busy is not token or self.disposed or self.app.closed:
            return
        self.busy = None
        if auto:
            saved = self.store.read()
            if (not result or not saved.auto or saved.pre != self.options.pre or result.tag == saved.skip):
                return
            self.options = saved
        self.error = error
        if download and result:
            saved, eligible = result
            self.path = saved.path
            self.candidate = saved if eligible else None
        elif not download:
            self.item = result
            self.latest = not result and not error
        self.draw()
        self.card.show()  # No grab_focus or present on background completion.
        if download and self.candidate:
            self.more.grab_focus()

    def draw(self):
        busy = bool(self.busy)
        ready = bool(self.item and not self.path and not busy)
        kind = updates.KINDS[self.kind]
        caption, detail, primary = 'Vulporyn ' + VERSION, '', 'Проверить'
        if busy:
            caption = 'Загрузка ' + kind if self.item else 'Проверяем…'
            detail, primary = '0 %' if self.item else '', 'Отменить'
        elif self.path:
            caption = 'При выходе' if self.pending else ('Готово' if self.candidate else 'Вручную')
            detail, primary = 'Подпись верна' if self.item.signed else 'Без подписи', 'Путь к файлу'
        elif self.error:
            caption, primary = self.error, 'Повторить'
        elif ready:
            caption, detail, primary = 'Обновление', size_text(self.item.size), 'Скачать ' + kind
        elif self.latest:
            caption, detail = 'Версия актуальна', VERSION
        markup = GLib.markup_escape_text(caption)
        if ready and not self.error:
            markup += ' <span foreground="#5cdeb2">' + self.item.tag[1:] + '</span>'
        self.caption.set_markup(markup)
        self.title.set_tooltip_text(self.error or 'Изменения и настройки')
        self.title.set_sensitive(not busy)
        self.size.set_text(detail)
        self.primary.set_label(primary)
        self.primary.set_visible(not self.candidate)
        self.install.set_visible(bool(self.candidate and not self.pending))
        self.undo.set_visible(bool(self.pending))
        self.pre.set_sensitive(not self.pending)
        self.again.set_sensitive(not self.pending)
        self.later.set_visible(ready)
        self.more.set_visible(not busy)
        self.progress.set_visible(busy and bool(self.item))
        self.extra.set_visible(self.expanded)
        self.notes.set_text(('Что нового · ' + self.item.tag[1:] + '\n' + self.item.notes) if ready else '')
        self.notes.set_visible(ready)
        text = 'Установлена ' + VERSION + '. GitHub. '
        if self.candidate:
            text += ('AppImage ' + self.item.tag + '. Замена с резервной копией при обычном выходе. '
                     'Окно и SSH не закрываются автоматически. ')
            if self.pending:
                text += '× только скрывает карточку. Отмена — через Обновления… '
        elif self.path or (self.item and not self.item.signed):
            text += 'Установка вручную. '
        if self.item and not self.item.signed:
            text += 'Без подписи. SHA-256 проверяет только целостность.'
        elif self.path:
            text += 'SHA-256 и подпись Ed25519 проверены.'
        else:
            text += 'При загрузке проверяются SHA-256 и опубликованная подпись Ed25519.'
        if self.kind in updates.MAC.values():
            text += (' DMG для ' + ('Apple Silicon' if self.kind == updates.MAC['arm64'] else 'Intel')
                     + '. Установка вручную. Подпись Vulporyn не заменяет проверку Apple.')
        self.info.set_text(text + (' Только ручная проверка.' if self.app.portable else ''))
        self.saved.set_text(str(self.path) if self.path else '')
        self.saved.set_visible(bool(self.path))
        self.syncing = True
        self.auto.set_visible(not self.app.portable)
        self.auto.set_active(self.options.auto)
        self.pre.set_active(self.options.pre)
        self.syncing = False
        self.skip.set_visible(ready and not self.app.portable)
        if ready:
            self.skip.set_label('Вернуть версию' if self.options.skip == self.item.tag else 'Пропустить версию')
        self.app.overlay.queue_resize()