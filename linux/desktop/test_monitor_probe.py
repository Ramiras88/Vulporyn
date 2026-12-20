"""Exercise the shared remote command on fixture files, without an SSH client."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class Probe(unittest.TestCase):
    def run_probe(self, requests, net):
        self.assertIsNotNone(importlib.util.find_spec('vp_monitor_probe'), 'SSH measurement command absent')
        from vp_monitor_probe import PROBE
        with tempfile.TemporaryDirectory() as tmp:
            files = {'stat': 'cpu 10 5 10 40 10 10 10 5 7 3\ncpu0 0\ncpu1 0\n',
                     'uptime': '123.45 33.02\n',
                     'meminfo': 'MemTotal: 1024 kB\nMemFree: 180 kB\nMemAvailable: 480 kB\n',
                     'net/dev': net, 'df': 'header\n/dev/test disk 1000 500 430 54% /\n'}
            for name, value in files.items():
                path = Path(tmp, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                if value is not None:
                    path.write_bytes(value.encode('ascii'))
            command = PROBE.replace('/proc/', './').replace('df -Pk /', 'cat ./df')
            shell = shutil.which('sh') if os.name == 'nt' else '/bin/sh'
            if not shell:
                self.skipTest('requires a POSIX shell and awk')
            r = subprocess.run([shell, '-c', command], input=requests, cwd=tmp, timeout=6,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
            self.assertEqual(r.stderr, b'')
            return r.stdout

    def test_exactly_one_sample_per_request(self):
        net = (' lo: 900 0 0 0 0 0 0 0 800 0 0 0 0 0 0 0\n'
               ' eth0:14000000000 0 0 0 0 0 0 0 20 0 0 0 0 0 0 0\n'
               ' eth1: 12 0 0 0 0 0 0 0 30 0 0 0 0 0 0 0\n')
        expected = b'VP1 12345 100 50 2 1024 480 1000 500 14000000012 50\n'
        self.assertEqual(self.run_probe(b'1\n1\n', net), expected * 2)
        self.assertEqual(self.run_probe(b'', net), b'')

    def test_missing_net_and_invalid_request(self):
        self.assertEqual(self.run_probe(b'1\nnot-a-sample\n1\n', None),
                         b'VP1 12345 100 50 2 1024 480 1000 500 - -\n')


if __name__ == '__main__':
    unittest.main()
