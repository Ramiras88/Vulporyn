"""X11 Direct Save used only to discover a local download directory."""

import os
import posixpath
import re
import sys
from contextlib import contextmanager
from ctypes import (CDLL, POINTER, byref, c_char_p, c_int, c_ulong, c_void_p, py_object,
                    pythonapi, string_at)
from functools import cache
from urllib.parse import unquote_to_bytes

XDS = "XdndDirectSave0"
_LIMIT = 16384


def destination(raw, probe):
    """One UTF-8 file URI, no authority, hidden separators or renamed leaf."""
    if (not raw.startswith(b"file:///") or len(raw) > _LIMIT
            or re.search(rb"[^!-~]|[?#]|%(?![\da-fA-F]{2})|%2[fF]", raw)):
        raise ValueError("Invalid direct save URI")
    path = unquote_to_bytes(raw[7:]).decode("utf-8")
    parts = path.split("/")[1:]
    if (parts[-1] != probe or len(parts) > 256 or not path.isprintable()
            or "\\" in path or ":" in path or any(p in ("", ".", "..") for p in parts)):
        raise ValueError("Ambiguous direct save path")
    return posixpath.dirname(path)


def local_mount(mount_id, lines):
    # GFile.is_native also accepts NFS, GVfs and other network-backed mounts.
    for line in lines:
        if line.startswith(str(mount_id).encode() + b" "):
            fields = line.partition(b" - ")[2].split()
            if fields and fields[0] in b"ext2 ext3 ext4 xfs btrfs f2fs zfs tmpfs ntfs3 exfat vfat".split():
                return
            break
    raise ValueError("Не удалось подтвердить локальную файловую систему")


@cache
def _darwin_binding():
    # Darwin sys/mount.h, 64-bit inode ABI. Never interpret a legacy statfs.
    import ctypes as ct

    class StatFS(ct.Structure):
        _fields_ = [('bsize', ct.c_uint32), ('iosize', ct.c_int32),
                    ('counts', ct.c_uint64 * 5), ('fsid', ct.c_int32 * 2),
                    ('owner', ct.c_uint32), ('type', ct.c_uint32),
                    ('flags', ct.c_uint32), ('subtype', ct.c_uint32),
                    ('name', ct.c_char * 16), ('mount_paths', ct.c_char * 2048),
                    ('reserved', ct.c_uint32 * 8)]

    lib = CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
    symbol = {'arm64': 'fstatfs', 'x86_64': 'fstatfs$INODE64'}.get(os.uname().machine)
    query = getattr(lib, symbol, None) if symbol else None
    if query is None:
        raise OSError('Нет сведений о точке монтирования')
    query.argtypes = [c_int, POINTER(StatFS)]
    query.restype = c_int
    return query, StatFS


def _darwin_statfs(fd):
    import ctypes as ct

    query, StatFS = _darwin_binding()
    info = StatFS()
    if query(fd, byref(info)) != 0:
        raise OSError(ct.get_errno(), 'Не удалось проверить файловую систему')
    return info.name, info.flags, tuple(info.fsid)


def darwin_mount(fd):
    kind, flags, fsid = _darwin_statfs(fd)
    if kind != b'apfs' or not flags & 0x1000 or not any(fsid):  # MNT_LOCAL
        raise ValueError('Не удалось подтвердить локальную файловую систему APFS')
    return fsid


@contextmanager
def darwin_directory(path):
    if not path.startswith('/') or path.startswith('//') or posixpath.normpath(path) != path:
        raise ValueError('Некорректный путь')
    fd = None
    try:
        for name in ('/', *filter(None, path.split('/'))):
            parent = fd
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            if parent is not None:
                os.close(parent)
            mount = darwin_mount(fd)
        yield fd, mount
    finally:
        if fd is not None:
            os.close(fd)


def mount_id(fd):
    if sys.platform == 'darwin':
        return darwin_mount(fd)
    with open(f"/proc/self/fdinfo/{fd}", "rb") as info:
        for line in info:
            if line.startswith(b"mnt_id:"):
                return int(line.partition(b":")[2])
    raise ValueError("Нет сведений о точке монтирования")


