"""Local shell integration. No prompt scraping, command history or SSH config parsing."""

import os
import re
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from vp_core import Endpoint

SSH = "/usr/bin/ssh"
OPTIONS = [
    "-o",
    "ControlMaster=yes",
    "-o",
    "ControlPersist=no",
    "-o",
    "ForkAfterAuthentication=no",
    "-S",
]


class CommandEvents:
    """One read/execute/prompt cycle; measure in Bash, not GTK dispatch time."""

    def __init__(self):
        self.prompt = None
        self.partial = b""
        self.started = None
        self.editing = False

    def feed(self, data):
        lines = (self.partial + data).split(b"\n")
        self.partial = lines.pop()
        results = []
        for line in lines:
            ready = re.fullmatch(rb"R ([1-9][0-9]{6,17})", line)
            self.prompt = int(ready[1]) if ready else None
            self.editing = line == b"R" or ready is not None
            start, self.started = self.started, None
            event = re.fullmatch(rb"([SE]) (\d{1,12})[.,](\d{6})(?: (\d{1,3}))?", line)
            if not event:
                continue
            kind, seconds, micros, status = event.groups()
            stamp = int(seconds) * 1_000_000 + int(micros)
            if kind == b"S" and status is None:
                self.started = stamp
            elif kind == b"E" and start is not None and stamp - start >= 10_000_000:
                if status is not None and int(status) < 255:
                    results.append((stamp, int(status)))
        if self.partial:
            self.prompt = None
            self.editing = False
        if len(self.partial) > 40:
            self.started, self.partial = None, b"?"  # discard through the next newline
        return results


def command_hooks(directory):
    from vp_fix import binding

    # PS0 expands after a complete input, just before execution. Bash 5.1+
    # accepts separate prompt commands, so no eval or reparsing user hooks.
    # Open the FIFO read/write (Linux): even a disappearing reader can't
    # strand the shell in open(). No descriptor is left open across commands.
    return r'''if (( BASH_VERSINFO[0] > 5 || (BASH_VERSINFO[0] == 5 && BASH_VERSINFO[1] >= 1) )) &&
   shopt -q promptvars && [[ -n ${EPOCHREALTIME-} && $- != *a* &&
   ( ! -v PS0 || -z ${PS0@a} ) && ( ! -v PROMPT_COMMAND || ${PROMPT_COMMAND@a} != *[rAnx]* ) ]] &&
   ! type -t __vp_emit >/dev/null; then
    function __vp_emit {
        if [[ -p @fifo@ ]]; then
            builtin printf '%s\n' "$1" 2>/dev/null 1<>@fifo@ || :
        fi
    }
    PS0='$( __vp_emit "S ${EPOCHREALTIME-}" )'"${PS0-}"
    PROMPT_COMMAND=('__vp_emit "E ${EPOCHREALTIME-} $?"' "${PROMPT_COMMAND[@]}")
@binding@
fi
'''.replace("@binding@", binding(directory)).replace("@fifo@", shlex.quote(str(Path(directory) / "events")))


def zsh_settings(pane):
    """Install the optional editor channel only in the system login Zsh."""
    if (sys.platform != 'darwin' or pane.endpoint or pane.program != '/bin/zsh'
            or 'VULPORYN_ZDOTDIR' in os.environ):
        return []
    from vp_suggest import CATALOGUE, ZleSuggestions

    if not CATALOGUE:
        return []
    pane.start_events()
    if pane.event_fd is None:
        return []
    root = pane.control_dir
    settings = ['ZDOTDIR=' + str(root)]
    if 'ZDOTDIR' in os.environ:
        settings.append('VULPORYN_ZDOTDIR=' + os.environ['ZDOTDIR'])
    bootstrap = root / '.zshenv'
    created = False
    try:
        with bootstrap.open('x', encoding='utf8', newline='\n') as rc:
            created = True
            rc.write(zle_hooks(root, CATALOGUE))
        pane.suggest = ZleSuggestions(pane)
    except (OSError, ValueError):
        pane.stop_events()
        if created:
            try:
                bootstrap.unlink()
            except OSError:
                pass
        return []
    return settings


