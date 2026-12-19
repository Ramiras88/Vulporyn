"""Read-only decorations for completed, visible VTE rows."""

import re

_CLOCK = r"[0-9]{2}:[0-9]{2}:[0-9]{2}(?:[.,][0-9]+)?(?:Z|[+-][0-9]{2}:?[0-9]{2})?"
_STAMP = rf"(?:[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}(?:[T ]{_CLOCK})?|{_CLOCK})"
_PREFIX = re.compile(
    rf" *(?:(?:{_STAMP}|\[{_STAMP}\]) +)?"
    r"(\[)?(DEBUG|INFO|WARNING|WARN|ERROR|FATAL)(?(1)\])(?=[ \t:]|$)"
)


def level(line):
    match = _PREFIX.match(line, 0, 97)
    if match and match.end() <= 96:
        return match.start(2), match[2]
    return None


_COLORS = {
    "DEBUG": "9caac0", "INFO": "80caff", "WARN": "ffcb72", "WARNING": "ffcb72",
    "ERROR": "ff8487", "FATAL": "e0a1ff",
}


def fullscreen(header, footer):
    return header.lstrip().startswith(("GNU nano", "┌<─")) or bool(
        re.match(r"^\s*F?1\D+F?2\D+F?3\D+", footer)
    )


def draw_logs(term, cr, app):
    if app.log_mode == "off" or term.get_has_selection() or not hasattr(term, "get_text_range_format"):
        return False
    cr.save()
    try:
        _draw(term, cr, app.log_mode)
    except (AttributeError, ImportError, RuntimeError, TypeError, ValueError, OverflowError):
        # Unsupported VTE/GTK combinations keep their native rendering.
        pass
    finally:
        cr.restore()
    return False


def _draw(term, cr, mode):
    from vp_gtk import Vte

    rows, cols = term.get_row_count(), term.get_column_count()
    w, h = term.get_char_width(), term.get_char_height()
    if not (0 < rows <= 160 and 0 < cols <= 512 and w > 0 and h > 0):
        return
    adj = term.get_vadjustment()
    top = int(adj.get_value())
    _, cursor = term.get_cursor_position()
    # In VTE 0.76 the alternate screen has absolute cursor coordinates
    # outside the normal adjustment. Never infer offsets on an unknown grid.
    if (top != adj.get_value() or adj.get_page_size() != rows
            or not adj.get_upper() - rows <= cursor < adj.get_upper()):
        return
    pad = term.get_style_context().get_padding(term.get_state_flags())
    x1, y1, x2, y2 = cr.clip_extents()
    if x1 >= pad.left + 96 * w:
        return
    layout = None
    visible = None
    for i in range(max(0, int((y1 - pad.top) // h)), min(rows, int((y2 - pad.top) // h) + 1)):
        row = top + i
        if row >= cursor:
            break
        # Markup exposes ANSI styles. Parse only the initial unstyled run;
        # never flatten a styled token into an apparently plain one.
        markup = term.get_text_range_format(Vte.Format.HTML, row, 0, row, min(cols, 97))[0]
        if not markup or not markup.startswith("<pre>") or not markup.endswith("</pre>"):
            continue
        hit = level(markup[5:-6])
        if not hit:
            continue
        start, token = hit
        if start + len(token) >= cols:
            continue
        # Alternate screens may start at a nonzero ring offset even with
        # adjustment == 0. Check the visible text independently before drawing.
        # Check the first nonempty physical row, before any soft wraps can
        # merge logical lines. A matching timestamp alone is not sufficient.
        if visible is None:
            text = term.get_text_format(Vte.Format.TEXT)
            visible = (text if isinstance(text, str) else text[0]).split("\n")
            if fullscreen(visible[0], next((s for s in reversed(visible) if s), "")):
                return
            if adj.get_upper() == rows:
                first = next((j for j, line in enumerate(visible) if line), rows)
                if first >= rows:
                    return
                anchor = term.get_text_range_format(Vte.Format.TEXT, first, 0, first, cols)[0]
                if not anchor or not visible[first].startswith(anchor):
                    return
        if not i and top:
            continue
        if i and term.get_text_range_format(Vte.Format.TEXT, row - 1, cols - 1, row - 1, cols)[0]:
            continue  # possible continuation of a wrapped line
        if layout is None:
            import gi
            gi.require_version("PangoCairo", "1.0")
            from gi.repository import PangoCairo
            layout = term.create_pango_layout("")
            layout.set_font_description(term.get_font())
        x, y = pad.left + start * w, pad.top + i * h
        color = tuple(c / 255 for c in bytes.fromhex(_COLORS[token]))
        cr.save()
        try:
            cr.rectangle(x, y, w * len(token), h)
            cr.clip()
            cr.set_source_rgb(16 / 255, 20 / 255, 33 / 255)
            cr.paint()
            if mode == "accent" and token in ("ERROR", "FATAL"):
                cr.set_source_rgba(*color, 0.19)
                cr.paint()
            cr.set_source_rgb(*color)
            for char in token:
                layout.set_text(char, -1)
                width, height = layout.get_pixel_size()
                cr.move_to(x + (w - width) // 2, y + (h - height) // 2)
                PangoCairo.show_layout(cr, layout)
                x += w
        finally:
            cr.restore()