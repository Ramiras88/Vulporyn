"""Disposable /bin/zsh login and real ZLE/FIFO exchange. No graphical session."""
import os
import select
import signal
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'linux/desktop'))
import vp_manual
import vp_suggest


# Only these synthetic fixtures ever see input. Report predicates, not lines.
RC = r'''unset HISTFILE
SAVEHIST=0
bindkey -e
function git { __vp_emit EXECUTED; }
function fixture_probe {
    if [[ $BUFFER == 'git s' && $CURSOR == 5 ]]; then
        __vp_emit PREFIX
    elif [[ $BUFFER == 'git status' && $CURSOR == 10 ]]; then
        __vp_emit INSERTED
    elif [[ $BUFFER == 'git S' && $CURSOR == 5 ]]; then
        __vp_emit UNCHANGED
    elif [[ $BUFFER == 'git s' && $CURSOR == 4 ]]; then
        __vp_emit MIDDLE
    else
        __vp_emit FAIL
    fi
}
zle -N fixture_probe
bindkey '^]' fixture_probe
function fixture_state {
    local flag
    for flag in monitor zle xtrace allexport; do
        [[ -o $flag ]] && print -r -- "VP_OPT_$flag" >&2
    done
    (( ${+__vp_epoch} )) && print VP_EPOCH >&2
    [[ -n ${__vp_fd-} ]] && print VP_FD >&2
    zle -l | grep -q '^zle-line-init$' && print VP_INIT >&2
    zmodload -e zsh/system && print VP_SYSTEM >&2
    return 0
}
precmd_functions+=(fixture_state)
functions[fixture_emit]=$functions[__vp_emit]
function __vp_emit {
    print VP_EMIT >> "$HOME/trace"
    fixture_emit "$@"
    local rc=$?
    print "VP_SENT_$rc" >> "$HOME/trace"
    return $rc
}
functions[fixture_start]=$functions[__vp_begin]
function __vp_begin {
    print VP_BEGIN >> "$HOME/trace"
    fixture_start
    [[ -n ${__vp_fd-} ]] && print VP_ARMED >> "$HOME/trace"
    return 0
}
if [[ $ZDOTDIR == "$HOME/config" && $fixture_env == 1 && -o login && -z ${VULPORYN_ZDOTDIR+x} ]]; then
    print -r -- LOGIN > "$FIXTURE_EVENTS"
fi
'''


