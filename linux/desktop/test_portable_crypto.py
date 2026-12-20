"""Synthetic format checks, no profile access."""
import unittest
from vp_portable_crypto import encrypted, seal, unseal

DATA = 'VPD1\t1\t1\t2\t0\nH\tТест\tops@example.invalid\tQA\t2\t1\t2\tapi\nK\tssh\tF9\n'.encode()
PASS = '  тест 🐾 fixture  '


class Envelope(unittest.TestCase):
    def test_explicit_plain(self):
        blob = seal(DATA, None)
        self.assertFalse(encrypted(blob))
        self.assertEqual(blob[36:], DATA)
        self.assertEqual(unseal(blob, None), DATA)
        for b, pw in [(blob, PASS), (blob[:-2], None), (b'VPE2'+blob[4:], None), (blob, '')]:
            with self.assertRaises(ValueError):
                unseal(b, pw)

    def test_encrypted(self):
        blob = seal(DATA, PASS)
        self.assertTrue(encrypted(blob))
        self.assertNotIn(b'example.invalid', blob)
        self.assertEqual(unseal(blob, PASS), DATA)
        self.assertNotEqual(seal(DATA, PASS)[4:32], blob[4:32])
        for b, pw in [(blob, None), (blob, PASS.strip()), (blob[:-1], PASS),
                      (blob[:32] + bytes([blob[32] ^ 1]) + blob[33:], PASS)]:
            with self.assertRaises(ValueError):
                unseal(b, pw)

    def test_bounds(self):
        for data, pw in [(b'', None), (b'x' * 8388609, PASS), (DATA, ''), (DATA, 'short'),
                         (DATA, 'x' * 1025), (DATA, PASS + '\0')]:
            with self.assertRaises(ValueError):
                seal(data, pw)
        for blob in [b'', b'VPE1' + bytes(44), b'VPP1' + bytes(32), b'VPE1'+bytes(8388653)]:
            with self.assertRaises(ValueError):
                encrypted(blob)
