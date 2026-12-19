"""Build with Python 3.11+ and Visual Studio 2022 Community (x64 C++ + SDK).

python -IB setup_win.py PAYLOAD NEW_SETUP.exe [--smoke]
The optional console build is only for local, headless extraction tests.
"""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile

FILES = ('vulporyn.exe', 'README.md', 'OpenSSH/ssh.exe', 'OpenSSH/libcrypto.dll',
         'OpenSSH/LICENSE.txt', 'OpenSSH/NOTICE.txt')



def validate(src):
    # Inspect the directory itself before enumerating its children; never descend
    # through a link/junction or read extra local state into the release.
    paths = [Path(name) for name in FILES]
    for subdir in (Path('.'), Path('OpenSSH')):
        directory = src / subdir
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f'Expected a plain directory: {directory}')
        expected = {p.name for p in paths if p.parent == subdir}
        if subdir == Path('.'):
            expected.add('OpenSSH')
        if set(os.listdir(directory)) != expected:
            raise ValueError(f'Missing or unexpected entries in {directory}; expected {sorted(expected)}')
    for path in paths:
        info = (src / path).lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f'Expected a plain file: {path}')


def resources(src, work):
    rc, table = [], []
    for number, name in enumerate(FILES, 101):
        data = (src / name).read_bytes()
        if not data:
            raise ValueError(f'Empty input: {name}')
        (work / f'{number}.bin').write_bytes(data)
        rc.append(f'{number} RCDATA "{number}.bin"\n')
        digest = ','.join(map(str, hashlib.sha256(data).digest()))
        win_name = name.replace('/', r'\\')
        table.append(f'{{{number}, L"{win_name}", {len(data)}, {{{digest}}}}},\n')
    (work / 'payload.rc').write_text(''.join(rc), encoding='ascii')
    (work / 'payload.inc').write_text(''.join(table), encoding='ascii')


def compile_setup(work, smoke):
    # No caller-supplied paths enter cmd.exe. All inputs have local ASCII names.
    shutil.copyfile(Path(__file__).with_suffix('.cpp'), work / 'setup.cpp')
    target = '/DVP_SETUP_SMOKE' if smoke else ''
    subsystem = 'CONSOLE' if smoke else 'WINDOWS'
    command = (r'call "%ProgramFiles%\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat" >nul'
               ' && rc /nologo payload.rc'
               f' && cl /nologo /std:c++17 /EHsc /O2 /MT /W4 /WX /utf-8 /guard:cf {target}'
               ' setup.cpp payload.res bcrypt.lib ntdll.lib user32.lib ole32.lib uuid.lib'
               f' /link /MACHINE:X64 /SUBSYSTEM:{subsystem} /INCREMENTAL:NO /GUARD:CF'
               ' /MANIFEST:EMBED /OUT:built.exe')
    env = os.environ.copy()
    installer = Path(os.environ['ProgramFiles(x86)']) / 'Microsoft Visual Studio/Installer'
    env['PATH'] = str(installer) + os.pathsep + env['PATH']
    for key in ('CL', '_CL_', 'LINK', '_LINK_'):
        env.pop(key, None)
    env.update(TEMP=str(work), TMP=str(work), TMPDIR=str(work), VSCMD_SKIP_SENDTELEMETRY='1')
    (work / 'build.cmd').write_text('@echo off\n' + command + '\nexit /b %errorlevel%\n', encoding='ascii')
    result = subprocess.run([os.environ['ComSpec'], '/d', '/c', r'.\build.cmd'], cwd=work,
                            env=env, stdin=subprocess.DEVNULL, capture_output=True,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise ValueError((result.stdout + result.stderr).decode('oem', errors='replace'))
    if result.stderr:
        print(result.stderr.decode('oem', errors='replace'))


def build(src, output, smoke):
    if os.name != 'nt':
        raise ValueError('Windows is required')
    validate(src)
    src = src.resolve(strict=True)
    parent = output.parent.resolve(strict=True)
    output = parent / output.name
    if output.suffix.lower() != '.exe' or ':' in output.name or os.path.lexists(output):
        raise ValueError('Expected a NEW .exe path')
    if parent.is_relative_to(src):
        raise ValueError('Build outside the payload directory')
    if smoke and (parent.parent.name != 'setup-test' or not parent.name.startswith('run-')
                  or not parent.drive.upper() in ('D:', 'F:')):
        raise ValueError('Test builds require a dedicated setup-test/run-* folder on D: or F:')
    with tempfile.TemporaryDirectory(prefix='vp-build-', dir=parent) as tmp:
        work = Path(tmp)
        if smoke:
            import json
            prefix = json.dumps(str(parent) + '\\', ensure_ascii=False)
            (work / 'smoke_root.inc').write_text(
                f'constexpr wchar_t prefix[] = L{prefix};\n', encoding='utf8')
        resources(src, work)
        compile_setup(work, smoke)
        # On Windows rename fails even if the destination appeared during the build.
        (work / 'built.exe').rename(output)
    print('SMOKE_BUILD_ONLY' if smoke else 'SETUP_BUILD_OK')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('payload', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--smoke', action='store_true')
    args = parser.parse_args()
    try:
        build(args.payload, args.output, args.smoke)
    except (OSError, ValueError) as error:
        parser.exit(1, f'setup_win: {error}\n')