def run(home):
    import pty

    config, root = home / 'config', home / "pane '1"
    config.mkdir(mode=0o700)
    root.mkdir(mode=0o700)
    files = {config / '.zshenv': 'fixture_env=1\n', config / '.zshrc': RC}
    for path, data in files.items():
        path.write_text(data, 'utf8')
    env = dict(HOME=str(home), ZDOTDIR=str(config), PATH='/usr/bin:/bin', FIXTURE_EVENTS=str(root / 'events'),
               TERM='xterm-256color', LC_ALL='C')
    events = root / 'events'
    os.mkfifo(events, 0o600)
    import vp_darwin
    fd, keeper = vp_darwin.event_pipe(events)
    pane = SimpleNamespace(control_dir=root, program='/bin/zsh', endpoint=None,
                           term=Mock(), event_fd=fd, events=vp_manual.CommandEvents(),
                           start_events=lambda: None, stop_events=lambda: None, suggest=None)
    child = None
    try:
        with patch.dict(os.environ, env, clear=True):
            settings = vp_manual.zsh_settings(pane)
        assert settings and pane.suggest
        env.update(item.split('=', 1) for item in settings)
        args = vp_manual.shell_args(pane.program, root, events=True)
        child, master = pty.fork()
        if not child:
            try:
                os.chdir(home)
                os.execve(args[0], args, env)
            finally:
                os._exit(127)
        pane.pid = child
        pane.term.get_pty.return_value.get_fd.return_value = master
        try:
            exercise(pane, master)
        except AssertionError:
            # Only fixed markers, never raw terminal contents or input.
            import re
            data = bytearray()
            while len(data) < 32768 and select.select([master], [], [], .1)[0]:
                try:
                    block = os.read(master, 2048)
                except OSError:
                    break
                if not block:
                    break
                data.extend(block)
            markers = re.findall(rb'VP_(?:OPT_(?:monitor|zle|xtrace|allexport)|EPOCH|FD|INIT|SYSTEM)|'
                                 rb'parse error|command not found|bad file descriptor|no such file|'
                                 rb'unsupported option|not found|bad option|read-only variable|'
                                 rb'__vp_[a-z]+:[0-9]+|can.t load module|function definition file not found', data)
            print('ZLE markers:', markers[:25], flush=True)
            if (home / 'trace').exists():
                print('ZLE calls:', re.findall(rb'VP_(?:EMIT|SENT_\d+|BEGIN|ARMED)',
                                                (home / 'trace').read_bytes())[:24], flush=True)
            try:
                print('Queued event bytes:', len(os.read(fd, 512)), flush=True)
            except BlockingIOError:
                print('No pending event', flush=True)
            raise
        os.write(master, b'exit 0\r')
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            done, status = os.waitpid(child, os.WNOHANG)
            if done:
                child = None
                assert status == 0
                break
            time.sleep(.02)
        assert child is None, 'login did not exit'
        assert all(path.read_text('utf8') == data for path, data in files.items())
    finally:
        if child:
            try:
                os.kill(child, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.waitpid(child, 0)
        if 'master' in locals():
            os.close(master)
        if pane.suggest:
            pane.suggest.close()
        os.close(keeper)
        os.close(fd)
        events.unlink()
    assert not list(root.iterdir())


def exercise(pane, master):
    fd, s = pane.event_fd, pane.suggest
    index = next(i for i, row in enumerate(vp_suggest.CATALOGUE) if row[0] == 'git status')

    def expect(label):
        line = bytearray()
        deadline = time.monotonic() + 5
        while len(line) < 64 and time.monotonic() < deadline:
            if select.select([fd], [], [], .1)[0]:
                line.extend(os.read(fd, 1))
                if line.endswith(b'\n'):
                    if label == 'READY':
                        pane.events.feed(bytes(line))
                        assert pane.events.prompt, 'no primary ZLE epoch'
                        return pane.events.prompt
                    assert line == label.encode() + b'\n', 'unexpected event awaiting ' + label
                    return
        raise AssertionError(f'timeout awaiting {label}, received {len(line)} bytes')

    def consumed():
        import fcntl
        import struct
        import termios
        deadline = time.monotonic() + 3
        while struct.unpack('i', fcntl.ioctl(s.fd, termios.FIONREAD, bytes(4)))[0]:
            assert time.monotonic() < deadline, 'ZLE did not consume the request'
            time.sleep(.01)

    def probe(label, keys=b''):
        os.write(master, keys + b'\x1d')
        expect(label)

    expect('LOGIN')
    epoch = expect('READY')
    probe('PREFIX', b'git s')
    # Synthetic UI visibility only. The real foreground and FIFO gates run.
    s.prefix = vp_suggest.Prefix()
    for char in 'git s':
        s.prefix.advance(char)
    with patch.object(s, 'shown', return_value=True), patch.object(vp_suggest.Suggestions, 'active', return_value=True):
        assert s.active(), 'foreground mismatch'
        s.accept()
    consumed()
    probe('INSERTED')  # No Return and no command dispatch.
    os.write(master, b'\x15\r')
    expect('X')
    next_epoch = expect('READY')
    assert next_epoch != epoch
    probe('PREFIX', b'git s')
    for stamp, label, keys in [(epoch, 'PREFIX', b''), (next_epoch, 'MIDDLE', b'\x02'),
                               (next_epoch, 'UNCHANGED', b'\x05\x7fS')]:
        if keys:
            probe(label, keys)
        os.write(s.fd, f'{stamp} {index} 5\n'.encode())
        consumed()
        probe(label)
    # An ordinary foreground builtin is not a ZLE prompt. No request should
    # reach that reader or be replayed as a completion at the next prompt.
    os.write(master, b'\x15__vp_emit WAIT; read -rs -k 1 ch; [[ $ch == y ]] && __vp_emit FRESH\r')
    expect('X')
    expect('WAIT')
    os.write(s.fd, f'{next_epoch} {index} 5\n'.encode())
    os.write(master, b'y')
    expect('FRESH')
    expect('READY')
    consumed()
    probe('PREFIX', b'git s')
    os.write(master, b'\x15')


if __name__ == '__main__':
    if sys.platform != 'darwin':
        raise SystemExit('Requires a disposable macOS runner with /bin/zsh')
    with tempfile.TemporaryDirectory(prefix='vp-zle-') as tmp:
        run(Path(tmp).resolve())
    print('VP_MAC_ZSH_PASS: isolated login, insert only, stale/mid-line rejection and teardown')
