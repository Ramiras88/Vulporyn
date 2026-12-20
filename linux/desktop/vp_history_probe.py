# Single fixed SSH exec request shared with the Windows build. No shell values
# or interactive input are interpolated. No home fallback and no history tail:
# a truncated command or heredoc can make its payload look like a new command.
PROBE = r"""/usr/bin/python3 -IBS -c '
import os, stat, sys
try:
    home = os.environ["HOME"]
    if not os.path.isabs(home) or os.path.realpath(home) != home:
        sys.exit(1)
    uid = os.geteuid()
    root = os.open(home, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    directory = os.fstat(root)
    if directory.st_uid != uid or directory.st_mode & 0o022:
        sys.exit(1)
    pin = os.open(".bash_history", os.O_PATH | os.O_NOFOLLOW, dir_fd=root)
    meta = os.fstat(pin)
    if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != uid or meta.st_nlink != 1
            or meta.st_mode & 0o022 or not 0 <= meta.st_size <= 65536):
        sys.exit(1)
    def stamp(s):
        return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    fd = os.open("/proc/self/fd/" + str(pin), os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb", buffering=0) as f:
        data = f.read(65537)
        if len(data) != meta.st_size or stamp(os.fstat(fd)) != stamp(meta):
            sys.exit(1)
    if stamp(os.stat(".bash_history", dir_fd=root, follow_symlinks=False)) != stamp(meta):
        sys.exit(1)
    sys.stdout.buffer.write(b"VPH1\n" + data)
    sys.stdout.buffer.flush()
except Exception:
    sys.exit(1)
'"""
