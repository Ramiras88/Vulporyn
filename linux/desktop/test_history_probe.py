"""Run the actual fixed command on Linux, only over temporary fixture files."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class Probe(unittest.TestCase):
    def test_isolated_constant(self):
        src = Path(__file__).with_name('vp_history_probe.py')
        self.assertTrue(src.is_file(), 'missing shared history reader')
        from vp_history_probe import PROBE
        self.assertTrue(PROBE.startswith("/usr/bin/python3 -IBS -c '"))
        self.assertEqual(PROBE.count("'"), 2)
        self.assertEqual(PROBE, src.read_text('utf8').split('"""')[1])
        compile(PROBE.split("'")[1], '<reader>', 'exec')

    @unittest.skipUnless(sys.platform == 'linux', 'POSIX descriptor and permissions')
    def test_fixed_read_or_refuse(self):
        from vp_history_probe import PROBE
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            path = home / '.bash_history'
            def check(data=None):
                result = subprocess.run(['/bin/sh', '-c', PROBE], cwd=home, env={'HOME':d},
                                        stdin=subprocess.DEVNULL, capture_output=True, timeout=3)
                self.assertEqual(result.returncode == 0, data is not None)
                self.assertEqual(result.stderr, b'')
                self.assertEqual(result.stdout, b'' if data is None else b'VPH1\n' + data)
            check()
            getattr(os, 'mkfifo')(path)
            check()
            path.unlink()
            path.mkdir()
            check()
            path.rmdir()
            body = b'touch SHOULD_NOT_EXIST\n' + b'a' * (65536 - len(b'touch SHOULD_NOT_EXIST\n'))
            path.write_bytes(body)
            path.chmod(0o600)
            check(body)
            self.assertFalse((home / 'SHOULD_NOT_EXIST').exists())
            path.write_bytes(body + b'x')
            check()
            path.write_bytes(b'')
            check(b'')
            path.chmod(0o666)
            check()
            path.chmod(0o600)
            other = path.rename(home/'other')
            path.symlink_to(other)
            check()
            path.unlink()
            os.link(other, path)
            check()
