"""One temporary, read-only comparison below the terminal workspace."""
import posixpath
import threading
import time
from typing import NamedTuple

from vp_diff import Fold, View, read_pair
from vp_edit import File
from vp_files import blocked, notice, safe, worker
from vp_gtk import Gdk, GLib, Gtk, Pango, SHIFT, button, label, pack, style


class Route(NamedTuple):
    pane: object
    pin: tuple
    argv: tuple
    title: str


def capture(pane):
    """Inspect an existing master, including uncached Bash SSH. Never rebind a panel."""
    from vp_sessions import identity

    ws = pane.app.ws
    page = ws.owner(pane)
    if pane.app.closed or not page or page.locked or not pane.live or pane.ended or not pane.pid:
        return None
    try:
        socket, endpoint = pane.foreground()
        if not socket or not endpoint:
            return None
        if any(p.foreground()[0] == socket for other in ws.pages if other.locked for p in other.panes):
            return None
        pin = socket, identity(socket)
        if pane.mux and pane.mux != pin:
            return None
        if pane.endpoint and (endpoint != pane.endpoint or socket != pane.socket):
            return None
        # Mirror Pane.spawn: only a portable primary has private SSH options.
        # A pinned secondary or a manual master uses the ordinary mux client.
        if pane.endpoint and not pane.mux and pane.app.portable:
            from vp_portable import ssh_commands

            argv = ssh_commands(endpoint, socket)[1]
        else:
            argv = endpoint.commands(socket)[1]
        if pane.endpoint and pane.remote != argv:
            return None
        return Route(pane, pin, tuple(argv), endpoint.label)
    except (OSError, ValueError):
        return None


def _caption(box, text, css):
    item = pack(box, style(label(text), css), True)
    item.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
    item.set_tooltip_text(text)
    return item


def ask(app, source, name):
    others = []
    seen = {source.pin}
    for page in app.ws.pages:
        for pane in page.panes:
            route = capture(pane)
            if route and route.pin not in seen:
                others.append(route)
                seen.add(route.pin)
    routes = [None, source, *others]

    dialog = Gtk.Dialog(title='Сравнить с…', transient_for=app.window, modal=True, destroy_with_parent=True)
    dialog.set_default_size(448, -1)
    dialog.add_button('Отмена', Gtk.ResponseType.CANCEL)
    dialog.add_button('Сравнить', Gtk.ResponseType.OK)
    dialog.set_default_response(Gtk.ResponseType.OK)
    box = dialog.get_content_area()
    box.set_border_width(12)
    box.set_spacing(9)
    _caption(box, '−  ' + source.title + '    ' + name, 'diff-minus')
    combo = pack(box, Gtk.ComboBoxText())
    combo.append_text('Этот ПК')
    combo.append_text('Этот сервер · ' + source.title)
    for i, route in enumerate(others, 1):
        combo.append_text(f'Другой сервер {i} · {route.title}')
    for cell in combo.get_cells():
        cell.set_property('ellipsize', Pango.EllipsizeMode.MIDDLE)
    row = pack(box, Gtk.Box(spacing=5))
    entry = pack(row, Gtk.Entry(activates_default=True, max_length=4096), True)
    entry.set_placeholder_text('Абсолютный путь к файлу')

    def browse():
        picker = Gtk.FileChooserDialog(title='Файл на ПК', transient_for=dialog, modal=True,
                                       destroy_with_parent=True, action=Gtk.FileChooserAction.OPEN)
        picker.set_local_only(True)
        picker.set_select_multiple(False)
        picker.add_button('Отмена', Gtk.ResponseType.CANCEL)
        picker.add_button('Выбрать', Gtk.ResponseType.OK)
        try:
            if picker.run() == Gtk.ResponseType.OK:
                filename = picker.get_filename()
                if filename and safe(filename) and len(filename) <= 4096:
                    entry.set_text(filename)
        finally:
            picker.destroy()

    find = pack(row, button('Обзор…', browse))
    find.set_can_focus(True)
    pack(box, style(Gtk.Label(label='Только чтение · UTF-8 · до 1 МиБ на файл', xalign=0), 'muted'))

    def changed(_):
        local = combo.get_active() == 0
        find.set_visible(local)
        entry.set_text('' if local else name)
        entry.grab_focus()

    def validate(_):
        path = entry.get_text()
        valid = safe(path) and path.startswith('/') and not path.endswith('/')
        dialog.set_response_sensitive(Gtk.ResponseType.OK, valid)

    combo.connect('changed', changed)
    entry.connect('changed', validate)
    dialog.show_all()
    combo.set_active(0)
    validate(entry)
    try:
        if dialog.run() == Gtk.ResponseType.OK and 0 <= combo.get_active() < len(routes):
            return routes[combo.get_active()], entry.get_text()
    finally:
        dialog.destroy()
    return None


