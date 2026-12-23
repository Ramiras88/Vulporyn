"""Local shell suggestions. Never keep typed text, only catalogue indices and length."""
from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass, field, replace
from pathlib import Path


def parse(text):
    rows = {}
    for line in text.split('\n'):
        if not line:
            continue
        command, _, description = line.partition('\t')
        # Only plain ASCII words, options and spaces can enter the generated rc.
        if (not re.fullmatch(r'[A-Za-z][A-Za-z0-9-]*(?: [A-Za-z0-9-]+)*', command)
                or len(command) > 96 or not description.isprintable()
                or not description.strip() or len(description) > 128):
            raise ValueError('Некорректная строка suggestions.tsv')
        rows.setdefault(command, description)
    if not 0 < len(rows) <= 512:
        raise ValueError('Некорректный размер suggestions.tsv')
    return tuple(rows.items())


try:
    CATALOGUE = parse(Path(__file__).with_name('suggestions.tsv').read_text('utf-8'))
except (OSError, ValueError):
    CATALOGUE = ()


_CSI = '[99;54~'


def binding(directory):
    # The only user input in this function lives in Bash's own editor. Never
    # interpolate the line, a description, or a request into executable code.
    if not CATALOGUE:
        return '', '__vp_emit R'
    choices = '\n'.join(f"        {i}) __vp_cmd='{cmd}' ;;" for i, (cmd, _) in enumerate(CATALOGUE))
    path = shlex.quote(str(Path(directory) / 'suggest'))
    setup = r"""if [[ -p @path@ && -o emacs && $- != *[ax]* && ! -v __vp_epoch ]] &&
   ! type -t __vp_suggest >/dev/null &&
   [[ $(builtin bind -p; builtin bind -s; builtin bind -X) != *'"\e@key@'* ]] &&
   builtin bind -x '"\e@key@":__vp_suggest' 2>/dev/null; then
    __vp_epoch=0
    function __vp_suggest {
        [[ $- != *[ax]* && -o emacs && $BASHPID == $$ && -p @path@ &&
           -v READLINE_LINE && -v READLINE_POINT ]] || return 0
        local __vp_stamp __vp_id __vp_len __vp_extra __vp_cmd
        IFS=' ' builtin read -r -t 0.05 -n 40 __vp_stamp __vp_id __vp_len __vp_extra 2>/dev/null <>@path@ || return 0
        [[ -z $__vp_extra && $__vp_stamp == "$__vp_epoch" && $__vp_stamp != 0 &&
           $__vp_len == "${#READLINE_LINE}" && $__vp_len == "$READLINE_POINT" ]] || return 0
        case "$__vp_id" in
@choices@
        *) return 0 ;;
        esac
        # Length is the exact decimal string produced by Bash above. test
        # (unlike [[ == ]]) remains case sensitive under shopt nocasematch.
        if (( __vp_len >= 2 && __vp_len < ${#__vp_cmd} )) &&
           builtin test "$READLINE_LINE" = "${__vp_cmd:0:__vp_len}"; then
            READLINE_LINE+=${__vp_cmd:__vp_len}
            READLINE_POINT=${#READLINE_LINE}
        fi
    }
fi""".replace('@key@', _CSI).replace('@choices@', choices).replace('@path@', path)
    prompt = r"""if [[ -v __vp_epoch && -p @path@ ]] &&
           [[ $(builtin bind -X) == *'"\e@key@": "__vp_suggest"'* ]]; then
            __vp_epoch=${EPOCHREALTIME//[.,]/}
            __vp_emit "R $__vp_epoch"
        else
            __vp_emit R
        fi""".replace('@key@', _CSI).replace('@path@', path)
    return setup, prompt


def enabled(path):
    from vp_core import _read_book

    try:
        return _read_book(path, 4) == b'on\n'
    except (OSError, ValueError):
        return False


def set_enabled(path, value):
    from vp_core import _atomic_setting, _lock_directory, _read_book

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _lock_directory(path.parent):
        _read_book(path, 4)
        _atomic_setting(path, b'on\n' if value else b'off\n')


def profile_id(pane):
    if pane and pane.catalog_saved:
        from vp_workspaces import reference
        return reference(pane.endpoint)
    return None


