"""GitHub-hosted macOS only: python3 -I -B -S macos/ssh_smoke.py

Exercise the managed master, monitor transport and SFTP, not a PTY or GTK.
The disposable runner UID is the only OS principal; no accounts are created.
"""

import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace


LOOPBACK = "127.0.0.1"
SSH = "/usr/bin/ssh"
SSHD = "/usr/sbin/sshd"
QUIET = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
phase = "runner admission"


def require(condition):
    if not condition:
        print('Fixture assertion at', sys._getframe(1).f_lineno, flush=True)
        raise AssertionError


def stop(child):
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=3)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=3)


def interrupt(signum, frame):
    raise InterruptedError


def configure(root, user):
    from vp_monitor_probe import PROBE

    for key in ("host", "client"):
        subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "",
                        "-C", "vp-fixture", "-f", str(root / key)],
                       check=True, timeout=10, **QUIET)
    (root / "authorized_keys").write_bytes(b'restrict,from="127.0.0.1" ' +
                                          (root / "client.pub").read_bytes())
    # Never evaluate SSH_ORIGINAL_COMMAND. macOS has no Linux procfs: check
    # the exact production request but answer with a fixed transport fixture.
    (root / 'gate').write_text(f'''set -eu
if [ "$SSH_ORIGINAL_COMMAND" = /usr/libexec/sftp-server ]; then
    exec /usr/libexec/sftp-server -l QUIET -d {root}/remote
fi
[ "$SSH_ORIGINAL_COMMAND" = {shlex.quote(PROBE)} ] || exit 1
printf M >> {root}/requests
while IFS= read -r line; do
    [ "$line" = 1 ] || exit 1
    printf R >> {root}/requests
    printf '%s\\n' 'VP1 100 - - - - - - - - -'
done
''', encoding='ascii')
    config = root / "sshd_config"
    config.write_text(f"""ListenAddress {LOOPBACK}
HostKey {root}/host
AuthorizedKeysFile {root}/authorized_keys
StrictModes yes
AllowUsers {user}
PermitRootLogin no
UsePAM no
AuthenticationMethods publickey
PubkeyAuthentication yes
PasswordAuthentication no
KbdInteractiveAuthentication no
DisableForwarding yes
PermitTTY no
PermitUserRC no
UseDNS no
LoginGraceTime 15
LogLevel QUIET
SetEnv HOME={root}/remote
Subsystem sftp /usr/libexec/sftp-server
ForceCommand /bin/sh {root}/gate
""", encoding="ascii")
    server = [SSHD, "-e", "-f", str(config)]
    subprocess.run(server + ["-t"], check=True, timeout=5, **QUIET)
    return server + ["-i"]


def exercise(files, root):
    global phase
    import vp_sftp as sftp

    cancel = threading.Event()
    name = "sample data.bin"
    data = b"Vulporyn\x00\xff\r\n" + bytes(range(256))
    source, remote, target = (root / sub for sub in ("source", "remote", "target"))
    (source / name).write_bytes(data)
    phase = "SFTP start directory"
    require(sftp.remote_home(files, cancel) == str(remote))
    phase = "SFTP upload"
    progress = []
    require(sftp.copy_files(None, source, [name], files, remote, cancel, progress.append) == 1)
    require(progress[-1] == len(data) and (remote / name).read_bytes() == data)
    phase = "SFTP listing"
    path, rows = sftp.entries(files, str(remote), cancel)
    require(path == str(remote) and rows == [(name, False, len(data))])
    phase = "SFTP download"
    progress.clear()
    require(sftp.copy_files(files, path, sftp.Selection(rows), None, target,
                            cancel, progress.append) == 1)
    require(progress[-1] == len(data) and (target / name).read_bytes() == data)


def monitor_session(root, client, control, profile, files):
    import vp_monitor as monitor

    pane = SimpleNamespace(endpoint=profile, remote=files, socket=control, pid=client.pid,
                           app=SimpleNamespace(closed=False, portable=False), live=True,
                           ended=False, established=True, catalog_saved=True, manual=None, mux=None, tmux=False)
    pane.monitor_session = monitor.register_darwin(pane)
    master = monitor.darwin_master(pane)
    require(master is not None and not (root / 'requests').exists())
    class CheckedCollector(monitor.Collector):
        def _darwin(self):
            try:
                super()._darwin()
            except (OSError, ValueError) as exc:
                tb = exc.__traceback__
                while tb.tb_next:
                    tb = tb.tb_next
                print('Monitor stage:', tb.tb_lineno, type(exc).__name__, getattr(exc, 'errno', None), flush=True)
                raise
    worker = CheckedCollector(master)
    # One TCP accept is enforced externally. Also count attempted connections
    # and subprocesses, including failed attempts, inside the worker.
    events = []

    def audit(event, args):
        if event in ('socket.connect', 'subprocess.Popen') and threading.current_thread() is worker:
            events.append(event == 'socket.connect' and args[0].family == socket.AF_UNIX
                          and os.fsdecode(args[1]) == control)

    sys.addaudithook(audit)
    require(worker.request(0))
    worker.start()
    try:
        for index in range(2):
            if index:
                require(worker.request(0))
            deadline = time.monotonic() + 7
            while (reply := worker.result()) is None:
                require(not worker.stop.is_set() and time.monotonic() < deadline)
                time.sleep(.025)
            require(reply == (0, monitor.parse(b'VP1 100 - - - - - - - - -\n')))
    finally:
        worker.close()
        worker.join(timeout=3)
    require(not worker.is_alive() and client.poll() is None and events == [True])
    require((root / 'requests').read_bytes() == b'MRR')
    return master