def choose(panel, index, expected, epoch):
    app, pane = panel.app, panel.pane
    page = app.ws.page
    if blocked(app, pane, epoch=epoch) or panel.edit_target(index) != expected:
        return
    pin, name = expected
    source = capture(pane)
    if not source or source.pin != pin or tuple(pane.remote or ()) != source.argv:
        notice(app, 'Сеанс SFTP изменился. Обновите список файлов.')
        return
    choice = ask(app, source, name)
    if not choice or app.closed:
        return
    target, path = choice
    if (app.ws.page is not page or blocked(app, pane, target and target.pane, epoch=epoch)
            or panel.edit_target(index) != expected or capture(pane) != source
            or (target and capture(target.pane) != target)):
        notice(app, 'Сеанс или файл изменился. Выберите файлы заново.')
        return
    try:
        if not safe(path) or not path.startswith('/') or len(path) > 4096:
            raise ValueError
        left = File(source.argv, pin, name)
        right = File(target.argv, target.pin, path) if target else path
    except ValueError:
        notice(app, 'Проверьте полный путь к обычному файлу.')
        return
    if app.diff:
        app.diff.close(False)
    if app.compact:
        app.compact.close()
    else:
        panel.close()
    DiffPanel(app, source, target, left, right, epoch)


MESSAGES = {
    'equal': 'Файлы совпадают\nСодержимое одинаковое до последнего байта.',
    'binary': 'Двоичные файлы различаются\nПострочное сравнение недоступно.',
    'binary_equal': 'Двоичные файлы совпадают\nСодержимое одинаковое до последнего байта.',
    'complex': 'Слишком много строк, повторов или слишком длинная строка для сравнения',
    'error': 'Не удалось прочитать файлы. Проверьте путь, права и размер (до 1 МиБ). Ссылки не поддерживаются.',
}


def show_layout(cr, layout):
    import gi
    gi.require_version('PangoCairo', '1.0')
    from gi.repository import PangoCairo
    PangoCairo.show_layout(cr, layout)


