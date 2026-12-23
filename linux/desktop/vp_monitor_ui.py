"""On-demand GTK monitor. The panel and the strip share one channel and history."""
import sys
import time

from vp_files import notice
from vp_gtk import Gdk, GLib, Gtk, button, label, pack, style
from vp_monitor import Collector, History, darwin_master

VERTICAL = Gtk.Orientation.VERTICAL
HORIZONTAL = Gtk.Orientation.HORIZONTAL
INTERVALS = (2, 5, 10)
JADE = (.36, .87, .70)
BLUE = (.51, .75, .99)
DASH = '—'


def pct(value):
    return DASH if value is None else f'{value:.0f}%'


def amount(n):
    for unit in ('Б', 'КБ', 'МБ', 'ГБ', 'ТБ', 'ПБ', 'ЭБ'):
        if n < 1024:
            break
        n /= 1024
    return f'{n:.1f}'.removesuffix('.0').replace('.', ',') + ' ' + unit


def rate(n):
    return DASH if n is None else amount(n) + '/с'


def uptime(seconds):
    if seconds is None:
        return DASH
    days, hours = divmod(seconds // 3600, 24)
    if days:
        return f'{days} д {hours} ч'
    minutes = seconds // 60 % 60
    return f'{hours} ч {minutes} мин' if hours else f'{minutes} мин {seconds % 60} с'


class Chart:
    def __init__(self, parent, history, network=False):
        self.history, self.network = history, network
        self.series = [('rx', BLUE), ('tx', JADE)] if network else [('cpu', JADE)]
        self.area = pack(parent, Gtk.DrawingArea())
        self.area.set_size_request(-1, 38 if network else 50)
        self.area.add_events(Gdk.EventMask.ENTER_NOTIFY_MASK | Gdk.EventMask.POINTER_MOTION_MASK
                             | Gdk.EventMask.LEAVE_NOTIFY_MASK)
        self.area.connect('draw', self.draw)
        self.area.connect('enter-notify-event', self.hover)
        self.area.connect('motion-notify-event', self.hover)
        self.area.connect('leave-notify-event', self.leave)
        self.caption = pack(parent, style(label('Последняя минута'), 'monitor-note'))
        self.cursor = None

    def nearest(self):
        rows = self.history.points
        if self.cursor is None or not rows:
            return None
        width = max(1, self.area.get_allocated_width() - 6)
        at = rows[-1].stamp - 60 * (1 - (self.cursor - 3) / width)
        return min(rows, key=lambda p: abs(p.stamp - at))

    def update(self):
        p = self.nearest()
        if p:
            ago = round(self.history.points[-1].stamp - p.stamp)
            value = f'↓ {rate(p.rx)}   ↑ {rate(p.tx)}' if self.network else 'CPU ' + pct(p.cpu)
            text = f'−{ago} с    {value}'
        else:
            text = 'Последняя минута'
            if not self.network and self.history.points and self.history.points[-1].cores:
                text += f' · ядер: {self.history.points[-1].cores}'
        self.caption.set_text(text)
        self.caption.set_tooltip_text(text)
        self.area.queue_draw()

    def hover(self, widget, event):
        self.cursor = event.x
        self.update()

    def leave(self, *_):
        self.cursor = None
        self.update()

    def draw(self, widget, cr):
        w, h = max(1, widget.get_allocated_width() - 6), widget.get_allocated_height() - 6
        cr.translate(3, 3)
        cr.set_source_rgb(.23, .29, .39)
        cr.set_dash([3, 3])
        cr.set_line_width(1)
        for y in (0, h // 2, h):
            cr.move_to(0, y + .5)
            cr.line_to(w, y + .5)
        cr.stroke()
        cr.set_dash([])
        rows = self.history.points
        if not rows:
            return
        peak = max(1, *(max(row.rx or 0, row.tx or 0) for row in rows)) if self.network else 100
        selected = self.nearest()
        for attr, color in self.series:
            last = None
            cr.set_source_rgb(*color)
            cr.set_line_width(1.6)
            for row in rows:
                value = getattr(row, attr)
                if value is None:
                    last = None
                    continue
                x = w * (1 - (rows[-1].stamp - row.stamp) / 60)
                y = h * (1 - value / peak)
                if last:
                    cr.move_to(*last)
                    cr.line_to(x, y)
                    cr.stroke()
                if not last or row is selected or row is rows[-1]:
                    cr.arc(x, y, 2.8 if row is selected else 1.65, 0, 6.284)
                    cr.fill()
                last = x, y


class Capacity:
    def __init__(self, box, title):
        top = pack(box, style(Gtk.Box(spacing=5), 'monitor-section'))
        pack(top, style(Gtk.Label(label=title), 'monitor-title'))
        self.total = pack(top, label(), True)
        self.total.set_xalign(1)
        self.bar = pack(box, Gtk.ProgressBar())
        self.bar.set_no_show_all(True)
        style(self.bar, 'ram', title == 'Память')
        bottom = pack(box, Gtk.Box(spacing=5))
        self.free = pack(bottom, style(label(), 'monitor-note'), True)
        self.percent = pack(bottom, style(Gtk.Label(), 'monitor-note'))

    def update(self, numbers):
        if numbers:
            used, total, free = numbers
            value = f'{amount(used * 1024)} / {amount(total * 1024)}'
            fraction = used / total
            self.bar.set_fraction(fraction)
            self.free.set_text('Свободно ' + amount(free * 1024))
            self.percent.set_text(pct(fraction * 100))
        else:
            value = DASH
            self.free.set_text('Свободно —')
            self.percent.set_text(DASH)
        self.bar.set_visible(bool(numbers))
        self.total.set_text(value)
        self.total.set_tooltip_text('Занято / всего: ' + value)
        return self.percent.get_text()


class Monitor:
    def __init__(self, pane, route):
        self.pane, self.route = pane, route
        self.details = self.paused = False
        self.interval, self.due = 5, 0
        self.history = History()
        master = darwin_master(pane) if sys.platform == 'darwin' else None
        if master and (master.route != route[:3] or master.profile != route[-1]):
            master = None
        self.worker = Collector(master if sys.platform == 'darwin' else route[:3])
        self.size, self.idle = (0, 0), None
        self.panel = pack(pane.content, style(Gtk.Box(orientation=VERTICAL), 'monitor'))
        head = pack(self.panel, style(Gtk.Box(spacing=2), 'monitor-head'))
        pulse = pack(head, Gtk.DrawingArea())
        pulse.set_size_request(18, 14)
        pulse.connect('draw', self.draw_pulse)
        self.summary = pack(head, label(), True)
        self.summary.set_max_width_chars(1)  # Long names must not enlarge the rail.
        self.toggle = pack(head, style(button('Подробнее', self.toggle_details), 'monitor-action'))
        self.hold = pack(head, button('Ⅱ', self.pause, 'Пауза', 26))
        self.dismiss = pack(head, button('×', self.close, 'Выключить мониторинг', 26))
        self.scroll = pack(self.panel, Gtk.ScrolledWindow(), True)
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        box = style(Gtk.Box(orientation=VERTICAL, spacing=5), 'monitor-body')
        self.scroll.add(box)
        cpu = pack(box, Gtk.Box())
        pack(cpu, style(label('Процессор'), 'monitor-title'), True)
        self.cpu = pack(cpu, style(Gtk.Label(), 'jade'))
        self.compute = Chart(box, self.history)
        self.memory = Capacity(box, 'Память')
        self.disk = Capacity(box, 'Диск /')
        net = pack(box, style(Gtk.Box(), 'monitor-section'))
        pack(net, style(label('Сеть'), 'monitor-title'), True)
        pack(net, style(Gtk.Label(label='без lo'), 'monitor-note'))
        self.speed = pack(box, label())
        self.network = Chart(box, self.history, True)
        bottom = pack(box, style(Gtk.Box(), 'monitor-section'))
        pack(bottom, label('Время работы'), True)
        self.uptime = pack(bottom, style(Gtk.Label(), 'monitor-title'))
        self.footer = pack(self.panel, style(Gtk.Box(spacing=6), 'monitor-footer'))
        self.status = pack(self.footer, label(), True)
        self.combo = pack(self.footer, Gtk.ComboBoxText())
        self.combo.set_can_focus(False)
        self.combo.set_tooltip_text('Интервал обновления')
        for n in INTERVALS:
            self.combo.append_text(f'{n} с')
        self.combo.set_active(1)
        self.combo.connect('changed', self.change_interval)
        self.panel.show_all()
        for part in (self.scroll, self.footer):
            part.set_no_show_all(True)
        self.layout()
        self.handler = pane.content.connect('size-allocate', self.resize)
        self.timer = GLib.timeout_add(200, self.tick)
        self.worker.request(0)
        self.worker.start()
        self.due = time.monotonic() + self.interval

    @staticmethod
    def draw_pulse(widget, cr):
        cr.translate(0, widget.get_allocated_height() / 2)
        cr.set_source_rgb(*JADE)
        cr.set_line_width(1.3)
        cr.move_to(0, 0)
        for point in ((4, 0), (6, -5), (9, 5), (11, 0), (15, 0)):
            cr.line_to(*point)
        cr.stroke()

    def resize(self, widget, allocation):
        if self.size != (allocation.width, allocation.height) and not self.idle:
            self.idle = GLib.idle_add(self.layout)

    def layout(self):
        self.idle = None
        container = self.pane.content
        width, height = container.get_allocated_width(), container.get_allocated_height()
        self.size = width, height
        self.side = self.details and width >= 760
        container.set_orientation(HORIZONTAL if self.side else VERTICAL)
        style(self.panel, 'rail', self.side)
        self.panel.set_size_request(280 if self.side else -1, -1)
        self.scroll.set_propagate_natural_height(self.details and not self.side)
        self.scroll.set_max_content_height(max(54, min(315, height // 2 - 60)))
        self.scroll.set_visible(self.details)
        self.footer.set_visible(self.details)
        self.toggle.set_label('В строку' if self.details else 'Подробнее')
        self.render()
        return False

    def toggle_details(self):
        self.details = not self.details
        if self.idle:
            GLib.source_remove(self.idle)
        self.layout()

    def change_interval(self, combo):
        index = combo.get_active()
        if 0 <= index < len(INTERVALS):
            self.due += INTERVALS[index] - self.interval
            self.interval = INTERVALS[index]

    def pause(self):
        self.paused = not self.paused
        self.worker.invalidate()
        self.history.previous = None
        self.due = 0
        self.hold.set_label('▶' if self.paused else 'Ⅱ')
        self.hold.set_tooltip_text('Продолжить' if self.paused else 'Пауза')
        self.render()

    def tick(self):
        same_session = self.pane.monitor_route() == self.route
        if not same_session or self.worker.stop.is_set():
            self.timer = None
            self.close()
            if same_session and self.pane.app.ws.focus is self.pane and self.pane.live and not self.pane.ended:
                notice(self.pane.app, 'Мониторинг остановлен. Проверьте SSH и доступ к данным Linux.')
            return False
        now = time.monotonic()
        result = self.worker.result()
        if result and not self.paused and result[0] == self.worker.generation:
            self.history.add(result[1], now)
            self.render()
        if not self.paused and now >= self.due and self.worker.request(self.worker.generation):
            self.due = now + self.interval
        return True

    def close(self):
        if self.pane.metrics is not self:
            return
        self.pane.metrics = None
        self.worker.close()
        for source in (self.timer, self.idle):
            if source:
                GLib.source_remove(source)
        self.pane.content.disconnect(self.handler)
        self.scroll.set_overlay_scrolling(False)
        self.panel.destroy()
        self.pane.content.set_orientation(VERTICAL)

    def render(self):
        endpoint = self.route[-1]
        name = getattr(endpoint, 'name', '') or endpoint.label
        self.status.set_markup('Пауза' if self.paused else '<span foreground="#5cdeb2">●</span>  Обновлять каждые')
        prefix = 'Пауза  ' if self.paused else ''
        if self.history.points:
            p = self.history.points[-1]
            cpu, up = pct(p.cpu), uptime(p.uptime)
            self.cpu.set_text(cpu)
            self.uptime.set_text(up)
            ram = self.memory.update(p.memory)
            disk = self.disk.update(p.disk)
            rates = (f'<span foreground="#83bffd">↓ {rate(p.rx)}</span>   '
                     f'<span foreground="#5cdeb2">↑ {rate(p.tx)}</span>')
            self.speed.set_markup(rates)
            self.compute.update()
            self.network.update()
            sep = '\n' if self.size[0] < 670 else '    '
            strip = (f'CPU <b>{cpu}</b>    RAM <b>{ram}</b>    Диск / <b>{disk}</b>'
                     f'{sep}{rates}    ◷ {up}')
        else:
            strip = 'Получаем данные…'
            self.memory.update(None)
            self.disk.update(None)
        self.summary.set_tooltip_markup(GLib.markup_escape_text(name) + '\n' + prefix + strip)
        if self.details:
            self.summary.set_markup('<b>' + GLib.markup_escape_text(name) + '</b>')
        else:
            self.summary.set_markup(prefix + strip)
