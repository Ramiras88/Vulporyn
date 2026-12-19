"""Private Readline binding for the local Bash prompt. Never receive its text."""

import os
import select
from pathlib import Path


# A private CSI, not the user's (remappable) GTK shortcut.
_CSI = '[99;53~'
_RU = 'ёйцукенгшщзхъфывапролджэячсмитьбю'
_US = "`qwertyuiop[]asdfghjkl;'zxcvbnm,."
_SHIFT = '~QWERTYUIOP{}ASDFGHJKL:"ZXCVBNM<>'


def prepare(term):
    # VTE 0.76 has no public alternate-screen flag. Before there is a PTY,
    # advance ONLY the empty alternate ring beyond the visible grid. Its
    # absolute row then falls outside the scrollbar range even on first use.
    # No terminal text is read, and nothing here can reach the child.
    term.feed(b'\x1b[?1049h' + b'\n' * 512 + b'\x1b[?1049l')


def request(pane):
    """Consume the shortcut even if Readline cannot be positively identified."""
    fd = editor_fd(pane)
    if fd is not None:
        try:
            os.write(fd, b'\x1b' + _CSI.encode('ascii'))
        except OSError:
            pass


def local_prompt(pane):
    """UI state only; no PTY or process inspection on ordinary keystrokes."""
    app, term, pid = pane.app, pane.term, pane.pid
    if (app.closed or app.ws.focus is not pane or not app.ws.page or app.ws.page.locked
            or not pane.live or pane.ended or not pid or pane.endpoint or pane.manual
            or pane.event_fd is None or not pane.events.editing or not term.has_focus()
            or not term.get_mapped() or not term.get_input_enabled()):
        return
    rows = term.get_row_count()
    adj = term.get_vadjustment()
    _, row = term.get_cursor_position()
    if (not 0 < rows <= 256 or adj.get_page_size() != rows
            or not adj.get_upper() - rows <= row < adj.get_upper()):
        return
    return True


def editor_fd(pane):
    """Positive Readline check only at an explicit edit request."""
    if not local_prompt(pane):
        return
    term, pid = pane.term, pane.pid
    pty = term.get_pty()
    if not pty:
        return
    import termios

    fd = pty.get_fd()
    proc = Path('/proc') / str(pid)
    try:
        if (os.tcgetpgrp(fd) != pid or not (proc / 'exe').samefile('/bin/bash')
                or not os.path.samestat(os.fstat(pane.event_fd),
                                        os.stat(pane.control_dir / 'events', follow_symlinks=False))):
            return
        flags = termios.tcgetattr(fd)[3]
        if flags & (termios.ICANON | termios.ECHO) or not flags & termios.ISIG:
            return
        # A foreground Bash can itself be busy or reading a password. Only
        # accept Readline's select wait, with no pending pre-exec event. Do
        # not queue a VTE write for a possibly different foreground reader.
        if ((proc / 'wchan').read_text() == 'do_select'
                and not select.select([pane.event_fd], [], [], 0)[0]
                and os.tcgetpgrp(fd) == pid):
            return fd
    except (OSError, ValueError, termios.error):
        return


def binding(directory=None):
    from vp_suggest import binding as suggestions

    setup, prompt = suggestions(directory) if directory else ('', '__vp_emit R')
    # Generate only fixed Bash substitutions. No external process, temporary
    # variable containing the line, dynamic subscript or re-parsing of input.
    edits = '\n'.join(
        f"    READLINE_LINE=${{READLINE_LINE//{src}/$'\\x{ord(dst):02x}'}}"
        for src, dst in zip(_RU + _RU.upper(), _US + _SHIFT)
    )
    return r'''if [[ $- == *i* && -t 0 && -t 1 && -t 2 &&
      ( ! -v PS2 || -z ${PS2@a} ) ]] &&
      ! type -t __vp_fix >/dev/null && ! type -t __vp_arm >/dev/null; then
function __vp_fix {
    [[ $- != *[ax]* && -v READLINE_LINE && ${#READLINE_LINE} -le 2048 &&
       $READLINE_LINE != *$'\n'* && $READLINE_LINE != *$'\r'* ]] || return 0
    # Each letter becomes one character. Bash handles Readline's byte offsets
    # when it restores the unchanged character index READLINE_POINT.
    local __vp_case=0
    if builtin shopt -q nocasematch; then __vp_case=1; builtin shopt -u nocasematch; fi
@edits@
    if (( __vp_case )); then builtin shopt -s nocasematch; fi
}
@setup@
function __vp_arm {
    if [[ $- != *[ax]* && -o emacs && $BASHPID == $$ &&
          ${PS0-} == *'__vp_emit "S ${EPOCHREALTIME-}"'* && ${PS2-} == *'__vp_emit X'* ]] &&
       builtin shopt -q promptvars && builtin bind -x '"\e@csi@":__vp_fix' 2>/dev/null; then
        @prompt@
    fi
}
    PS2+='$( __vp_emit X )'
    PROMPT_COMMAND+=(__vp_arm)
fi
'''.replace('@edits@', edits).replace('@csi@', _CSI).replace('@prompt@', prompt).replace('@setup@', setup)