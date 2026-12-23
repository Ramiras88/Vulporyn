"""macOS-specific UI and process operations. No GI imports during startup."""
import ctypes as c
import os
import sys
from pathlib import Path


def shortcut(key, shift):
    key = key.lower().translate(str.maketrans('ецсмав', 'twcvfd'))
    if shift:
        return {'d': 'vertical'}.get(key)
    return {'t': 'new', 'w': 'close_tab', 'c': 'copy', 'v': 'paste',
            'f': 'search', 'd': 'horizontal'}.get(key)


def executable(pid):
    buf = c.create_string_buffer(4096)
    n = c.CDLL('/usr/lib/libproc.dylib').proc_pidpath(pid, buf, len(buf))
    if n <= 0:
        raise OSError('Unknown process')
    return os.fsdecode(buf.value)


def cwd(pid):
    # PROC_PIDVNODEPATHINFO returns two vnode_info_path records (cwd, root).
    # Avoid private struct offsets: ask lsof only for this process's cwd.
    import subprocess
    try:
        out = subprocess.check_output(['/usr/sbin/lsof', '-nP', '-a', '-p', str(pid),
                                       '-d', 'cwd', '-Fn0'], stderr=subprocess.DEVNULL,
                                      timeout=0.4, env={'PATH': '/usr/bin:/bin'})
    except subprocess.SubprocessError as exc:
        raise OSError('No cwd') from exc
    for field in out.split(b'\0'):
        if field.startswith(b'n/'):
            return os.fsdecode(field[1:])
    raise OSError('No cwd')


def setup():
    if getattr(sys, 'frozen', False):
        # Finder starts GUI apps in /. Never make that the initial shell cwd.
        if Path.cwd() == Path('/'):
            os.chdir(Path.home())
    os.environ.setdefault('LANG', 'en_US.UTF-8')
