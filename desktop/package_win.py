"""Offline win64 packaging. Input: release EXE, official ZIP, new output directory.

Download once, outside the build:
https://github.com/PowerShell/Win32-OpenSSH/releases/download/10.4.0.0p1-Preview/OpenSSH-Win64.zip
Check the upstream release digest and Microsoft Authenticode signatures before
updating the pins here and in ssh_client.h. No server, scripts, or user files.
"""
import hashlib
from pathlib import Path
import sys
import tomllib
import zipfile
from check_windows import inspect

HERE = Path(__file__).resolve().parent
ARCHIVE = 'b67ff8becd203502190ec42ac7787c24c2cd3325ed7700485fe7a1c83d2a7957'
FILES = ('ssh.exe', 'libcrypto.dll', 'LICENSE.txt', 'NOTICE.txt')


def package(exe, ssh, out):
    with ssh.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != ARCHIVE:
            raise ValueError('OpenSSH-Win64.zip: SHA-256 mismatch')
        stream.seek(0)
        with zipfile.ZipFile(stream) as z:
            files = {'OpenSSH/' + n: z.read('OpenSSH-Win64/' + n) for n in FILES}
    pins = (HERE / 'ssh_client.h').read_text('utf8')
    for name in FILES[:2]:
        if hashlib.sha256(files['OpenSSH/' + name]).hexdigest() not in pins:
            raise ValueError('client pin and payload disagree: ' + name)
    files['vulporyn.exe'] = exe.read_bytes()
    files['README.md'] = (HERE / 'README.md').read_bytes()
    version = tomllib.loads((HERE / 'Cargo.toml').read_text('utf8'))['package']['version']
    if version.encode() not in files['README.md'].splitlines()[0]:
        raise ValueError('stale documentation')
    out.mkdir(exist_ok=False)
    payload = out / 'Vulporyn'
    (payload/'OpenSSH').mkdir(parents=True)
    for name, data in files.items():
        path = payload/name
        path.write_bytes(data)
    # Inspect dependencies only after all sibling DLLs have been staged.
    for name in files:
        path = payload/name
        if path.suffix in ('.exe', '.dll'):
            inspect(path)
    archive = out / f'Vulporyn-{version}-win64.zip'
    with zipfile.ZipFile(archive, 'x', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name in sorted(files):
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, files[name], compresslevel=9)
    with zipfile.ZipFile(archive) as z:
        if z.testzip() or z.namelist() != sorted(files) or any(z.read(n) != b for n,b in files.items()):
            raise ValueError('archive integrity failed')
    print(archive, archive.stat().st_size, hashlib.sha256(archive.read_bytes()).hexdigest())


if __name__ == '__main__':
    package(*map(Path, sys.argv[1:]))
