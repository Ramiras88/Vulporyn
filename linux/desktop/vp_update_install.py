"""One in-memory AppImage identity. No installer process or path from an offer."""
from contextlib import contextmanager, suppress
from dataclasses import dataclass
import os
from pathlib import Path
import stat
import sys

import vp_updates as updates

_KIND = 'x86_64.AppImage'
_RUNTIME = '617aa77314d57c8b8e4fae9c3f0b35af7b30d5529cb69e98f64f92510ed98a46'
_OFFSET = 944632
_running = None


@dataclass(frozen=True)
class _Image:
    path: Path
    parent: tuple
    identity: tuple


def _require(ok):
    if not ok:
        raise ValueError('AppImage')


def _pin(path):
    from vp_export import directory
    name = path.name
    if name != 'Vulporyn.AppImage':
        _require(name.startswith('Vulporyn-') and name.endswith('-' + _KIND)
                 and updates.version('v' + name[9:-len(_KIND)-1]))
    parent = directory(str(path.parent))
    uid = os.geteuid()
    _require(uid and uid == os.getuid() and os.getgid() == os.getegid())
    for folder in path.parents:
        st = folder.lstat()
        _require(stat.S_ISDIR(st.st_mode) and not st.st_mode & 0o022
                 and st.st_uid in (0, uid) and (folder != path.parent or st.st_uid == uid))
    st = path.lstat()
    _require(stat.S_ISREG(st.st_mode) and st.st_uid == uid and st.st_nlink == 1
             and st.st_mode & 0o500 == 0o500 and not st.st_mode & 0o7022
             and st.st_dev == parent[2] and 0 < st.st_size <= updates.MAX_SIZE)
    return _Image(path, parent, updates.identity(st))


def _mount_matches(row, number, root, name, uid):
    fields, _, source = row.partition(b' - ')
    fields, source = fields.split(), source.split()
    leaf = os.fsencode(name)
    return (len(fields) >= 6 and fields[0] == str(number).encode()
            and fields[3] == b'/' and fields[4] == os.fsencode(root)
            and b'ro' in fields[5].split(b',') and len(source) == 3
            and source[:2] == [b'fuse.' + leaf, leaf]
            and f'user_id={uid}'.encode() in source[2].split(b','))


def _mounted(root, name='Vulporyn.AppImage'):
    from vp_export import mount_id
    fd = os.open(root, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        number = mount_id(fd)
        with open('/proc/self/mountinfo', 'rb') as mounts:
            return any(_mount_matches(row, number, root, name, os.getuid()) for row in mounts)
    finally:
        os.close(fd)


def _runtime_image(root, path):
    # The pinned runtime daemonizes. Bind the read-only mount AND its inherited
    # lifetime pipe to the exact executable inode, not just APPIMAGE or a name.
    image = _pin(path)
    _require(_mounted(root, path.name) and Path('/proc/self/fd/1023').samefile(root))
    pipe = Path('/proc/self/fd/3')
    _require(stat.S_ISFIFO(pipe.stat().st_mode) and os.readlink(pipe).startswith('pipe:['))
    matches = 0
    for proc in Path('/proc').iterdir():
        if not proc.name.isdecimal():
            continue
        with suppress(OSError):
            if proc.stat().st_uid != os.getuid() or not (proc / 'exe').samefile(path):
                continue
            # Only inspect descriptors on this exact AppImage. Unrecognized
            # launchers or different descriptor layouts stay manual-only.
            if ((proc / 'fd/3').samefile(path) and (proc / 'fd/4').samefile(pipe)
                    and (proc / 'fd/5').samefile('/dev/fuse') and (proc / 'exe').samefile(path)):
                matches += 1
    _require(matches == 1 and _pin(path) == image)
    return image


def capture():
    """Called by the private bootstrap before stripping all runtime variables."""
    global _running
    _running = None
    try:
        here = Path(__file__).resolve().parent
        _require(sys.platform == 'linux' and updates.package(here) == _KIND)
        root = here.parents[2]
        _require(os.environ.get('APPDIR') == str(root) and root.name.startswith('.mount_')
                 and not os.environ.get('APPIMAGE_EXTRACT_AND_RUN') and not os.environ.get('TARGET_APPIMAGE')
                 and Path('/proc/self/exe').samefile(root / 'usr/bin/python3.12'))
        path = Path(os.environ.get('APPIMAGE', ''))
        _require(path.is_absolute() and str(path) == os.environ.get('APPIMAGE') and str(path).isprintable())
        _running = _runtime_image(root, path)
    except (ValueError, OSError, ImportError, AttributeError, IndexError):
        pass  # Unknown mount or runtime: keep manual download available.


def _type2(f):
    import hashlib
    f.seek(0)
    return hashlib.sha256(f.read(_OFFSET)).hexdigest() == _RUNTIME and f.read(4) == b'hsqs'


def _backup(image):
    from vp_core import VERSION
    return image.path.name + '.previous-' + VERSION


@contextmanager
def _file(path, expected):
    from vp_export import check_directory, directory
    parent = directory(str(path.parent))
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        check_directory(str(path.parent), fd, parent)
        st = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
        _require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and st.st_nlink == 1
                 and st.st_dev == parent[2] and updates.identity(st) == expected)
        with os.fdopen(os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), 'rb') as f:
            _require(updates.identity(os.fstat(f.fileno())) == expected)
            yield fd, f
    finally:
        os.close(fd)