@dataclass(frozen=True)
class Options:
    """Preferences only. No command, endpoint, draft or read authorization."""
    popular: bool = True
    history: bool = False
    count: bool = False
    history_first: bool = True
    minimum: int = 2
    muted: frozenset = frozenset()
    snapshot: bytes | None = field(default=None, compare=False, repr=False)

    def encode(self):
        flags = self.popular, self.history, self.count, self.history_first
        if (not all(type(flag) is bool for flag in flags) or type(self.minimum) is not int
                or self.minimum not in (2, 3, 4) or len(self.muted) > 4096
                or not all(re.fullmatch('[a-f0-9]{64}', key) for key in self.muted)):
            raise ValueError
        header = ''.join(str(int(flag)) for flag in flags) + str(self.minimum)
        return ('\n'.join([header, *sorted(self.muted)]) + '\n').encode('ascii')

    @classmethod
    def load(cls, path):
        from vp_core import _read_book

        if path is None:
            return cls()
        raw = None
        try:
            raw = _read_book(path.with_name('hints.v1'), 270000)
            header, *keys = (raw or b'').decode('ascii').splitlines()
            if re.fullmatch('[01]{4}[234]', header):
                result = cls(*(flag == '1' for flag in header[:4]), int(header[4]), frozenset(keys), raw)
                if result.encode() == raw:
                    return result
        except (ValueError, OSError):
            pass
        return cls(snapshot=raw)

    def save(self, path):
        from vp_core import _atomic_setting, _lock_directory, _read_book

        if path is None:  # Portable: deliberately memory-only.
            return self
        target = path.with_name('hints.v1')
        data = self.encode()
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with _lock_directory(target.parent):
            if _read_book(target, 270000) != self.snapshot:
                raise ValueError
            _atomic_setting(target, data)
        return replace(self, snapshot=data)

    def rows(self, commands):
        history = tuple((cmd, 'История') for cmd in commands) if self.history else ()
        common = CATALOGUE if self.popular else ()
        rows = {}
        for cmd, description in (history + common if self.history_first else common + history):
            rows.setdefault(cmd, description)
        return tuple(rows.items())

    def matches(self, rows, text, *, details=False):
        if details:
            query = text.casefold().strip()
            return tuple(row for row in rows if query in row[0].casefold())
        if len(text) < self.minimum:
            return ()
        return tuple(row for row in rows if row[0].startswith(text) and row[0] != text)


def allowed(pane, *, local=False):
    app = pane.app
    tab = app.ws.page
    return bool(app.suggestions and tab and app.ws.focus is pane and not tab.locked and not tab.hints_muted
                and (app.hints.popular or (not local and app.hints.history))
                and (local or profile_id(pane) not in app.hints.muted))


class Prefix:
    def __init__(self, minimum=2):
        self.minimum = minimum
        self.ids = tuple(range(len(CATALOGUE)))
        self.length = 0

    def advance(self, char):
        n = self.length
        self.ids = tuple(i for i in self.ids if CATALOGUE[i][0][n:n + 1] == char)
        self.length = n + 1 if self.ids else 0

    @property
    def matches(self):
        if self.length < self.minimum:
            return ()
        return tuple(i for i in self.ids if len(CATALOGUE[i][0]) > self.length)


ROW = 28


