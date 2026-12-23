"""Linux Desktop monitor: no host credentials, GTK or network required."""
import os
import unittest
from unittest.mock import Mock, patch


FIRST = b'VP1 1000 200 50 4 800 300 5000 400 9000 12000\n'
NEXT = b'VP1 1250 300 75 4 800 300 5000 400 10500 15000\n'


class Metrics(unittest.TestCase):
    def test_remote_elapsed_and_real_baselines(self):
        from vp_monitor import History, parse
        history = History()
        first = history.add(parse(FIRST), 20)
        self.assertEqual((first.cpu, first.rx, first.tx), (None, None, None))
        point = history.add(parse(NEXT), 25)
        self.assertEqual((point.cpu, point.rx, point.tx), (75, 600, 1200))
        self.assertEqual(point.memory, (500, 800, 300))
        self.assertEqual(point.disk, (400, 5000, 4600))
        self.assertEqual((point.uptime, point.cores), (12, 4))

    def test_strict_bounded_framing(self):
        from vp_monitor import parse
        for bad in (FIRST[:-1], FIRST + b'\n', FIRST * 2, b'X' + FIRST,
                    FIRST.replace(b' ', b'  ', 1), FIRST.replace(b'4 ', b''),
                    *(FIRST.replace(b'1000', x) for x in (b'-1', b'+1', b'\xff', b'1.0',
                                                          b'9' * 1024, b'18446744073709551616'))):
            with self.assertRaises(ValueError):
                parse(bad)

    def test_gaps_and_independent_resets(self):
        from vp_monitor import History, parse
        h = History()
        first, next_ = parse(FIRST), parse(NEXT)
        h.add(first, 0)
        p = h.add(next_._replace(rx=1, idle=10, used=9999, available=9999), 5)
        self.assertEqual((p.cpu, p.rx, p.tx, p.memory, p.disk), (None, None, 1200, None, None))
        p = h.add(parse(b'VP1 - - - - - - - - - -\n'), 10)
        self.assertEqual(p[1:], (None,) * 7)
        self.assertEqual(h.add(first, 12)[1:4], (None,) * 3)
        self.assertEqual(h.add(next_._replace(cs=10), 17)[1:4], (None,) * 3)
        h.previous = None
        self.assertEqual(h.add(first, 19)[1:4], (None,) * 3)
        h.add(next_, 61)
        self.assertEqual(h.points[0].stamp, 5)
        self.assertEqual(h.add(first, 125)[1:4], (None,) * 3)
        self.assertEqual(len(h.points), 1)


class Transport(unittest.TestCase):
    def test_only_fixed_probe_over_pinned_mux(self):
        import vp_monitor as monitor
        from vp_monitor_probe import PROBE

        args = monitor.argv(42)
        self.assertEqual(args[:3], ['/usr/bin/ssh', '-F', 'none'])
        self.assertRegex(args[args.index('-S') + 1], r'^/proc/[0-9]+/fd/42$')
        self.assertEqual(args[-3:], ['--', 'vp-mux.invalid', PROBE])
        for flag in ('ProxyCommand=/bin/false', 'ControlMaster=no', 'BatchMode=yes', '-T',
                     'ClearAllForwardings=yes', 'ForwardAgent=no', 'StrictHostKeyChecking=yes'):
            self.assertIn(flag, args)

    def test_no_second_request_or_queued_read_after_cancel(self):
        import vp_monitor as monitor

        c = monitor.Collector(('/path', (1, 2, 3), 77))
        self.assertTrue(c.request(0))
        self.assertFalse(c.request(0))
        c.close()
        self.assertFalse(c.request(1))
        with patch('subprocess.Popen') as spawn:
            c.run()
            spawn.assert_not_called()

    def test_fragmented_reply_strict_stdin_and_timeout(self):
        import vp_monitor as mod
        pin = (1, 2, 3)
        for reply, accepted in ((FIRST, True), (b'V' * 257, False), (FIRST + NEXT, False),
                                (b'VP1 ', False), (None, False)):
            with self.subTest(reply=reply):
                c = mod.Collector(('/path', pin, 77))
                child = Mock()
                child.stdin.fileno.return_value = 81
                child.stdout.fileno.return_value = 82
                child.poll.return_value = 1
                with patch.object(mod, 'identity', return_value=pin), patch.object(os, 'set_blocking', create=True), \
                        patch.object(os, 'read') as read, patch.object(os, 'write', return_value=2) as write, \
                        patch.object(mod.selectors, 'DefaultSelector') as selector, \
                        patch.object(mod.time, 'monotonic', side_effect=[0, 0, 7] if reply is None else None,
                                     return_value=0):
                    c.request(0)
                    read.side_effect = [(reply or b'')[:4], (reply or b'')[4:], b'']
                    selector.return_value.__enter__.return_value.select.side_effect = lambda t: bool(t)
                    # The next deadline has expired. No second write.
                    with patch.object(c.inbox, 'get', side_effect=[(0, 6), (0, 0)]):
                        with self.assertRaises(ValueError):
                            c.serve(child)
                    write.assert_called_once_with(81, b'1\n')
                    if reply is None:
                        read.assert_not_called()
                    self.assertEqual(c.result(), (0, mod.parse(FIRST)) if accepted else None)

    @patch('sys.platform', 'linux')  # Exercises the O_PATH transport, not Darwin MUX.
    def test_cancel_during_open_does_not_launch(self):
        import vp_monitor as mod
        c = mod.Collector(('/path', (1, 2, 3), 77))

        def delayed(*_):
            c.close()
            return 888

        with patch.object(os, 'O_PATH', 1, create=True), patch.object(os, 'O_NOFOLLOW', 2, create=True), \
                patch.object(os, 'open', delayed), patch.object(os, 'close') as release, \
                patch.object(mod, 'launch', side_effect=ValueError) as launch:
            c.run()
            launch.assert_not_called()
            release.assert_called_once_with(888)