def _offer(saved):
    from vp_core import VERSION
    item = saved.item
    updates.verify(item, saved.signature)
    _require(item.kind == _KIND and updates.version(item.tag) > updates.version('v' + VERSION)
             and saved.path.name == item.name and saved.identity[2] == item.size)


def eligible(saved):
    if not _running or not saved or not saved.signature:
        return False
    try:
        _offer(saved)
        _require(_pin(_running.path) == _running)
        with _file(_running.path, _running.identity) as (fd, old), _file(saved.path, saved.identity) as (_, src):
            _require(_type2(old) and _type2(src))
            try:
                os.stat(_backup(_running), dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                return True
    except (updates.UpdateError, OSError, ValueError, ImportError, AttributeError):
        pass
    return False


def _exchange(fd, first, second):
    # Never unlink the original to make room. Even a late arrival is retained.
    import ctypes as c
    rename = c.CDLL(None, use_errno=True).renameat2
    rename.argtypes = [c.c_int, c.c_char_p, c.c_int, c.c_char_p, c.c_uint]
    rename.restype = c.c_int
    if rename(fd, os.fsencode(first), fd, os.fsencode(second), 2):  # RENAME_EXCHANGE
        raise OSError(c.get_errno(), 'AppImage')


def _at(fd, name):
    return updates.identity(os.stat(name, dir_fd=fd, follow_symlinks=False))


def _digest(source, item, dest=None):
    import hashlib
    source.seek(0)
    digest = hashlib.sha256()
    count = 0
    while True:
        chunk = source.read(65536)
        if not chunk:
            break
        count += len(chunk)
        _require(count <= item.size)
        digest.update(chunk)
        if dest:
            dest.write(chunk)
    _require(count == item.size and digest.hexdigest() == item.digest)


def _confirm(fd, image, stage, fresh, saved):
    _require(_at(fd, stage) == _at(fd, _backup(image)) and _at(fd, stage)[:5] == image.identity[:5])
    _require(_at(fd, image.path.name)[:5] == updates.identity(os.fstat(fresh.fileno()))[:5])
    _digest(fresh, saved.item)
    os.fsync(fd)


def _commit(fd, image, old, src, saved):
    import fcntl
    fcntl.flock(old, fcntl.LOCK_EX | fcntl.LOCK_NB)
    stage = '.vulp-' + os.urandom(16).hex()
    target, backup = image.path.name, _backup(image)
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(stage, flags, 0o600, dir_fd=fd), 'w+b') as fresh:
        new_id = updates.identity(os.fstat(fresh.fileno()))[:2]
        cleanup = new_id
        linked_backup = False
        try:
            _digest(src, saved.item, fresh)
            fresh.flush()
            _require(_type2(fresh))
            os.fchmod(fresh.fileno(), image.identity[3] & 0o777)
            os.fsync(fresh.fileno())
            stamp = updates.identity(os.fstat(fresh.fileno()))
            _digest(fresh, saved.item)
            _offer(saved)
            _require(updates.identity(os.fstat(src.fileno())) == saved.identity
                     and updates.identity(saved.path.lstat()) == saved.identity)
            _require(_pin(image.path) == image and _at(fd, target) == image.identity)
            os.link(target, backup, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            linked_backup = True
            os.fsync(fd)
            # Linking updates ctime and nlink. Require both names to point to
            # the locked original and the copy to remain exactly as verified.
            linked = updates.identity(os.fstat(old.fileno()))
            _require(linked[:5] == image.identity[:5] and linked[-1] == 2
                     and _at(fd, backup) == linked and _at(fd, target) == linked
                     and _at(fd, stage) == stamp and stamp[-1] == 1)
            _exchange(fd, stage, target)
            try:
                _confirm(fd, image, stage, fresh, saved)
            except BaseException:
                # If either name changed at exchange, reverse the exchange
                # without deleting a late arrival. Only clean up our own inode.
                if _at(fd, target)[:2] == new_id or _at(fd, stage)[:2] == image.identity[:2]:
                    _exchange(fd, stage, target)
                    os.fsync(fd)
                raise
            cleanup = image.identity[:2]
        finally:
            # After an aborted swap remove only a redundant, still-linked
            # backup we created. Never remove the sole surviving old copy.
            if linked_backup and cleanup == new_id:
                with suppress(OSError):
                    if _at(fd, backup)[:2] == _at(fd, target)[:2] == image.identity[:2]:
                        os.unlink(backup, dir_fd=fd)
            with suppress(OSError):
                if _at(fd, stage)[:2] == cleanup:
                    os.unlink(stage, dir_fd=fd)


def apply(saved):
    """Only called after the normal GTK loop and successful window teardown."""
    if not eligible(saved):
        return False
    image = _running
    try:
        with _file(image.path, image.identity) as (fd, old), _file(saved.path, saved.identity) as (_, src):
            _commit(fd, image, old, src, saved)
        return True
    except (updates.UpdateError, OSError, ValueError, ImportError, AttributeError):
        return False