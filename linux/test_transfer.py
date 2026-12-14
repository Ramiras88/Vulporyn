"""Offline tests: no network or user SSH configuration."""
import io
import os
from pathlib import Path
import struct
import tempfile
import threading
import unittest
from unittest.mock import patch


class Transport(unittest.TestCase):
    def test_direct_alias(self):
        import transfer
        with tempfile.TemporaryDirectory() as home:
            config = Path(home) / 'config'
            config.write_text('Host dev\n HostName localhost\n User bob\n Port 2222\n'
                              ' IdentityFile "~/key file"\n HostKeyAlias dev-pin\n')
            cmd = transfer._command(['dev'], config)
            self.assertEqual(cmd[:3], ['/usr/bin/ssh', '-F', 'none'])
            self.assertEqual(cmd[-2:], ['bob@localhost', 'sftp'])
            for token in ('-s', '2222', 'StrictHostKeyChecking=yes', 'BatchMode=yes',
                          'HostKeyAlias=dev-pin', 'ProxyCommand=none'):
                self.assertIn(token, cmd)
            self.assertIn(os.path.expanduser('~/key file'), cmd)
            self.assertIn('3333', transfer._command(['-p', '3333', 'joe@dev'], config))
            for directive in ('ProxyJump gateway', 'ProxyCommand whatever', 'Match exec bad',
                              'LocalCommand bad', 'RemoteCommand bad'):
                config.write_text('Host dev\n ' + directive)
                with self.assertRaises(ValueError):
                    transfer._command(['dev'], config)
            config.write_text('')
            for args in (['-V'], ['-o', 'X', 'foo'], ['a;cmd'], ['-p', '0', 'foo']):
                with self.assertRaises(ValueError):
                    transfer._command(args, config)
