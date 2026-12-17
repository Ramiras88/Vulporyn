"""Local Bash integration. No prompt scraping, command history or SSH config parsing."""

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


def shell_args(program, directory):
    if (
        Path(program).name != "bash"
        or not Path(SSH).is_file()
        or os.environ.get("VULPORYN_MANUAL_SSH") == "0"
    ):
        return [program]
    rc = Path(directory) / "bashrc"
    # Never export this function. Do not shadow aliases/functions or user ssh wrappers.
    helper = shlex.quote(str(Path(__file__).resolve()))
    rc.write_text(
        """if [[ -r ~/.bashrc ]]; then source ~/.bashrc; fi
if [[ $(type -t ssh) == file && $(type -P ssh) -ef /usr/bin/ssh ]]; then
    function ssh {
        if [[ -t 0 && -t 1 && $BASHPID == $$ && $(type -P ssh) -ef /usr/bin/ssh ]]; then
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
""",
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
