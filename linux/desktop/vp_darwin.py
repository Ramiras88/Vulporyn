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


def event_pipe(path):
    # Keep a writer open to prevent EOF between ZLE callbacks. Darwin may
    # report no readable bytes for a duplex FIFO even when read() succeeds.
    flags = os.O_NONBLOCK | os.O_NOFOLLOW
    reader = os.open(path, os.O_RDONLY | flags)
    try:
        writer = os.open(path, os.O_WRONLY | flags)
    except OSError:
        os.close(reader)
        raise
    return reader, writer


def crypto_path():
    """Never search PATH, cwd, or a development override in an installed app."""
    if getattr(sys, 'frozen', False):
        frameworks = Path(sys.executable).resolve(strict=True).parents[1] / 'Frameworks'
        lib = frameworks / 'libcrypto.3.dylib'
        if frameworks.is_symlink() or lib.is_symlink():
            raise OSError('Unexpected crypto library link')
    else:
        lib = Path(os.environ.get('VP_BUILD_CRYPTO', ''))
    if not lib.is_absolute() or lib.name != 'libcrypto.3.dylib' or not lib.is_file():
        raise OSError('Missing OpenSSL 3 runtime')
    return str(lib)


def quarantine(fd):
    """Mark a network download before writing; never clear existing metadata."""
    import time
    mark = c.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True).fsetxattr
    mark.argtypes = [c.c_int, c.c_char_p, c.c_void_p, c.c_size_t, c.c_uint32, c.c_int]
    mark.restype = c.c_int
    value = f'0081;{int(time.time()):08x};Vulporyn;'.encode('ascii')
    if mark(fd, b'com.apple.quarantine', value, len(value), 0, 0):
        raise OSError(c.get_errno(), 'Cannot mark the download')


def setup():
    if getattr(sys, 'frozen', False):
        # Finder starts GUI apps in /. Never make that the initial shell cwd.
        if Path.cwd() == Path('/'):
            os.chdir(Path.home())
    os.environ.setdefault('LANG', 'en_US.UTF-8')
