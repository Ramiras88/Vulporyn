"""Offline Linux packaging. Use an unprivileged user in a clean build image."""
import argparse
import hashlib
import os
import platform
import re
import subprocess as sp
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / 'desktop'
VERSION, = re.findall(r'^VERSION = "(\d+\.\d+\.\d+)"', (SRC/'vp_core.py').read_text('utf8'), re.M)
NAME = 'Vulporyn-' + VERSION
MODULES = ('vulporyn.py vp_core.py vp_drop.py vp_files.py vp_gtk.py vp_manual.py vp_manager.py '
           'vp_paths.py vp_sftp.py vp_shortcuts.py vp_workspaces.py vp_spaces_ui.py '
           'vp_sessions.py vp_sessions_ui.py vp_logs.py vp_search.py vp_search_ui.py '
           'vp_edit.py vp_edit_ui.py vp_diff.py vp_diff_ui.py vp_commands.py vp_commands_ui.py '
           'vp_monitor.py vp_monitor_probe.py vp_monitor_ui.py '
           'vp_history_probe.py vp_history.py vp_history_ui.py '
           'vp_portable.py vp_portable_ui.py vp_portable_crypto.py '
           'vp_updates.py vp_updates_ui.py vp_update_install.py vp_update_key.py '
           'vp_import.py vp_import_ui.py vp_tabby.py vp_fix.py vp_suggest.py suggestions.tsv vp_export.py vp_retry.py jade.css jade.png').split()
ENTRY = 'usr/share/applications/vulporyn.desktop'
ICON = 'usr/share/icons/hicolor/128x128/apps/vulporyn.png'
APP = 'usr/share/vulporyn'
EPOCH = '1700000000'


def put(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('xb') as f:
        f.write(data)
    path.chmod(mode)


def project(source, target, mode=0o644):
    if not source.is_file() or source.is_symlink():
        raise ValueError(f'Not a regular source: {source}')
    data = source.read_bytes()
    if source.suffix != '.png':
        data = data.replace(b'\r\n', b'\n')
        if b'\r' in data or b'\0' in data or b'D:/AI' in data:
            raise ValueError(source)
        if source.suffix == '.py' or source.name == 'vulporyn':
            compile(data, source.name, 'exec')
    put(target, data, mode)


def populate(root):
    for name in MODULES:
        project(SRC/name, root/APP/name)
    project(SRC/'README.md', root/'usr/share/doc/vulporyn/README.md')
    license_file = HERE.parents[1] / 'LICENSE'
    if license_file.is_symlink() or not license_file.is_file():
        raise ValueError('Missing project LICENSE')
    put(root/'usr/share/doc/vulporyn/LICENSE', license_file.read_bytes())
    project(SRC/'jade.png', root/ICON)
    project(HERE/'vulporyn.desktop', root/ENTRY)
    sp.run(['desktop-file-validate', root/ENTRY], check=True)
    (root/'usr/bin').mkdir(parents=True)


def deb(work):
    root = work/'deb'
    populate(root)
    project(SRC/'vulporyn', root/APP/'vulporyn', 0o755)
    (root/'usr/bin/vulporyn').symlink_to('../share/vulporyn/vulporyn')
    size = sum((p.stat().st_size + 1023)//1024 if p.is_file() else 1
               for p in (root/'usr').rglob('*'))
    control = f'''Package: vulporyn
Version: {VERSION}
Architecture: amd64
Section: utils
Priority: optional
Maintainer: Vulporyn Project <vulporyn@localhost.invalid>
Installed-Size: {size}
Depends: python3 (>= 3.9), python3-gi, python3-gi-cairo, gir1.2-gtk-3.0, gir1.2-vte-2.91, openssh-client, ca-certificates
Description: Local terminal with SSH and SFTP support
 Vulporyn Desktop opens a local shell with tabs, split panes and on-demand
 SSH connections. Transfer files between local and remote directories.
'''
    put(root/'DEBIAN/control', control.encode())
    target = work/(NAME+'-amd64.deb')
    sp.run(['dpkg-deb', '--root-owner-group', '-Zxz', '--build', root, target],
           check=True, env=dict(os.environ, SOURCE_DATE_EPOCH=EPOCH))
    return target


RUNTIME_SHA = '617aa77314d57c8b8e4fae9c3f0b35af7b30d5529cb69e98f64f92510ed98a46'
LICENSE_SHA = 'aa154fc9070614bbe7921f89db11efd1dba7a1f3a41685958110e2230f9c0ca1'
LIB = Path('/usr/lib/x86_64-linux-gnu')
TYPELIBS = ('Atk-1.0 GLib-2.0 GModule-2.0 GObject-2.0 Gdk-3.0 GdkPixbuf-2.0 Gio-2.0 '
            'Gtk-3.0 HarfBuzz-0.0 Pango-1.0 PangoCairo-1.0 Vte-2.91 cairo-1.0 '
            'freetype2-2.0 xlib-2.0 fontconfig-2.0').split()


def verified(path, digest):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f'SHA256 mismatch: {path.name}')
    return data


