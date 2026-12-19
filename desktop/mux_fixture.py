"""Loopback peer for the Windows UI. Validate the wire, never execute a shell."""
from contextlib import contextmanager
import re
import threading
from upload_fixture import fixture, asyncssh


@contextmanager
def mux_fixture():
    with fixture() as f:
        f.actions = []
        f.joined = threading.Event()
        f.mux_status = 0
        f.sessions = {0: 'build', 1: 'logs'}
        f.next_id = 2

        async def request(p):
            if p.command == 'sh -s' and not p.get_terminal_type():
                script = await p.stdin.read(65536)
                if "list-sessions -F '#{pid}|#{session_id}|" not in script or 'command -v tmux' not in script:
                    p.exit(126)
                    return
                create = re.search(r"new-session -d -P -F '[^']+' -s ([a-zA-Z0-9_-]+)", script)
                kill = re.search(r"kill-session -t \\?\$(\d+)", script)
                f.actions.append('create' if create else 'kill' if kill else 'list')
                if f.mux_status:
                    p.exit(f.mux_status)
                    return
                if create:
                    if create[1] in f.sessions.values():
                        p.exit(44)
                        return
                    i = f.next_id
                    f.next_id += 1
                    f.sessions[i] = create[1]
                    p.stdout.write(f'CHANGED43 147:${i}:1740288112\n')
                elif kill:
                    if '147/1740288112' not in script or f.sessions.pop(int(kill[1]), None) is None:
                        p.exit(45)
                        return
                    p.stdout.write('CHANGED43\n')
                p.stdout.write('VP43\n')
                for i, name in f.sessions.items():
                    p.stdout.write(f'147|${i}|1740288112|{int(i==1)}|{name}|/home/demo/app\n')
                p.stdout.write('END43\n')
                p.exit(0)
                return
            join = re.search(r'attach-session -t \\?\$(\d+)', p.command)
            if (not join or int(join[1]) not in f.sessions or '147/1740288112' not in p.command
                    or ' -d' in p.command or not p.get_terminal_type()):
                p.exit(126)
                return
            f.actions.append('join')
            f.joined.set()
            p.stdout.write('RETURNED43\r\n')
            try:
                while True:
                    try:
                        if not await p.stdin.read(4096):
                            break
                    except asyncssh.TerminalSizeChanged:
                        continue
            finally:
                f.joined.clear()

        f.mux_request = request
        yield f