class DiffPanel:
    # One viewport and one pair of adjustments for both columns. Layout cost
    # depends on the visible rows, not on the number of lines in either file.
    height = 24

    def __init__(self, app, source, target, left, right, epoch):
        self.app, self.page, self.epoch = app, app.ws.page, epoch
        self.routes = (source, target) if target else (source,)
        self.cancel = threading.Event()
        self.view = None
        self.status, self.busy = 'loading', True
        self.deadline = time.monotonic() + 35
        self.width = 0
        self.box = style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL), 'diff')
        head = pack(self.box, style(Gtk.Box(spacing=3), 'diff-head'))
        _caption(head, '▱  ' + posixpath.basename(left.name), 'diff-title')

        def action(title, callback, tip):
            item = pack(head, button(title, callback, tip))
            item.set_can_focus(True)
            item.get_accessible().set_name(tip)
            return item

        self.prev = action('⌃', lambda: self.move(-1), 'Предыдущее отличие · Shift+F7')
        self.count = pack(head, Gtk.Label(label='…'))
        self.next = action('⌄', lambda: self.move(1), 'Следующее отличие · F7')
        pack(head, Gtk.Box(), True)
        self.a = action('А · Отличия', lambda: self.switch(False), 'Только отличия')
        self.b = action('Б · Рядом', lambda: self.switch(True), 'Оба файла целиком')
        pack(head, Gtk.Box(), True)
        action('×', self.close, 'Закрыть сравнение · Esc')
        paths = pack(self.box, style(Gtk.Box(homogeneous=True), 'diff-paths'))
        for title, path, css in [('−  ' + source.title, left.name, 'diff-minus'),
                                 ('+  ' + (target.title if target else 'Локально'),
                                  right.name if target else right, 'diff-plus')]:
            col = pack(paths, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2), True)
            _caption(col, title, css)
            _caption(col, path, 'diff-path')
        self.message = pack(self.box, Gtk.Label(label='Чтение по SFTP…', wrap=True, max_width_chars=48), True)
        self.body = pack(self.box, Gtk.Box(orientation=Gtk.Orientation.VERTICAL), True)
        row = pack(self.body, Gtk.Box(), True)
        self.area = pack(row, Gtk.DrawingArea(can_focus=True), True)
        self.h, self.v = Gtk.Adjustment(), Gtk.Adjustment()
        pack(row, Gtk.Scrollbar(orientation=Gtk.Orientation.VERTICAL, adjustment=self.v))
        self.horizontal = pack(self.body, Gtk.Scrollbar(orientation=Gtk.Orientation.HORIZONTAL, adjustment=self.h))
        foot = pack(self.box, style(Gtk.Box(spacing=12), 'diff-foot'))
        self.summary = [pack(foot, style(Gtk.Label(), css)) for css in ('muted', 'diff-minus', 'diff-plus')]
        pack(foot, Gtk.Box(), True)
        pack(foot, Gtk.Label(label='Только чтение'))
        self.area.add_events(int(Gdk.EventMask.BUTTON_PRESS_MASK) | int(Gdk.EventMask.SCROLL_MASK)
                             | int(Gdk.EventMask.SMOOTH_SCROLL_MASK))
        self.area.connect('draw', self.draw)
        self.area.connect('size-allocate', lambda *_: self.resize())
        self.area.connect('button-press-event', self.click)
        self.area.connect('scroll-event', self.scroll)
        for adj in (self.v, self.h):
            adj.connect('value-changed', lambda *_: self.area.queue_draw())
        app.diff = self
        app.lower.pack2(self.box, False, False)
        self.box.show_all()
        self.body.hide()
        self.controls(False)
        self.fit(394)
        self.guard = GLib.timeout_add(350, self.check)
        cancel = self.cancel
        # No writes to drain. A blocked local mount must not hold up process exit.
        worker(lambda: read_pair(left, right, cancel), self.loaded, daemon=True)

    def controls(self, active):
        for item in (self.a, self.b, self.prev, self.next, self.count):
            item.set_visible(active)
        style(self.a, 'chosen', not self.view or not self.view.split)
        style(self.b, 'chosen', bool(self.view and self.view.split))

    def fit(self, size):
        available = self.app.overlay.get_allocated_height()
        self.app.lower.set_position(max(78, available - size))

    def uses(self, pane):
        return any(route.pane is pane for route in self.routes)

    def live(self):
        app = self.app
        return (app.diff is self and not app.closed and self.page is app.ws.page
                and self.epoch == app.ws.lock_epoch and not self.cancel.is_set()
                and all(capture(r.pane) == r for r in self.routes))

    def check(self):
        if not self.live() or (self.busy and time.monotonic() >= self.deadline):
            self.guard = None
            self.close(False)
            if not self.app.closed:
                notice(self.app, 'Сравнение остановлено: сеанс изменился или истекло время ожидания.')
            return False
        return True

    def loaded(self, result, error):
        if not self.live():
            self.close(False)
            return
        self.busy = False
        self.status = 'error' if error else result.status
        if self.status != 'different':
            key = 'binary_equal' if self.status == 'binary' and result.identical else self.status
            self.message.set_text(MESSAGES[key])
            self.message.set_justify(Gtk.Justification.CENTER)
            if self.status in ('equal', 'binary'):
                self.summary[0].set_text('UTF-8' if self.status == 'equal' else 'Двоичные данные или не UTF-8')
            self.fit(216)
            return
        self.view = View(result)
        self.message.hide()
        self.body.show()
        for item, value, prefix in zip(self.summary, result.counts, ('Замен: ', '− ', '+ ')):
            item.set_text(prefix + str(value))
        self.controls(True)
        self.refresh(True)
        GLib.idle_add(self.reveal)

    def close(self, focus=True):
        if self.app.diff is not self:
            return
        self.app.diff = self.view = None
        self.cancel.set()
        if self.guard:
            GLib.source_remove(self.guard)
            self.guard = None
        self.box.destroy()
        if focus and not self.app.closed and self.app.ws.focus:
            self.app.ws.focus.term.grab_focus()

    def keyboard(self, focus, key, ctrl, shift, alt):
        if ctrl or alt:
            return False
        if key == 'Escape' and not shift:
            self.close()
            return True
        if key == 'F7':
            self.move(-1 if shift else 1)
            return True
        if focus == self.area:
            step = {'Up': -1, 'Down': 1, 'Page_Up': -8, 'Page_Down': 8}.get(key)
            if step:
                self.v.set_value(self.v.get_value() + self.height * step)
                return True
        return False

    def switch(self, split):
        if self.view and split != self.view.split:
            self.view.switch(split)
            self.controls(True)
            self.fit(546 if split else 394)
            self.refresh(True)
            GLib.idle_add(self.reveal)

    def move(self, step):
        if self.view:
            self.view.move(step)
            self.refresh(True)

    def refresh(self, reveal=False):
        if not self.view:
            return
        self.count.set_text(f'{self.view.current + 1} из {len(self.view.positions)}')
        self.resize()
        if reveal:
            self.reveal()
        self.area.queue_draw()

    def reveal(self):
        if self.view:
            height = self.area.get_allocated_height()
            self.v.set_value(max(0, self.view.anchor * self.height - height // 3))
        return False

    def resize(self):
        if not self.view:
            return
        height = max(1, self.area.get_allocated_height())
        width = max(1, self.area.get_allocated_width() // (2 if self.view.split else 1))
        self.v.configure(self.v.get_value(), 0, max(height, len(self.view.lines) * self.height),
                         self.height, height, height)
        self.h.configure(self.h.get_value(), 0, max(width, self.width), 32, width, width)
        self.horizontal.set_visible(self.width > width)

    def click(self, area, event):
        if self.view and event.button == 1 and event.type == Gdk.EventType.BUTTON_PRESS:
            area.grab_focus()
            self.view.click(int((self.v.get_value() + event.y) // self.height))
            self.refresh()
            return True
        return False

    def scroll(self, _, event):
        direction = Gdk.ScrollDirection
        if event.direction == direction.SMOOTH:
            _, dx, dy = event.get_scroll_deltas()
        else:
            dx, dy = {direction.UP: (0, -1), direction.DOWN: (0, 1),
                      direction.LEFT: (-1, 0), direction.RIGHT: (1, 0)}.get(event.direction, (0, 0))
        if event.state & SHIFT:
            dx, dy = dx or dy, 0
        self.h.set_value(self.h.get_value() + 48 * dx)
        self.v.set_value(self.v.get_value() + self.height * 3 * dy)
        return True

    def draw(self, area, cr):
        if not self.view:
            return False
        w, h = area.get_allocated_width(), area.get_allocated_height()
        top, offset = int(self.v.get_value()), int(self.h.get_value())
        layout = area.create_pango_layout('')
        layout.set_font_description(Pango.FontDescription.from_string('Monospace 10'))
        layout.set_single_paragraph_mode(True)
        layout.set_auto_dir(False)
        height = self.height
        widest = self.width

        def color(rgb):
            cr.set_source_rgb(*(v / 255 for v in bytes.fromhex(rgb)))

        def fill(x, y, width, rgb):
            color(rgb)
            cr.rectangle(x, y, width, height)
            cr.fill()

        def text(x, y, value, ink, mark=(), plus=False):
            layout.set_text(value, -1)
            attrs = Pango.AttrList()
            if mark and mark[0] < mark[1]:
                bg = (0x0707, 0x6969, 0x5252) if plus else (0x8080, 0x5050, 0x2020)
                attr = Pango.attr_background_new(*bg)
                attr.start_index, attr.end_index = (len(value[:i].encode()) for i in mark)
                attrs.insert(attr)
            layout.set_attributes(attrs)
            width, size = layout.get_pixel_size()
            color(ink)
            cr.move_to(x, y + (height - size) // 2)
            show_layout(cr, layout)
            return width

        color('101421')
        cr.paint()
        for index in range(top // height, min(len(self.view.lines), (top + h) // height + 1)):
            line = self.view.lines[index]
            y = index * height - top
            if isinstance(line, Fold):
                fill(0, y, w, '182132')
                expanded = line.start in self.view.expanded
                arrow = '⌄' if expanded else '›'
                text(14, y, arrow + '  ' + line.title[:max(1, (w - 275) // 9)], 'c3d4ed')
                hint = 'Свернуть' if expanded else f'Совпадающие строки: {line.count}'
                text(max(65, w - 9 * len(hint) - 12), y, hint, 'a5b8d2')
                continue
            cells = (line.left, line.right) if self.view.split else (line.left or line.right,)
            width = w // len(cells)
            for i, cell in enumerate(cells):
                x = i * width
                if not cell:
                    fill(x, y, width, '151a27')
                    continue
                changed = line.change is not None
                plus = changed and cell is line.right
                sign, ink = ' ', 'dce3f2'
                if changed:
                    sign, ink = ('+', 'a1f7da') if plus else ('−', 'ffda9d')
                    fill(x, y, width, '12352f' if plus else '352b25')
                gutter = text(x + 5, y, f'{cell.number:5} {sign} ', ink if changed else '91a4be') + 6
                cr.save()
                cr.rectangle(x + gutter, y, max(0, width - gutter), height)
                cr.clip()
                length = text(x + gutter - offset, y, cell.text, ink, cell.highlight, plus)
                cr.restore()
                widest = max(widest, gutter + length + 12)
            if line.change == self.view.current:
                fill(0, y, 3, '83bffd')
            if self.view.split:
                fill(width, y, 1, '354258')
        if widest > self.width:
            self.width = widest
            GLib.idle_add(self.resize)
        return False