def private_runtime(root):
    # Enumerate package-owned files, never walk a user's site-packages or home.
    py = Path('/usr/lib/python3.12')
    dist = Path('/usr/lib/python3/dist-packages')
    packages = {'python3.12-minimal', 'libpython3.12-minimal', 'libpython3.12-stdlib',
                'python3-gi', 'python3-gi-cairo', 'python3-cairo'}
    listing = sp.check_output(['dpkg-query', '-L', *sorted(packages)], text=True)
    for path in sorted(set(map(Path, listing.splitlines()))):
        if not path.is_file() or path.is_symlink() or path.suffix not in ('.py', '.so'):
            continue
        if path.is_relative_to(py):
            rel = path.relative_to(py)
        elif path.is_relative_to(dist/'gi') or path.is_relative_to(dist/'cairo'):
            rel = path.relative_to(dist)
        else:
            continue
        if any(s in ('test', 'tests', 'ensurepip', 'idlelib', 'tkinter', 'venv')
               or s.startswith(('_test', '_ctypes_test', '_xxtest')) for s in rel.parts):
            continue
        put(root/'usr/lib/python3.12'/rel, path.read_bytes())
    put(root/'usr/bin/python3.12', Path('/usr/bin/python3.12').read_bytes(), 0o755)
    # Never fold the build host's local trust anchors into a redistributable image.
    packages.add('ca-certificates')
    certs = sp.check_output(['dpkg-query', '-L', 'ca-certificates'], text=True)
    roots = [p for p in sorted(map(Path, certs.splitlines()))
             if p.parent == Path('/usr/share/ca-certificates/mozilla') and p.suffix == '.crt']
    if not roots or any(p.is_symlink() for p in roots):
        raise ValueError('Missing package-owned CA roots')
    put(root/APP/'mozilla.pem', b'\n'.join(p.read_bytes() for p in roots))
    libs = ['libgirepository-1.0.so.1', 'libicuuc.so.74', 'libicudata.so.74', 'libvte-2.91.so.0',
            'libssl.so.3', 'libcrypto.so.3']
    files = [LIB/x for x in libs] + [LIB/'girepository-1.0'/(x+'.typelib') for x in TYPELIBS]
    owners = sp.check_output(['dpkg-query', '-S', *files], text=True)
    for line in owners.splitlines():
        packages.add(line.split(':', 1)[0])
    for path in files:
        put(root/'usr/lib'/path.relative_to(LIB), path.read_bytes())
    notices = root/'usr/share/doc/vulporyn/third-party'
    for package in sorted(packages):
        put(notices/package/'copyright', (Path('/usr/share/doc')/package/'copyright').read_bytes())
    for license_name in ('LGPL-2', 'LGPL-2.1', 'LGPL-3', 'GPL-2', 'GPL-3', 'Apache-2.0'):
        put(notices/license_name, (Path('/usr/share/common-licenses')/license_name).read_bytes())
    put(notices/'versions.txt', sp.check_output([
        'dpkg-query', '-W', '-f=${Package} ${Version} ${source:Package} ${source:Version}\\n',
        *sorted(packages)]))


def appimage(work, runtime):
    stub = verified(runtime, RUNTIME_SHA)
    license_text = verified(runtime.with_name('runtime.LICENSE'), LICENSE_SHA)
    root = work/'Vulporyn.AppDir'
    populate(root)
    put(root/'usr/share/doc/vulporyn/third-party/AppImage.LICENSE', license_text)
    project(HERE/'bootstrap.py', root/APP/'bootstrap.py')
    for name, target in [('vulporyn.desktop', ENTRY), ('vulporyn.png', ICON),
                         ('.DirIcon', 'vulporyn.png'), ('usr/bin/vulporyn', '../../AppRun')]:
        (root/name).symlink_to(target)
    sp.run(['cc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', '-fPIE', '-pie',
            '-Wl,-z,relro,-z,now', '-s', HERE/'apprun.c', '-o', root/'AppRun'], check=True)
    private_runtime(root)
    squash = work/'image.squashfs'
    sp.run(['mksquashfs', root, squash, '-noappend', '-all-root', '-no-xattrs', '-no-progress',
            '-no-exports', '-quiet', '-comp', 'zstd', '-processors', '2', '-mkfs-time', EPOCH,
            '-all-time', EPOCH], check=True, env={k: v for k, v in os.environ.items()
                                                  if k != 'SOURCE_DATE_EPOCH'})
    target = work/(NAME+'-x86_64.AppImage')
    put(target, stub + squash.read_bytes(), 0o755)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='new output directory')
    parser.add_argument('--runtime', type=Path, help='also build AppImage with pinned runtime')
    opts = parser.parse_args()
    if platform.system() != 'Linux' or platform.machine() != 'x86_64' or getattr(os, 'geteuid')() == 0:
        parser.error('use a regular user on x86_64 Linux')
    out = opts.output.absolute()
    if out.exists() or out.is_symlink():
        parser.error('output already exists')
    os.umask(0o022)
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        work = Path(temp)
        ready = work/'publish'
        ready.mkdir()
        packages = [deb(work)]
        if opts.runtime:
            packages.append(appimage(work, opts.runtime))
        for path in packages:
            path.rename(ready/path.name)
        ready.rename(out)
        for path in packages:
            print('SHA', path.name, hashlib.sha256((out/path.name).read_bytes()).hexdigest())


if __name__ == '__main__':
    main()