class MonitorUI(unittest.TestCase):
    def setUp(self):
        import sys
        gtk = Mock()
        gtk.Gdk.EventMask.POINTER_MOTION_MASK = 1
        gtk.Gdk.EventMask.LEAVE_NOTIFY_MASK = 2
        gtk.Gdk.EventMask.ENTER_NOTIFY_MASK = 4
        gtk.GLib.markup_escape_text.side_effect = str
        with patch.dict(sys.modules, vp_gtk=gtk, vp_files=Mock()):
            import vp_monitor_ui as ui
            self.ui = ui

    def test_strip_rail_pause_and_stale_route(self):
        from vp_monitor import parse
        ui, pane = self.ui, Mock()
        route = ('/master', (1, 2, 3), 4, 4, 10, Mock(label='lab-one'))
        pane.monitor_route.return_value = route
        pane.content.get_allocated_width.return_value = 900
        pane.content.get_allocated_height.return_value = 520
        with patch.object(ui.Collector, 'start') as start:
            m = pane.metrics = ui.Monitor(pane, route)
            self.assertFalse(m.details)
            self.assertEqual(m.interval, 5)
            m.toggle_details()
            self.assertTrue(m.details and m.side)
            for index, seconds in enumerate((2, 5, 10)):
                m.combo.get_active.return_value = index
                m.change_interval(m.combo)
                self.assertEqual(m.interval, seconds)
            pane.content.get_allocated_width.return_value = 420
            m.layout()
            self.assertTrue(m.details and not m.side)
            m.toggle_details()
            start.assert_called_once()
            m.pause()
            m.worker.outbox.put_nowait((0, parse(FIRST)))
            self.assertTrue(m.tick())
            self.assertFalse(m.history.points)
            m.worker.inbox.get_nowait()
            m.pause()
            self.assertTrue(m.tick())
            pane.app.ws.focus = pane
            pane.ended = False
            pane.monitor_route.return_value = None
            with patch.object(ui, 'notice') as notice:
                self.assertFalse(m.tick())
                notice.assert_not_called()  # normal shell exit is not a probe failure
            self.assertIsNone(pane.metrics)
            self.assertTrue(m.worker.stop.is_set())

    def test_hover_uses_elapsed_window_and_preserves_cores(self):
        from vp_monitor import History, parse
        h = History()
        h.add(parse(FIRST), 20)
        point = h.add(parse(NEXT), 25)
        h.add(parse(FIRST), 35)
        for network in (False, True):
            chart = self.ui.Chart(Mock(), h, network)
            chart.area.get_allocated_width.return_value = 246
            chart.area.get_allocated_height.return_value = 50
            chart.hover(chart.area, Mock(x=203))
            self.assertIs(chart.nearest(), point)
            text = chart.caption.set_text.call_args.args[0]
            self.assertIn('−10 с', text)
            self.assertIn('↓ 600 Б/с   ↑ 1,2 КБ/с' if network else 'CPU 75%', text)
            chart.draw(chart.area, Mock())
            chart.leave()
            self.assertIsNone(chart.nearest())
            if not network:
                self.assertIn('ядер: 4', chart.caption.set_text.call_args.args[0])
