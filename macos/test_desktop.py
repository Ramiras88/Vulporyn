"""Desktop dispatch without reading a login, starting a PTY or opening a display."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'linux/desktop'))


class Desktop(unittest.TestCase):
    def setUp(self):
        fake = Mock(CTRL=4, ALT=8, SHIFT=1)
        modules = patch.dict(sys.modules, vp_gtk=fake)
        modules.start()
        self.addCleanup(modules.stop)
        import vulporyn
        self.ui = vulporyn

    def test_graphical_entry(self):
        ui = self.ui
        with patch.object(sys, 'platform', 'darwin'), patch.object(sys, 'argv', ['Vulporyn']), \
                patch.object(ui, 'Desktop') as app, patch.object(ui, 'run_desktop') as run:
            ui.main()
            run.assert_called_once_with(app.return_value)

    def test_shell(self):
        with patch.dict(os.environ, {'SHELL': 'relative'}), patch('os.path.isabs', side_effect=lambda s: s.startswith('/')), \
                patch('os.path.isfile', return_value=True), patch('os.access', return_value=True):
            with patch.object(sys, 'platform', 'darwin'):
                self.assertEqual(self.ui.shell(), '/bin/zsh')
            with patch.object(sys, 'platform', 'linux'):
                self.assertEqual(self.ui.shell(), '/bin/bash')

    def test_mac_shortcuts(self):
        import vp_darwin
        for key, command in [('t', 'new'), ('ц', 'close_tab'), ('C', 'copy'), ('v', 'paste'), ('d', 'horizontal')]:
            self.assertEqual(vp_darwin.shortcut(key, False), command)
        self.assertEqual(vp_darwin.shortcut('D', True), 'vertical')
        self.assertIsNone(vp_darwin.shortcut('q', False))


if __name__ == '__main__':
    unittest.main()
