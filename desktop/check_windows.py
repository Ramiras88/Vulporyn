"""Audit the x64 PE files using the build host's MSVC dumpbin."""
from pathlib import Path
import os
import re
import shutil
import subprocess as sp
import sys


def inspect(path):
    tool = shutil.which('dumpbin.exe')
    if not tool:
        base = Path(os.environ['ProgramFiles']) / 'Microsoft Visual Studio/2022'
        tool = next(base.glob('*/VC/Tools/MSVC/*/bin/Hostx64/x64/dumpbin.exe'))
    text = sp.check_output([tool, '/headers', '/imports', path], creationflags=sp.CREATE_NO_WINDOW).decode('ascii', 'replace')
    if 'machine (x64)' not in text:
        raise ValueError(f'not an x64 PE: {path.name}')
    names = {m.lower() for m in re.findall(r'^\s*([\w.-]+\.dll)\s*$', text, re.M | re.I)}
    if not names or any(n.startswith(('msvcp1', 'vcruntime', 'concrt', 'vcomp')) for n in names):
        raise ValueError(f'{path.name}: missing import list or external VC runtime: {sorted(names)}')
    if 'libcrypto.dll' in names and not (path.parent / 'libcrypto.dll').is_file():
        raise ValueError('missing libcrypto.dll')
    print(path.name, 'x64; no separate Visual C++ Redistributable;', len(names), 'imports (DLLs)')


if __name__ == '__main__':
    for arg in sys.argv[1:]:
        inspect(Path(arg))