def zle_hooks(root, catalogue):
    # ZDOTDIR is redirected only for this bootstrap. Zsh itself continues
    # loading the usual login/interactive files, including changes to ZDOTDIR.
    # Define functions before user aliases, register after startup. Only fixed,
    # validated dictionary commands are embedded; never source a request.
    choices = '\n'.join(f"        {i}) cmd='{cmd}' ;;" for i, (cmd, _) in enumerate(catalogue))
    return r'''if (( ${+VULPORYN_ZDOTDIR} )); then
    export ZDOTDIR="$VULPORYN_ZDOTDIR"
    unset VULPORYN_ZDOTDIR
else
    unset ZDOTDIR
fi
function __vp_emit {
    local fd
    [[ -p @events@ ]] && sysopen -w -o cloexec,nonblock,nofollow -u fd @events@ || return 1
    syswrite -o "$fd" "$1"$'\n'
    local result=$?
    exec {fd}>&-
    return $result
}
function __vp_end {
    emulate -L zsh
    if [[ -n ${__vp_fd-} ]]; then
        zle -F "$__vp_fd" 2>/dev/null
        exec {__vp_fd}<&-
        unset __vp_fd
        __vp_emit X 2>/dev/null
    fi
    return 0
}
function __vp_begin {
    [[ ! -o xtrace && ! -o allexport && -o monitor && $ZSH_SUBSHELL == 0 &&
       $CONTEXT == start && -z $BUFFER &&
       -z ${__vp_fd-} && -p @requests@ ]] || return 0
    emulate -L zsh
    typeset -g __vp_fd
    sysopen -r -o cloexec,nonblock,nofollow -u __vp_fd @requests@ 2>/dev/null || return 0
    (( ++__vp_epoch ))
    zle -F -w "$__vp_fd" __vp_apply && __vp_emit "R $__vp_epoch" 2>/dev/null || __vp_end
    return 0
}
function __vp_apply {
    [[ ! -o xtrace && ! -o allexport ]] || { __vp_end; return 0; }
    emulate -L zsh
    local packet id cmd
    sysread -i "$__vp_fd" -s 64 packet 2>/dev/null || { __vp_end; return 0; }
    [[ $CONTEXT == start && $CURSOR == ${#BUFFER} && $CURSOR -ge 2 ]] || return 0
    id=${packet#* }
    id=${id%% *}
    case "$id" in
@choices@
        *) return 0 ;;
    esac
    [[ $packet == "$__vp_epoch $id $CURSOR"$'\n' && $CURSOR -lt ${#cmd} &&
       $BUFFER == "${cmd[1,CURSOR]}" ]] || return 0
    BUFFER=$cmd
    CURSOR=${#cmd}
    zle -R
}
function __vp_install {
    precmd_functions=(${precmd_functions:#__vp_install})
    [[ -o zle && ! -o xtrace && ! -o allexport && -t 0 && -t 1 ]] || return 0
    emulate -L zsh
    typeset -gi __vp_epoch=1000000
    autoload -Uz add-zle-hook-widget
    zmodload zsh/system && zle -N __vp_apply &&
        add-zle-hook-widget line-finish __vp_end && add-zle-hook-widget line-init __vp_begin
    return 0
}
if [[ -r ${ZDOTDIR-$HOME}/.zshenv ]]; then
    builtin source "${ZDOTDIR-$HOME}/.zshenv"
fi
precmd_functions+=(__vp_install)
'''.replace('@choices@', choices).replace('@events@', shlex.quote(str(root / 'events'))).replace(
        '@requests@', shlex.quote(str(root / 'suggest')))


def shell_args(program, directory, *, events=False):
    if sys.platform == 'darwin':
        return [program, '-l'] if Path(program).name in ('zsh', 'bash') else [program]
    manual = Path(SSH).is_file() and os.environ.get("VULPORYN_MANUAL_SSH") != "0"
    if Path(program).name != "bash" or not (manual or events):
        return [program]
    rc = Path(directory) / "bashrc"
    # Never export this function. Do not shadow aliases/functions or user ssh wrappers.
    helper = shlex.quote(str(Path(__file__).resolve()))
    fifo = shlex.quote(str(Path(directory) / 'events'))
    cancel = f'        if [[ -p {fifo} ]]; then builtin echo X 2>/dev/null 1<>{fifo} || :; fi\n'
    wrapper = (
        """if [[ $(type -t ssh) == file && $(type -P ssh) -ef /usr/bin/ssh ]]; then
    function ssh {
"""
        + (cancel if events else "")
        + """        if [[ -t 0 && -t 1 && $BASHPID == $$ && $(type -P ssh) -ef /usr/bin/ssh ]]; then
            local __vp_id __vp_rc=0
            builtin printf -v __vp_id '%04x%04x%04x%04x%04x%04x' "$RANDOM" "$RANDOM" "$RANDOM" "$RANDOM" "$RANDOM" "$RANDOM"
            """
        + shlex.quote(sys.executable)
        + " -ISB "
        + helper
        + " "
        + shlex.quote(str(directory))
        + """ "$__vp_id" "$@" || __vp_rc=$?
            if [[ $__vp_rc == 255 ]]; then
                : > """
        + shlex.quote(str(directory))
        + """/lost-"$__vp_id"
            fi
            return "$__vp_rc"
        else
            command ssh "$@"
        fi
    }
fi
"""
    )
    rc.write_text(
        "if [[ -r ~/.bashrc ]]; then source ~/.bashrc; fi\n"
        + (command_hooks(directory) if events else "")
        + (wrapper if manual else ""),
        encoding="utf-8",
    )
    return [program, "--rcfile", str(rc)]