def reject_stale(root, master):
    from vp_monitor import Collector

    # A different listener at the same path must not even get a connection.
    with socket.socket(socket.AF_UNIX) as replacement:
        replacement.bind(master.route[0])
        replacement.listen(1)
        replacement.setblocking(False)
        worker = Collector(master)
        require(worker.request(0))
        worker.run()
        require(worker.stop.is_set() and worker.result() is None)
        try:
            conn, _ = replacement.accept()
        except BlockingIOError:
            pass
        else:
            conn.close()
            raise AssertionError
    os.unlink(master.route[0])
    require((root / 'requests').read_bytes() == b'MRR')


def smoke(root, user):
    global phase
    from vp_core import Endpoint, SSHProfile

    phase = "fixture keys and sshd configuration"
    server = configure(root, user)
    control = str(root / "mux")
    # macOS has a short sun_path; OpenSSH also appends a random suffix.
    require(len(os.fsencode(control)) < 88)
    with ExitStack() as children:
        # Accept exactly one TCP connection. Close the listener before auth;
        # sshd in inetd mode only receives that connected socket. Every later
        # SFTP channel must therefore use the same managed master.
        phase = "loopback connection"
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind((LOOPBACK, 0))
            port = listener.getsockname()[1]
            listener.listen(1)
            listener.settimeout(8)
            hosts = root / "known_hosts"
            hosts.write_bytes(f"[{LOOPBACK}]:{port} ".encode() + (root / "host.pub").read_bytes())
            endpoint = Endpoint.parse(f"{user}@{LOOPBACK}:{port}")
            profile = SSHProfile(endpoint, auth="key", key=str(root / "client"))
            master, files = profile.commands(control, batch=True)
            require(files == endpoint.commands(control, strict=True)[1])
            for argv in (master, files):
                require(argv[:3] == [SSH, "-F", "none"] and argv[argv.index("-S") + 1] == control)
            require("-M" in master and "StrictHostKeyChecking=yes" in master)
            require("ProxyCommand=/bin/false" in files and files[-1] == "sftp")
            # OpenSSH expands ~ from passwd, not HOME. Pin both trust paths;
            # replace the interactive PTY request with a transport-only master.
            trust = ["-o", f"UserKnownHostsFile={hosts}", "-o", "GlobalKnownHostsFile=none"]
            tty = master.index("-tt")
            master[tty:tty + 1] = ["-N", "-T", *trust]
            client = subprocess.Popen(master, **QUIET)
            children.callback(stop, client)
            conn, peer = listener.accept()
        with conn:
            require(peer[0] == LOOPBACK)
            daemon = subprocess.Popen(server, stdin=conn, stdout=conn, stderr=subprocess.DEVNULL)
            children.callback(stop, daemon)

        phase = "managed master authentication"
        mux = [SSH, "-F", "none", "-S", control, *trust, "-O"]
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            require(client.poll() is None and daemon.poll() is None)
            if Path(control).is_socket() and subprocess.run(
                    mux + ["check", LOOPBACK], timeout=3, **QUIET).returncode == 0:
                break
            time.sleep(0.05)
        else:
            raise TimeoutError
        phase = "registered monitor, one mux channel"
        require(listener.fileno() == -1)
        session = monitor_session(root, client, control, profile, files)
        exercise(files, root)
        phase = "managed master shutdown"
        subprocess.run(mux + ["exit", LOOPBACK], check=True, timeout=3, **QUIET)
        client.wait(timeout=5)
        daemon.wait(timeout=5)
        require(not os.path.lexists(control))
        phase = "stale monitor registration"
        reject_stale(root, session)


def main():
    global phase
    if not (sys.platform == "darwin" and os.getenv("GITHUB_ACTIONS") == "true"
            and os.getenv("RUNNER_OS") == "macOS" and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.getenv("GITHUB_RUN_ID", "").isdigit() and os.getuid() == os.geteuid() != 0):
        raise SystemExit("Requires an unprivileged GitHub-hosted macOS runner")
    import pwd

    user = pwd.getpwuid(os.getuid()).pw_name
    require(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", user))
    temp = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    require(re.fullmatch(r"/[a-zA-Z0-9_./-]+", str(temp)))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux" / "desktop"))
    sys.dont_write_bytecode = True
    os.umask(0o077)
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGALRM):
        signal.signal(sig, interrupt)
    phase = "fixture directories"
    with tempfile.TemporaryDirectory(prefix="vp-", dir=temp) as directory:
        root = Path(directory)
        for sub in ("home", "source", "remote", "target"):
            (root / sub).mkdir()
        os.environ.clear()
        os.environ.update(HOME=str(root / "home"), TMPDIR=directory,
                          PATH="/usr/bin:/bin:/usr/sbin:/sbin", LC_ALL="C", SSH_ASKPASS_REQUIRE="never")
        signal.alarm(75)
        try:
            smoke(root, user)
        finally:
            signal.alarm(0)
        phase = "fixture cleanup"
    require(not root.exists())


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Never include subprocess output, arguments, paths or environment.
        raise SystemExit(f"VP_MACOS_SSH_FAIL: {phase} ({type(error).__name__})") from None
    print("VP_MACOS_SSH_PASS: one TCP connection, monitor fixture, SFTP upload/list/download, stale rejected, cleanup")