def placement(width, height, x, y, h, count, selected):
    """Prefer below, flip above the prompt, then shrink to whole rows."""
    size = min(357, width - 8)
    above, below = y - 4, height - y - h - 4
    rows = min(count, 5, (max(above, below) - 8) // ROW)
    if rows < 1 or size < 128:
        return None
    block = rows * ROW + 8
    top = y + h + 4 if below >= block else y - block - 4
    first = max(0, min(selected - rows // 2, count - rows))
    return min(x, width - size - 4), top, size, rows, first


class Suggestions:
    """One editor, one private request FIFO. No poller or shell queries."""

    def __init__(self, pane):
        self.pane = pane
        self.path = pane.control_dir / 'suggest'
        os.mkfifo(self.path, 0o600)
        self.fd = os.open(self.path, os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW)
        self.muted = False
        self.visible = self.expanded = self.clean = False
        self.prefix = self.box = self.origin = self.badge_box = None
        self.index = 0
        pane.term.connect_after('draw', self.draw)
        pane.term.connect('focus-out-event', self.dismiss)
        pane.term.connect('selection-changed', self.dismiss)
        pane.term.connect('notify::input-enabled', self.dismiss)
        pane.term.connect('cursor-moved', self.moved)

    def close(self):
        self.reset()
        os.close(self.fd)
        self.fd = None
        try:
            self.path.unlink()
        except OSError:
            pass

    def reset(self, clean=False):
        if self.visible:
            self.pane.term.queue_draw()
        self.clean = clean
        self.visible = self.expanded = False
        self.prefix = self.origin = self.box = self.badge_box = None
        self.index = 0

    def dismiss(self, *_):
        if self.prefix:
            self.reset()
        return False

    def moved(self, term):
        if self.prefix:
            term.queue_draw()

    def active(self):
        from vp_fix import local_prompt

        p = self.pane
        return (self.fd is not None and not self.muted and allowed(p, local=True)
                and p.events.prompt and local_prompt(p) and not p.term.get_has_selection()
                and not (p.app.commands or p.app.search or p.app.manager or p.app.editor
                         or p.app.sessions or p.app.spaces or p.app.file_editor))

    def anchor(self):
        if not self.prefix or not self.prefix.matches or not self.active():
            return None
        t = self.pane.term
        adj = t.get_vadjustment()
        col, row = t.get_cursor_position()
        cols = t.get_column_count()
        start_col, start_row, start_cols = self.origin
        # An independently moved cursor, pending echo, scrollback or resize
        # must never qualify as a visible, current end-of-line suggestion.
        if (cols != start_cols or row != start_row or col != start_col + self.prefix.length
                or col >= cols or adj.get_value() != adj.get_upper() - adj.get_page_size()):
            return None
        pad = t.get_style_context().get_padding(t.get_state_flags())
        w, h = t.get_char_width(), t.get_char_height()
        return pad.left + col * w, pad.top + (row - int(adj.get_value())) * h, w, h

    @property
    def suffix(self):
        return CATALOGUE[self.prefix.matches[self.index]][0][self.prefix.length:]

    def fits(self, anchor):
        x, _, w, _ = anchor
        return x + w * len(self.suffix) <= self.pane.term.get_allocated_width()

    def shown(self):
        # A resize can precede the next draw. Keep the cursor anchor usable
        # for Ctrl+Space even when the entire inline suffix won't fit.
        anchor = self.visible and self.anchor()
        return bool(anchor and (self.expanded or self.fits(anchor)))

    def expand(self):
        if self.anchor():
            self.index = 0
            self.visible = False
            self.expanded = True
            self.pane.term.queue_draw()
        else:
            self.dismiss()

    def move(self, delta):
        self.index = (self.index + delta) % len(self.prefix.matches)
        self.pane.term.queue_draw()

    def badge(self):
        if not self.pane.app.hints.count or self.expanded or not self.visible:
            return None
        anchor = self.anchor()
        if anchor:
            x, y, w, h = anchor
            x += w * len(self.suffix) + 7
            if x + 46 <= self.pane.term.get_allocated_width() and h >= 14:
                return x, y, 46, h
        return None

    def hit(self, event):
        if self.badge_box and self.badge_box == self.badge():
            x, y, w, h = self.badge_box
            if x <= event.x < x + w and y <= event.y < y + h:
                return 'list'
        if self.visible and self.expanded and self.box and self.anchor():
            left, top, size, rows, first = self.box
            row = int((event.y - top - 4) // ROW)
            if left <= event.x < left + size and 0 <= row < rows:
                return first + row
        return None

    def key(self, event):
        from vp_gtk import Gdk, SHIFT

        # GDK/X11 can report is_modifier=0 even for a bare Control_L.
        # Do not discard the prefix on the first half of a shortcut.
        if event.is_modifier or event.keyval in (
                Gdk.KEY_Control_L, Gdk.KEY_Control_R, Gdk.KEY_Shift_L,
                Gdk.KEY_Shift_R, Gdk.KEY_Alt_L, Gdk.KEY_Alt_R):
            return False
        if not (self.clean or self.prefix) or not self.active():
            self.reset()
            return False
        key = event.keyval
        mods = event.state & ~(Gdk.ModifierType.LOCK_MASK | Gdk.ModifierType.MOD2_MASK)
        if not mods and self.shown():
            if key == Gdk.KEY_Escape:
                self.reset()
                return True
            if self.expanded and key in (Gdk.KEY_Up, Gdk.KEY_Down):
                self.move(1 if key == Gdk.KEY_Down else -1)
                return True
            if key == (Gdk.KEY_Tab if self.expanded else Gdk.KEY_Right):
                self.accept()
                return True
        if mods & ~SHIFT or not (32 <= key <= 126):
            self.reset()
            return False
        t = self.pane.term
        if self.clean:
            self.clean = False
            self.prefix = Prefix(self.pane.app.hints.minimum)
            self.origin = (*t.get_cursor_position(), t.get_column_count())
        self.prefix.advance(chr(key))
        self.visible = False
        self.index = 0
        if not self.prefix.ids:
            self.reset()
        t.queue_draw()
        return False

    def accept(self):
        if not self.shown():
            self.reset()
            return
        p = self.pane
        packet = f'{p.events.prompt} {self.prefix.matches[self.index]} {self.prefix.length}\n'.encode('ascii')
        self.reset()
        try:
            if not os.path.samestat(os.fstat(self.fd), os.stat(self.path, follow_symlinks=False)):
                return
            # At most one packet per edit. A missed activation is not a
            # retry: discard it before writing a fresh, prompt-bound request.
            try:
                os.read(self.fd, 4096)
            except BlockingIOError:
                pass
            self.send(packet)
        except (OSError, ValueError):
            pass

    def send(self, packet):
        from vp_fix import editor_fd
        fd = editor_fd(self.pane)
        if fd is not None and os.write(self.fd, packet) == len(packet):
            os.write(fd, b'\x1b' + _CSI.encode('ascii'))

    def draw(self, term, cr):
        self.badge_box = None
        if not self.prefix:
            return False
        anchor = self.anchor()
        self.visible = False
        if not anchor:
            return False
        import gi
        gi.require_version('PangoCairo', '1.0')
        from gi.repository import PangoCairo
        x, y, w, h = anchor
        layout = term.create_pango_layout('')
        layout.set_font_description(term.get_font())
        width = term.get_allocated_width()
        if self.expanded:
            matches = self.prefix.matches
            self.box = placement(width, term.get_allocated_height(), x, y, h, len(matches), self.index)
            if self.box:
                cr.save()
                try:
                    self.draw_list(cr, layout, PangoCairo, matches)
                    self.visible = True
                finally:
                    cr.restore()
                return False
            self.expanded = False
        if not self.fits(anchor):
            return False
        cr.save()
        try:
            cr.rectangle(x, y, width - x, h)
            cr.clip()
            cr.set_source_rgb(.59, .65, .74)
            for char in self.suffix:
                layout.set_text(char, -1)
                cw, ch = layout.get_pixel_size()
                cr.move_to(x + (w - cw) // 2, y + (h - ch) // 2)
                PangoCairo.show_layout(cr, layout)
                x += w
            self.visible = True
            self.badge_box = self.badge()
            if self.badge_box:
                from vp_gtk import Pango
                x, y, width, h = self.badge_box
                cr.set_source_rgb(.13, .22, .29)
                cr.rectangle(x, y, width, h)
                cr.fill()
                layout.set_font_description(Pango.FontDescription.from_string('Sans 9'))
                layout.set_text(f'{len(self.prefix.matches)} ⌄', -1)
                cw, ch = layout.get_pixel_size()
                cr.set_source_rgb(.66, .95, .86)
                cr.move_to(x + (width - cw) // 2, y + (h - ch) // 2)
                PangoCairo.show_layout(cr, layout)
        finally:
            cr.restore()
        return False

    def draw_list(self, cr, layout, renderer, matches):
        from vp_gtk import Pango

        left, top, size, rows, first = self.box
        height = rows * ROW + 8
        cr.translate(left, top)

        def rect(x, y, w, h, color):
            cr.set_source_rgb(*color)
            cr.rectangle(x, y, w, h)
            cr.fill()

        def text(value, x, room, font, align, color):
            layout.set_font_description(font)
            layout.set_width(room * Pango.SCALE)
            layout.set_alignment(align)
            layout.set_ellipsize(Pango.EllipsizeMode.END)
            layout.set_text(value, -1)
            cr.set_source_rgb(*color)
            cr.move_to(x, y + (ROW - layout.get_pixel_size()[1]) // 2)
            renderer.show_layout(cr, layout)

        rect(0, 0, size, height, (.27, .32, .42))
        rect(1, 1, size - 2, height - 2, (.10, .13, .19))
        mono = self.pane.term.get_font()
        small = Pango.FontDescription.from_string('Sans 9.5')
        for row in range(rows):
            i = row + first
            command, desc = CATALOGUE[matches[i]]
            y = 4 + row * ROW
            selected = i == self.index
            if selected:
                rect(4, y, size - 8, ROW, (.13, .27, .25))
            room = size - 32
            cmd_width = min(room * 2 // 3, max(room // 2, len(command) * self.pane.term.get_char_width() + 2))
            text(command, 11, cmd_width, mono, Pango.Alignment.LEFT,
                 (.69, 1, .87) if selected else (.88, .91, .95))
            text(desc, 19 + cmd_width, room - cmd_width, small, Pango.Alignment.RIGHT,
                 (.70, .91, .84) if selected else (.71, .76, .84))
        if rows < len(matches):
            track = rows * ROW
            thumb = max(10, track * rows // len(matches))
            rect(size - 5, 4 + (track - thumb) * first // (len(matches) - rows),
                 3, thumb, (.36, .44, .54))


class ZleSuggestions(Suggestions):
    """The ZLE widget watches the FIFO itself. Never send a key to the PTY."""

    def active(self):
        import select

        if not super().active():
            return False
        p = self.pane
        pty = p.term.get_pty()
        try:
            # Veto a foreground change or a queued line-finish even before
            # GLib dispatches it. Neither check can arm a prompt by itself.
            return bool(pty and os.tcgetpgrp(pty.get_fd()) == p.pid
                        and not select.select([p.event_fd], [], [], 0)[0])
        except (OSError, ValueError):
            return False

    def close(self):
        super().close()
        try:
            (self.pane.control_dir / '.zshenv').unlink()
        except OSError:
            pass

    def send(self, packet):
        if self.active():
            os.write(self.fd, packet)