def directory(path):
    """Never resolve a symlink or descend through an unknown mount."""
    if sys.platform == 'darwin':
        with darwin_directory(path) as (fd, mount):
            if not os.access('.', os.W_OK | os.X_OK, dir_fd=fd):
                raise PermissionError('Нет прав на запись')
            info = os.fstat(fd)
            return path, mount, info.st_dev, info.st_ino
    if not path.startswith("/") or posixpath.normpath(path) != path or path.startswith("//"):
        raise ValueError("Некорректный путь")
    with open("/proc/self/mountinfo", "rb") as mounts:
        lines = mounts.readlines()
    fd = None
    try:
        for name in ("/", *filter(None, path.split("/"))):
            parent = fd
            fd = os.open(name, os.O_DIRECTORY | os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
            if parent is not None:
                os.close(parent)
            mount = mount_id(fd)
            local_mount(mount, lines)
        if not os.access(".", os.W_OK | os.X_OK, dir_fd=fd):
            raise PermissionError("Нет прав на запись")
        info = os.fstat(fd)
        return path, mount, info.st_dev, info.st_ino
    finally:
        if fd is not None:
            os.close(fd)


def check_directory(path, fd, pin):
    """Check the worker's actual fd, including merge targets below the root."""
    base, mount, device, inode = pin
    if path == base:
        info = os.fstat(fd)
        if (mount_id(fd), info.st_dev, info.st_ino) != (mount, device, inode):
            raise OSError("Папка назначения изменилась")
    elif path.startswith(base.rstrip("/") + "/"):
        if mount_id(fd) != mount:
            raise OSError("Вложенная точка монтирования")
    elif sys.platform == 'darwin':
        darwin_mount(fd)  # Ancestors can be on another local APFS volume.
    else:
        with open("/proc/self/mountinfo", "rb") as mounts:
            local_mount(mount_id(fd), mounts)


class DirectSave:
    """Use GTK's own X11 connection. No subprocess, file, URI list or fallback data."""

    def __init__(self):
        # GTK3's property-change function is not introspectable. Bind just the
        # property API and take the borrowed pointer only from our GdkWindow.
        lib = self.lib = CDLL("libgdk-3.so.0")
        lib.gdk_atom_intern.argtypes = [c_char_p, c_int]
        lib.gdk_atom_intern.restype = c_void_p
        lib.gdk_property_change.argtypes = [c_void_p, c_void_p, c_void_p, c_int, c_int,
                                            c_char_p, c_int]
        lib.gdk_property_change.restype = None
        lib.gdk_property_get.argtypes = [c_void_p, c_void_p, c_void_p, c_ulong, c_ulong,
                                        c_int, POINTER(c_void_p), POINTER(c_int),
                                        POINTER(c_int), POINTER(c_void_p)]
        lib.gdk_property_get.restype = c_int
        lib.gdk_property_delete.argtypes = [c_void_p, c_void_p]
        lib.gdk_property_delete.restype = None
        lib.g_free.argtypes = [c_void_p]
        lib.g_free.restype = None
        self.pointer = pythonapi.PyCapsule_GetPointer
        self.pointer.argtypes = [py_object, c_char_p]
        self.pointer.restype = c_void_p
        self.atom = lib.gdk_atom_intern(XDS.encode(), 0)
        self.text = lib.gdk_atom_intern(b"text/plain", 0)

    @classmethod
    def for_widget(cls, tree):
        try:
            if tree.get_display().__gtype__.name == "GdkX11Display":
                return cls()
        except (OSError, AttributeError):
            pass  # Manual download and in-process drag are always available.
        return None

    def begin(self, context):
        self.window = context.get_source_window()
        self.probe = "vulporyn-" + os.urandom(16).hex()
        self.ptr = self.pointer(self.window.__gpointer__, None)
        self.lib.gdk_property_change(self.ptr, self.atom, self.text, 8, 0,
                                     self.probe.encode(), len(self.probe))

    def read(self):
        atom, fmt, length, data = c_void_p(), c_int(), c_int(), c_void_p()
        try:
            ok = self.lib.gdk_property_get(self.ptr, self.atom, self.text, 0, _LIMIT + 4, 0,
                                           byref(atom), byref(fmt), byref(length), byref(data))
            if (not ok or atom.value != self.text or fmt.value != 8 or not data.value
                    or not 0 < length.value <= _LIMIT):
                raise ValueError("Invalid direct save property")
            return destination(string_at(data, length.value), self.probe)
        finally:
            if data.value:
                self.lib.g_free(data)

    def clear(self):
        self.lib.gdk_property_delete(self.ptr, self.atom)
        self.window = self.ptr = None
