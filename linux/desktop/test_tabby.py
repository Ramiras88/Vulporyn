import unittest

from vp_tabby import parse


SAMPLE = """version: 8
profiles:
  - type: ssh
    name: 'O''Brien #1' # literal hash
    group: g
    options:
      host: 2001:db8::1
      user: alice
      port: "2222"
      password: DO_NOT_COPY
      scripts:
        - send: DO_NOT_COPY
groups:
  - id: g
    name: 'ЦОД: Восток'
"""


class Tabby(unittest.TestCase):
    def test_route_and_key_are_local(self):
        for extra, status in (
                ("jumpHost: gateway", "proxy"), ("proxyCommand: DO_NOT_COPY", "proxy"),
                ("socksProxyHost: gateway", "proxy"), ("httpProxyPort: 3128", "proxy"),
                ("forwardedPorts:\n        - type: Dynamic", "proxy"),
                ("futureTransport: hidden", "skip"), ("auth: publicKey", "key"),
                ("privateKeys:\n        - DO_NOT_COPY", "key"),
                ("privateKeys: []\n      jumpHost: null\n      auth: password", "new")):
            with self.subTest(extra=extra):
                data = SAMPLE.replace("scripts:", extra + "\n      scripts:")
                rows = parse(data.replace("groups:", "  - type: serial\n    name: USB\ngroups:"))
                self.assertEqual([r[-1] for r in rows], [status, "protocol"])
                self.assertNotIn("DO_NOT_COPY", repr(rows))

    def test_no_default_login_or_explicit_empty_port(self):
        self.assertEqual(parse(SAMPLE.replace("alice", "null"))[0][-1], "missing")
        self.assertEqual(parse(SAMPLE.replace('"2222"', "''"))[0][-1], "invalid")
        self.assertEqual(parse(SAMPLE.replace('port: "2222"', ""))[0][3], "")

    def test_inert_settings_and_defaults(self):
        data = """encrypted: false
vault: DO_NOT_COPY
configSync:
  token: DO_NOT_COPY
terminal:
  colorScheme:
    name: Tabby
hotkeys:
  profile:
    ssh:custom:x:abc:
      - Ctrl-Shift-X
ssh:
  knownHosts:
    - host: elsewhere
      hash: DO_NOT_COPY
profileDefaults:
  ssh:
    disableDynamicTitle: true
    options:
      keepaliveInterval: 1500
""" + SAMPLE + "    defaults:\n      ssh: {}\n"
        self.assertEqual(parse(data), parse(SAMPLE))
        for bad in ("jumpHost: gateway", "port: 23", "unknown: route", "auth: publicKey"):
            with self.assertRaises(ValueError):
                parse(data.replace("keepaliveInterval: 1500", bad))
            with self.assertRaises(ValueError):
                parse(data.replace("ssh: {}", "ssh:\n        options:\n          " + bad))
        with self.assertRaises(ValueError):
            parse(data.replace("knownHosts:", "proxyCommand: bad\n  knownHosts:"))

    def test_encrypted(self):
        for data in ("encrypted: true\nvault: DO_NOT_COPY", SAMPLE + "encrypted: true # note\n",
                     "encrypted: true\nvault: >-\n  DO_NOT_COPY", "encrypted: 'false'\n" + SAMPLE):
            with self.assertRaisesRegex(ValueError, "зашифрован") as error:
                parse(data)
            self.assertNotIn("DO_NOT_COPY", str(error.exception))

    def test_bad_structure_refuses_entire_file(self):
        for bad in ("alice\n      user: bob", "&key alice", "*key", "!!str alice", "|\n        alice",
                    "'alice' junk", "'alice", "[alice]", "{a: b}", ": alice", ":", "?", "-", "true",
                    "alice\n      <<: *common", "alice\n       jumpHost: x", "alice\n\thost: x"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError) as error:
                    parse(SAMPLE.replace("alice", bad))
                self.assertNotIn("DO_NOT_COPY", str(error.exception))
        for tail in ("profiles: []", "---\nprofiles: []", "  - id: g\n    name: Other",
                     "proxy: enabled", "  - id: x\n    name: other\n    jumpHost: x"):
            with self.subTest(tail=tail), self.assertRaises(ValueError):
                parse(SAMPLE + tail)

    def test_limits(self):
        item = "- type: local\n  name: Local\n"
        self.assertEqual(len(parse("profiles:\n" + item * 4096)), 4096)
        for data in ("profiles:\n" + item * 4097, SAMPLE + "#" * (1024 * 1024),
                     SAMPLE.replace("ЦОД: Восток", "😀" * 33),
                     SAMPLE + "".join(" " * i + "terminal:\n" for i in range(30))):
            with self.assertRaises(ValueError):
                parse(data)

    def test_legacy_and_group_metadata(self):
        data = SAMPLE.replace("group: g", "group: Legacy").partition("groups:")[0]
        self.assertEqual(parse(data)[0][4], "Legacy")
        self.assertEqual(parse(SAMPLE + "    profiles: []\n"), parse(SAMPLE))
        with self.assertRaises(ValueError):
            parse(SAMPLE + "    profiles:\n      - type: ssh\n")

    def test_explicit_profile(self):
        self.assertEqual(parse(SAMPLE), [
            ("O'Brien #1", "2001:db8::1", "alice", "2222", "ЦОД: Восток", "new")])