def interactive(args):
    args = list(args)
    user = ""
    port = None
    while args and args[0].startswith("-"):
        flag = args.pop(0)
        if flag == "--":
            break
        if flag in ("-4", "-6", "-C", "-t", "-tt", "-v", "-vv", "-vvv", "-q"):
            continue
        if flag[:2] not in ("-p", "-l", "-i", "-F"):
            return None
        value = flag[2:] or (args.pop(0) if args else "")
        if not value:
            return None
        if flag[:2] == "-p":
            if port or not re.fullmatch("[0-9]{1,5}", value):
                return None
            port = value
        if flag[:2] == "-l":
            if user:
                return None
            user = value + "@"
    if len(args) != 1 or args[0].startswith("-"):
        return None
    target = user + args[0]
    if target.count(":") > 1 and "[" not in target:
        prefix, sep, addr = target.rpartition("@")
        target = prefix + sep + "[" + addr + "]"
    try:
        return Endpoint.parse(target + (":" + port if port else ""))
    except ValueError:
        return None


@dataclass(frozen=True)
class ManualTarget(Endpoint):
    # Only a validated interactive invocation, not the user's Bash command text.
    args: tuple

    def commands(self, socket):
        _, files = super().commands(socket)
        return [SSH, *OPTIONS, socket, *self.args], files


def retry_target(args):
    # Do not keep identity/config paths, arbitrary options, commands or scripts.
    if len(args) > 16 or any(a.startswith(("-i", "-F")) for a in args):
        return None
    target = interactive(args)
    if not target or target.host.startswith("-") or len(target.label) > 342:
        return None
    return ManualTarget(target.user, target.host, target.port, tuple(args))


def inspect_foreground(pid, fd, directory, *, retry=False):
    """Return (identity, endpoint); False means ambiguous, never default to local."""
    try:
        fg = os.tcgetpgrp(fd)
        if fg == pid:
            return None, None
        if fg <= 0:
            return False, None
        proc = Path("/proc") / str(fg)
        if not (proc / "exe").samefile(SSH):
            return False, None
        stat = (proc / "stat").read_text().rsplit(")", 1)[1].split()
        if int(stat[1]) != pid or int(stat[2]) != fg or int(stat[5]) != fg:
            return False, None
        with (proc / "cmdline").open("rb") as f:
            raw = f.read(16385)
        if len(raw) > 16384 or not raw.endswith(b"\0"):
            return False, None
        argv = os.fsdecode(raw[:-1]).split("\0")
        if argv[: 1 + len(OPTIONS)] != [SSH, *OPTIONS]:
            return False, None
        key = argv[1 + len(OPTIONS)]
        if not re.fullmatch(re.escape(str(directory)) + "/[0-9a-f]{24}", key):
            return False, None
        parse = retry_target if retry else interactive
        endpoint = parse(argv[2 + len(OPTIONS) :])
        if not endpoint or not Path(key).is_socket() or os.tcgetpgrp(fd) != fg:
            return False, None
        return key, endpoint
    except (OSError, ValueError, IndexError, UnicodeError):
        return False, None


if __name__ == "__main__":
    directory, token, *args = sys.argv[1:]
    if not re.fullmatch("[0-9a-f]{24}", token):
        raise SystemExit(2)
    if interactive(args) and os.isatty(0) and os.isatty(1) and os.tcgetpgrp(0) == os.getpid():
        key = os.path.join(directory, token)
        args = [*OPTIONS, key, *args]
    os.execv(SSH, [SSH, *args])
