"""Private AppImage runtime. No changes to the shell's library search paths."""
import ctypes
import os
import runpy
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
USR = HERE.parent.parent
LIB = USR / 'lib'
if Path(sys.prefix).resolve() != USR or not (sys.flags.isolated and sys.flags.no_site):
    raise SystemExit('Vulporyn: expected the private AppImage interpreter')
if not sys.argv[1:] and 'VULPORYN_PROD_LOGIN' not in os.environ:
    # Capture kernel-backed identity only in this interpreter, not in children.
    sys.path.insert(0, str(HERE))
    import vp_update_install
    vp_update_install.capture()
for key in ('APPDIR', 'APPIMAGE', 'ARGV0', 'OWD', 'APPIMAGE_EXTRACT_AND_RUN', 'TARGET_APPIMAGE'):
    os.environ.pop(key, None)

if sys.argv[1:] in ([], ['--check']):
    # Preload by absolute name only in this process. In particular, do not export
    # private ICU, GI or VTE versions to programs started in the new terminal.
    try:
        for lib in ('libcrypto.so.3', 'libssl.so.3',
                    'libgirepository-1.0.so.1', 'libicudata.so.74', 'libicuuc.so.74',
                    'libvte-2.91.so.0'):
            ctypes.CDLL(str(LIB / lib), mode=ctypes.RTLD_GLOBAL)
        repo = ctypes.CDLL(str(LIB / 'libgirepository-1.0.so.1'))
        repo.g_irepository_prepend_search_path.argtypes = [ctypes.c_char_p]
        repo.g_irepository_prepend_search_path.restype = None
        repo.g_irepository_prepend_search_path(os.fsencode(LIB / 'girepository-1.0'))
    except (OSError, ImportError) as error:
        message = 'Vulporyn: не удалось загрузить библиотеки. Нужен Linux x86_64 с GTK 3.\n' + str(error)
        if len(sys.argv) == 1 and os.path.isfile('/usr/bin/zenity'):
            import subprocess
            subprocess.run(['/usr/bin/zenity', '--error', '--no-markup', '--title=Vulporyn',
                            '--text', message], check=False)
        raise SystemExit(message)

runpy.run_path(str(HERE / 'vulporyn.py'), run_name='__main__')
