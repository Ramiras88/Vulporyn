import unittest


class DirectoryHint(unittest.TestCase):
    def test_shell(self):
        import vp_paths

        for text, expected in (
            ("root@box:/mnt# ", "/mnt"),
            ("lab@lab:~/папка 1$ ", "~/папка 1"),
            ("dev@dev:/$ ", "/"),
            ("root@box:~# ", "~"),
            ("lab@lab:/opt$ cd /mnt", None),
            ("lab@lab:/opt$ echo /tmp$ ", None),
            ("lab@host:/abc/../etc$ ", None),
            ("lab@host:/abc/…$ ", None),
            ("lab@host:/abc/\\x02$ ", None),
            ("lab@host:/abc/\u202efoo$ ", None),
            ("/root", None),
            ("debug: /mnt", None),
            ("box:~# ", None),
            ("lab@host:/foo//bar$ ", None),
        ):
            with self.subTest(text=text):
                self.assertEqual(vp_paths.prompt(text), expected)

    def test_active_header(self):
        from vp_paths import mc_header

        header = "┌<─ /mnt ──────.[^]>┐┌<─ /opt ──────.[^]>┐"
        self.assertEqual(
            mc_header(
                header,
                '<pre>┌&lt;─<span style="background-color:#aaa"><font color="#333"> /mnt </font></span>──────.[^]&gt;┐┌&lt;─ /opt ──────.[^]&gt;┐</pre>',
            ),
            "/mnt",
        )
        self.assertIsNone(mc_header(header, ""))
        self.assertIsNone(mc_header(header, "<pre><span> /elsewhere </span></pre>"))
        self.assertEqual(mc_header(header.replace("/opt", "/mnt"), ""), "/mnt")
        self.assertIsNone(mc_header("nothing /mnt", ""))
