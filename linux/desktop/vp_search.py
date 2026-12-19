"""Pure output search. No regex or global cache holding the user's query."""

from html import escape

from vp_logs import _COLORS, level

LEVELS = {
    '': (),
    'WARN+': ('WARN', 'WARNING', 'ERROR', 'FATAL'),
    'ERROR': ('ERROR', 'FATAL'),
    'INFO': ('INFO',),
    'DEBUG': ('DEBUG',),
}


def snapshot(text, chars, rows):
    text = text.rstrip('\n')
    clipped = len(text) > chars
    lines = text[-chars:].rsplit('\n', rows)
    if len(lines) > rows:
        clipped = True
        lines = lines[-rows:]
    for i, line in enumerate(lines):
        if len(line) > 2048:
            clipped = True
            lines[i] = line[:2047] + '…'
    return lines, clipped


def accepted(line, group):
    if not group:
        return True
    token = level(line)
    return token is not None and token[1] in LEVELS[group]


def spans(line, needle):
    # Case folding can expand a single character (e.g. ß → ss). Map only
    # whole character boundaries back to Python indices for highlighting.
    folded = line.casefold()
    offsets = None
    if len(line) != len(folded):
        offsets = {0: 0}
        pos = 0
        for i, char in enumerate(line, 1):
            pos += len(char.casefold())
            offsets[pos] = i
    start = 0
    while (a := folded.find(needle, start)) >= 0:
        b = a + len(needle)
        if offsets is None:
            yield a, b
        elif a in offsets and b in offsets:
            yield offsets[a], offsets[b]
        else:
            start = a + 1
            continue
        start = b


def matches(rows, query, group):
    hits = []
    needle = query.casefold()
    if needle or group:
        for pane, lines in rows.items():
            for i, line in enumerate(lines):
                if accepted(line, group):
                    for a, b in spans(line, needle) if needle else [(0, 0)]:
                        if len(hits) == 500:
                            return hits, True
                        hits.append((pane, i, a, b))
    return hits, False


def render(line, marks, target, width, colors=True):
    """Pango markup with trusted attributes only; keep the chosen match in view."""
    start = max(0, min(len(line) - width, (target or 0) - width // 3))
    stop = min(len(line), start + width)
    runs = [(a, b, ('foreground="#102528" background="#81edc8"' if a == target else
                    'foreground="#f9da94" background="#50432d"'))
            for a, b in marks if a < b and a < stop and b > start]
    token = level(line) if colors else None
    if token:
        pos, name = token
        end = pos + len(name)
        if pos < stop and end > start and not any(a < end and b > pos for a, b, _ in runs):
            runs.append((pos, end, f'foreground="#{_COLORS[name]}"'))
    out = ['…' if start else '']
    for a, b, attrs in sorted(runs):
        a, b = max(a, start), min(b, stop)
        out.append(escape(line[start:a]))
        out.append(f'<span {attrs}>{escape(line[a:b])}</span>')
        start = b
    out.append(escape(line[start:stop]))
    if stop < len(line):
        out.append('…')
    return ''.join(out)
