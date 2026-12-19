"""Build and check a Windows Lite ZIP. No SSH payload, settings or profiles."""
import hashlib
from pathlib import Path
import sys
import tomllib
import zipfile
from check_windows import inspect

HERE = Path(__file__).resolve().parent


def package(exe, out):
    if exe.name.lower() != 'vulporyn.exe' or not exe.is_file() or exe.is_symlink():
        raise ValueError('Expected vulporyn.exe')
    inspect(exe)
    version = tomllib.loads((HERE / 'Cargo.toml').read_text('utf8'))['package']['version']
    files = {'vulporyn.exe': exe.read_bytes(), 'README.md': (HERE / 'README.md').read_bytes()}
    if not files['README.md'].startswith(f'# Vulporyn Lite {version} '.encode()):
        raise ValueError('Documentation does not match the Lite version')
    out.mkdir(exist_ok=False)
    archive = out / f'Vulporyn-{version}-win64-Lite.zip'
    with zipfile.ZipFile(archive, 'x', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name, data in files.items():
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    with zipfile.ZipFile(archive) as z:
        if z.testzip() or z.namelist() != list(files) or any(z.read(n) != d for n, d in files.items()):
            raise ValueError('Incorrect archive payload')
        z.extractall(out / 'Vulporyn')
    if (out / 'Vulporyn/vulporyn.exe').read_bytes() != files['vulporyn.exe']:
        raise ValueError('Executable changed on extraction')
    print(archive, archive.stat().st_size, hashlib.sha256(archive.read_bytes()).hexdigest())


if __name__ == '__main__':
    package(*map(Path, sys.argv[1:]))
