"""Read an untrusted directory suggestion from this VTE only. Never replay text."""

import html
import re

_PROMPT = re.compile(r"[\w.-]{1,128}@[\w.-]{1,255}:([^#$]+)[#$] *")
_FRAME = re.compile(r"┌<─ (.+?) ─*\.\[\^\]>┐")
_HIGHLIGHT = re.compile(r'<span style="background-color:#[0-9a-fA-F]+">(.*?)</span>')


def _hint(value):
    if value in ("~", "/"):
        return value
    if not value.startswith(("/", "~/")) or not value.isprintable():
        return None
    if any(c in value for c in ("\\", ":", "…", "...", "┌", "┐", "─")):
        return None
    parts = value.split("/")[1:]
    if len(parts) > 64 or len(value.encode()) > 4096:
        return None
    if any(p in ("", ".", "..") or p.strip() != p or len(p.encode()) > 255 for p in parts):
        return None
    return value


def prompt(line):
    match = _PROMPT.fullmatch(line)
    return _hint(match[1]) if match else None


def _plain(markup):
    return html.unescape(re.sub(r"<[^>]*>", "", markup))


def mc_header(line, markup):
    # The active path has a separate background run. Never assume left/right
    # based on order, cursor position or the skin's actual RGB values.
    left = _FRAME.match(line)
    if not left:
        return None
    right = _FRAME.fullmatch(line, left.end())
    if not right:
        return None
    if left[1] == right[1]:
        return _hint(left[1])
    if _plain(markup) != line:
        return None
    active = []
    for run in _HIGHLIGHT.finditer(markup):
        content = _plain(run[1])
        for side in (left, right):
            if (
                content == f" {side[1]} "
                and len(_plain(markup[: run.start()])) == side.start(1) - 1
            ):
                active.append(side[1])
    return _hint(active[0]) if len(active) == 1 else None


def visible_hint(term):
    """Only a complete prompt or a framed MC screen. No history/command search."""
    from vp_gtk import Vte

    width, height = term.get_column_count(), term.get_row_count()
    if not 1 <= width <= 1024 or not 1 <= height <= 512:
        return None
    x, y = term.get_cursor_position()

    def row(i, markup=False):
        if i < 0:
            return ""
        if hasattr(term, "get_text_range_format"):
            fmt = Vte.Format.HTML if markup else Vte.Format.TEXT
            result = term.get_text_range_format(fmt, i, 0, i, width)
        elif not markup:
            result = term.get_text_range(i, 0, i, width - 1, None, None)
        else:
            return ""
        return (result if isinstance(result, str) else result[0]) or ""

    try:
        # MC's command line may itself look like a shell prompt. Its active
        # pane takes precedence. VTE's alternate screen uses absolute rows.
        if height >= 7 and re.match(r"^\s*1\D+\s*2\D+\s*3\D+", row(y + 1)):
            for i in (y - height + 3, y - height + 2):
                header = row(i)
                if header.startswith("┌<─ "):
                    return mc_header(header, row(i, True))
        line = row(y)
        if x and x < width and len(line.rstrip()) <= x:
            return prompt(line)
    except (AttributeError, TypeError, ValueError, RuntimeError, OverflowError):
        pass
    return None
