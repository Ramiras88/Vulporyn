import tempfile
import unittest
from pathlib import Path


class Logs(unittest.TestCase):
    def test_preference(self):
        import vp_core as core
        self.assertTrue(hasattr(core, 'log_mode'))
        with tempfile.TemporaryDirectory() as home:
            path = Path(home) / 'config' / 'profiles'
            self.assertEqual(core.log_mode(path), 'text')
            self.assertFalse(path.parent.exists())
            for mode in ('accent', 'off', 'text'):
                core.set_log_mode(path, mode)
                self.assertEqual(core.log_mode(path), mode)
            with self.assertRaises(ValueError):
                core.set_log_mode(path, 'unknown')
            self.assertFalse(path.exists())
            path.with_name('log-mode').write_bytes(b'x' * 40)
            self.assertEqual(core.log_mode(path), 'text')
            with self.assertRaises(ValueError):
                core.set_log_mode(path, 'accent')

    def test_fullscreen(self):
        import vp_logs
        self.assertTrue(hasattr(vp_logs, 'fullscreen'))
        for header, footer in [('  GNU nano 7.2', '^G Help'), ('┌<─ /tmp', ' 1Help 2Menu 3View'),
                               ('  1[ |||  20%]', 'F1Help F2Setup F3Search')]:
            self.assertTrue(vp_logs.fullscreen(header, footer))
        self.assertFalse(vp_logs.fullscreen('INFO nano', '$'))

    def test_prefix(self):
        import importlib.util
        self.assertIsNotNone(importlib.util.find_spec('vp_logs'))
        from vp_logs import level
        for token in 'DEBUG INFO WARN WARNING ERROR FATAL'.split():
            for prefix in ('', '  ', '14:20:10  ', '2026-12-19 ', '2026-12-19 12:00:00,123 ',
                           '2026-12-19T12:00:00.15+07:00 ', '[12:00:00] ', '2026-12-19T12:00:00Z '):
                self.assertEqual(level(prefix + token + ': событие'), (len(prefix), token))
                self.assertEqual(level(prefix + '[' + token + '] ok'), (len(prefix)+1, token))
        for line in ('user$ ERROR', 'echo INFO', 'grep WARN file', 'info', 'WARNINGS', 'ERROR=bad',
                     'ERROR]', '[INFO', 'DEBUG.py', 'INFO_2', 'ERROR/abc', ' x FATAL', ' ' * 128 + 'INFO'):
            self.assertIsNone(level(line), line)