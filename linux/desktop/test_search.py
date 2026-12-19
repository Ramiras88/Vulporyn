import unittest


class SearchTests(unittest.TestCase):
    def test_escape_and_focus_snippet(self):
        from vp_search import render

        text = '<b> & ' + 'x' * 400 + '⚑' + 'y' * 400
        i = text.index('⚑')
        result = render(text, [(i, i+1)], i, 50)
        self.assertIn('⚑', result)
        self.assertIn('background=', result)
        self.assertLess(len(result), 150)
        self.assertIn('&lt;b&gt; &amp;', render(text, [], None, 50))
        short = '14:20:16 ERROR Database timeout on db-01'
        self.assertIn('14:20:16', render(short, [(24, 31)], 24, 62))

    def test_limit_no_false_truncation_or_split_unicode(self):
        from vp_search import matches

        hits, clipped = matches({1: ['ßß test']}, 'ss', '')
        self.assertEqual(hits, [(1, 0, 0, 1), (1, 0, 1, 2)])
        self.assertFalse(clipped)
        self.assertFalse(matches({1: ['x' * 500]}, 'X', '')[1])
        hits, clipped = matches({1: ['x' * 501]}, 'X', '')
        self.assertEqual(len(hits), 500)
        self.assertTrue(clipped)

    def test_bounded_snapshot(self):
        from vp_search import snapshot

        lines, clipped = snapshot('skip\nabc\ndef\n\n', 7, 2)
        self.assertEqual(lines, ['abc', 'def'])
        self.assertTrue(clipped)
        lines, clipped = snapshot('abc\n\ndef\n', 8, 3)
        self.assertEqual(lines, ['abc', '', 'def'])
        self.assertFalse(clipped)
        lines, clipped = snapshot('x' * 5000 + '\nINFO retained', 6000, 20)
        self.assertLessEqual(max(map(len, lines)), 2048)
        self.assertEqual(lines[-1], 'INFO retained')
        self.assertTrue(clipped)

    def test_literal_multiple_matches_and_level_only(self):
        from vp_search import matches

        lines = ['DEBUG [Я.*] и [я.*]', '[INFO] plain', '13:20:01 WARNING: [я.*]',
                 '[WARN] repeat', 'ERROR: issue', 'FATAL stop', 'echo ERROR', 'DEBUG я...']
        rows = {10: lines, 20: ['INFO second [я.*]']}
        self.assertEqual(matches(rows, '[я.*]', '')[0], [
            (10, 0, 6, 11), (10, 0, 14, 19), (10, 2, 18, 23), (20, 0, 12, 17)])
        for level, indexes in [('WARN+', [2, 3, 4, 5]), ('ERROR', [4, 5]),
                               ('INFO', [1]), ('DEBUG', [0, 7])]:
            self.assertEqual([i for p, i, a, b in matches({10: lines}, '', level)[0]], indexes)
        self.assertEqual(matches(rows, 'я.*', 'WARN+')[0], [(10, 2, 19, 22)])
        self.assertEqual(matches(rows, '', ''), ([], False))
