"""Real APFS + OpenSSL portable round trip on a disposable macOS runner."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


def main():
    if sys.platform != 'darwin' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        raise SystemExit('Requires a disposable macOS runner')
    import fcntl

    sys.path.insert(0, str(Path(__file__).absolute().parents[1] / 'linux' / 'desktop'))
    # The physical checkout path avoids the /var and /tmp aliases on macOS.
    with tempfile.TemporaryDirectory(dir=os.getcwd(), prefix='vp-portable-') as home, \
            patch.dict(os.environ, HOME=home, TMPDIR=home, XDG_CONFIG_HOME=home, ZDOTDIR=home):
        import vp_darwin
        import vp_export
        import vp_portable as store
        import vp_portable_crypto as crypto

        check = unittest.TestCase()
        base = Path(home)
        folder = base / 'Копия с пробелами'
        path = folder / store.FILENAME
        secret = os.urandom(24).hex()
        state = store.decode('VPD1\t1\t1\t2\t0\nH\tТест\tops@example.invalid\tQA\t2\t1\t2\tapi\n'.encode())
        with vp_export.darwin_directory(home) as (fd, mount):
            check.assertEqual(vp_export._darwin_statfs(fd)[0], b'apfs')
        store.create(folder, state, secret)
        check.assertEqual(crypto._evp()._name, vp_darwin.crypto_path())
        check.assertEqual(store._validate_folder(folder).mount, mount)
        check.assertEqual(path.stat().st_mode & 0o777, 0o600)
        check.assertTrue(store.protected(folder))
        original = path.read_bytes()
        check.assertTrue(original.startswith(b'VPE1'))
        for wrong in (None, os.urandom(24).hex()):
            with check.assertRaises(ValueError):
                store.attach(folder, wrong)
        with check.assertRaises(ValueError):
            store.create(folder, state, None)
        check.assertTrue(path.read_bytes() == original)
        path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        with check.assertRaises(ValueError):
            store.attach(folder, secret)
        path.write_bytes(original)

        first, stale = store.attach(folder, secret), store.attach(folder, secret)
        check.assertEqual(first.state, state)
        with vp_export.darwin_directory(str(folder)) as (fd, _):
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with check.assertRaises((ValueError, OSError)):
                first.change(log='off')
        first.keys().assign('new', 'F9')
        first.book().set_view('drawer')
        saved = path.read_bytes()
        check.assertTrue(saved.startswith(b'VPE1') and saved[4:32] != original[4:32])
        check.assertFalse(any(value in saved for value in (secret.encode(), b'example.invalid', b'VPD1')))
        with check.assertRaises(ValueError):
            stale.change(log='off')
        first.close()
        stale.close()
        reopened = store.attach(folder, secret)
        check.assertEqual(reopened.keys().lookup('F9'), 'new')
        check.assertEqual(reopened.book().view, 'drawer')
        check.assertEqual(list(folder.iterdir()), [path])

        alias = base / 'alias'
        alias.symlink_to(folder, target_is_directory=True)
        with check.assertRaises((ValueError, OSError)):
            store.attach(alias, secret)
        with check.assertRaises((ValueError, OSError)):
            store.create(alias / 'child', state, None)
        check.assertEqual(list(folder.iterdir()), [path])
        other = base / 'original'
        path.rename(other)
        for make in (lambda: os.mkfifo(path), lambda: os.link(other, path), lambda: path.symlink_to(other)):
            make()
            with check.assertRaises((ValueError, OSError)):
                store.protected(folder)
            with check.assertRaises((ValueError, OSError)):
                reopened.change(log='off')
            path.unlink()
        check.assertTrue(other.read_bytes() == saved)
        old = base / 'previous'
        folder.rename(old)
        folder.mkdir()
        with check.assertRaises((ValueError, OSError)):
            reopened.change(log='off')
        reopened.close()
        check.assertEqual(list(old.iterdir()), [])
        check.assertEqual(list(folder.iterdir()), [])
        store.create(folder, state, None, selected=store._validate_folder(folder))
        check.assertFalse(store.protected(folder))
        plain = store.attach(folder, None)
        check.assertEqual(plain.state, state)
        plain.close()
    print('VP_MACOS_PORTABLE_PASS: APFS, OpenSSL, encrypted edit/reopen, stale and link refusal')


if __name__ == '__main__':
    main()
