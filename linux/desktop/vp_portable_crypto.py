"""Vulporyn portable envelope. OpenSSL EVP, no subprocess, temporary files or CLI secrets."""
import ctypes as c
import hashlib
import hmac
import os
import sys
from functools import lru_cache

_LIMIT = 8 * 1024 * 1024
_BAD = 'Неверный мастер-пароль или повреждённая копия.'


def encrypted(blob: bytes) -> bool:
    if isinstance(blob, bytes):
        if blob[:4] == b'VPE1' and 48 < len(blob) <= _LIMIT + 48:
            return True
        if blob[:4] == b'VPP1' and 36 < len(blob) <= _LIMIT + 36:
            return False
    raise ValueError('Неизвестный формат или размер переносной копии.')


@lru_cache(maxsize=1)
def _evp():
    # Use the same libcrypto ABI as Python where possible; no shell lookup or
    # probing the selected portable directory. A missing provider fails closed.
    if sys.platform == 'darwin':
        from vp_darwin import crypto_path
        lib = c.CDLL(crypto_path())
    elif os.name == 'nt':  # Windows-hosted interoperability tests only.
        dlls = os.path.join(sys.base_prefix, 'DLLs')
        if not os.path.isabs(dlls):
            raise OSError('Missing Python DLL directory')
        path = os.path.join(dlls, 'libcrypto-3-x64.dll')
        if not os.path.isfile(path):
            path = os.path.join(dlls, 'libcrypto-3.dll')
        lib = c.CDLL(path)
    else:
        import _hashlib
        lib = c.CDLL(_hashlib.__file__)
        if not hasattr(lib, 'EVP_aes_256_gcm'):
            lib = c.CDLL('libcrypto.so.3')
    ptr, num = c.c_void_p, c.c_int
    for name, result, args in (
        ('EVP_CIPHER_CTX_new', ptr, []), ('EVP_CIPHER_CTX_free', None, [ptr]),
        ('EVP_aes_256_gcm', ptr, []), ('EVP_CIPHER_CTX_ctrl', num, [ptr, num, num, ptr]),
        ('EVP_CipherInit_ex', num, [ptr, ptr, ptr, ptr, ptr, num]),
        ('EVP_CipherUpdate', num, [ptr, ptr, c.POINTER(num), ptr, num]),
        ('EVP_CipherFinal_ex', num, [ptr, ptr, c.POINTER(num)]),
    ):
        fn = getattr(lib, name)
        fn.argtypes, fn.restype = args, result
    return lib


def _crypt(data, password, header, tag=None):
    if not isinstance(password, str) or '\x00' in password or len(password) > 1024:
        raise ValueError(_BAD)
    raw = password.encode('utf-8')
    if not 8 <= len(raw) <= 1024:
        raise ValueError('Мастер-пароль должен занимать от 8 до 1024 байт UTF-8.')
    try:
        lib = _evp()
        key = hashlib.pbkdf2_hmac('sha256', raw, header[4:20], 600_000, 32)
    except (AttributeError, OSError, ImportError) as exc:
        raise ValueError('Для зашифрованной копии нужен OpenSSL с AES-GCM.') from exc
    ctx = lib.EVP_CIPHER_CTX_new()
    if not ctx:
        raise ValueError(_BAD)

    def check(ok):
        if ok != 1:
            raise ValueError(_BAD)

    out = c.create_string_buffer(len(data) + 32)
    try:
        encrypting = tag is None
        got, last = c.c_int(), c.c_int()
        check(lib.EVP_CipherInit_ex(ctx, lib.EVP_aes_256_gcm(), None, key, header[20:32], int(encrypting)))
        check(lib.EVP_CipherUpdate(ctx, None, c.byref(got), header, len(header)))
        check(lib.EVP_CipherUpdate(ctx, out, c.byref(got), data, len(data)))
        if got.value != len(data):
            raise ValueError(_BAD)
        if not encrypting:
            check(lib.EVP_CIPHER_CTX_ctrl(ctx, 0x11, 16, tag))  # EVP_CTRL_AEAD_SET_TAG
        check(lib.EVP_CipherFinal_ex(ctx, c.byref(out, got.value), c.byref(last)))
        if last.value:
            raise ValueError(_BAD)
        if encrypting:
            mac = c.create_string_buffer(16)
            check(lib.EVP_CIPHER_CTX_ctrl(ctx, 0x10, 16, mac))  # EVP_CTRL_AEAD_GET_TAG
            return header + mac.raw + out[:got.value]
        return out[:got.value]
    finally:
        lib.EVP_CIPHER_CTX_free(ctx)
        c.memset(out, 0, c.sizeof(out))


def seal(data: bytes, password) -> bytes:
    if not isinstance(data, bytes) or not 0 < len(data) <= _LIMIT:
        raise ValueError('Проверьте размер копии.')
    if password is None:
        return b'VPP1' + hashlib.sha256(data).digest() + data
    return _crypt(data, password, b'VPE1' + os.urandom(28))


def unseal(blob: bytes, password) -> bytes:
    if encrypted(blob):
        return _crypt(blob[48:], password, blob[:32], blob[32:48])
    if password is not None or not hmac.compare_digest(hashlib.sha256(blob[36:]).digest(), blob[4:36]):
        raise ValueError(_BAD)
    return blob[36:]
