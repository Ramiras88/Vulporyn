"""Native APFS acceptance. Run with python3 -IB macos/files_smoke.py."""

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch


def main():
    if sys.platform != 'darwin':
        raise SystemExit('Native macOS with local APFS required')
    # Use a physical path (macOS /var and /tmp are symlinks); never resolve a
    # user-selected path in order to make the security checks pass.
    with tempfile.TemporaryDirectory(dir=os.getcwd(), prefix='vp-files-') as home, \
            patch.dict(os.environ, HOME=home, TMPDIR=home):
        sys.path.insert(0, str(Path(__file__).absolute().parents[1] / 'linux' / 'desktop'))
        import vp_export
        import vp_import
        import vp_sftp

        check = unittest.TestCase()
        base = Path(home)
        folder = base / 'out'
        folder.mkdir()
        config = base / 'sample.conf'
        payload = b'Host sample\n User example\n HostName sample.invalid\n'
        config.write_bytes(payload)
        check.assertEqual(vp_import.read_config(config)[0].endpoint.host, 'sample.invalid')
        pin = vp_export.directory(str(folder))
        with vp_export.darwin_directory(str(folder)) as (fd, mount):
            check.assertEqual(vp_export._darwin_statfs(fd)[0], b'apfs')
            check.assertEqual(mount, pin[1])
            vp_export.check_directory(str(folder), fd, pin)

        def copy():
            # Same pinned destination, staging and publication as SFTP downloads.
            return vp_sftp.copy_files(None, home, [config.name], None, str(folder),
                                      threading.Event(), lambda n: None, local_pin=pin)

        check.assertEqual(copy(), 1)
        check.assertEqual(list(folder.iterdir()), [folder / config.name])
        check.assertEqual((folder / config.name).read_bytes(), payload)
        link = base / 'alias'
        link.symlink_to(folder, target_is_directory=True)
        leaf = base / 'leaf'
        leaf.symlink_to(config)
        fifo = base / 'fifo'
        os.mkfifo(fifo)
        for path in (link / config.name, leaf, fifo):
            with check.assertRaises(ValueError):
                vp_import.read_config(path)
        with check.assertRaises((ValueError, OSError)):
            vp_export.directory(str(link))
        folder.rename(base / 'previous')
        folder.mkdir()
        with check.assertRaises((ValueError, OSError)):
            copy()
        check.assertEqual(list(folder.iterdir()), [])
        check.assertEqual(config.read_bytes(), payload)
    print('VP_MACOS_FILES_PASS')


if __name__ == '__main__':
    main()
