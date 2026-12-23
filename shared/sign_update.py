"""Offline maintainer tool; NOT shipped. Python 3.11+, cryptography >=40, pywin32 for signing.

Use a trusted checkout and isolated Python (-IB). Never pass private key material
on the command line. Supply a NEW private directory outside the checkout to init.
"""
import argparse
import hashlib
import os
from pathlib import Path
import re
import stat
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

ROOT = Path(__file__).resolve().parents[1]
PIN = ROOT / 'linux/desktop/vp_update_key.py'
BLOB = 'release-ed25519.dpapi'
DESCRIPTION = 'Vulporyn release signing v1'
NO_UI = 1  # CRYPTPROTECT_UI_FORBIDDEN; never CRYPTPROTECT_LOCAL_MACHINE
N = r'(?:0|[1-9][0-9]{0,8})'
ASSET = re.compile(rf'Vulporyn-({N}\.{N}\.{N}(?:-(?:alpha|beta|rc)\.{N})?)-'
                   r'(?:win64-Lite\.zip|amd64\.deb|x86_64\.AppImage|linux-desktop\.tar\.gz|macos-(?:arm64|x86_64)\.dmg)')
LIMIT = 256 * 1024**2


def message(name, size, digest):
    m = ASSET.fullmatch(name)
    if not m or not 0 < size <= LIMIT or not re.fullmatch('[a-f0-9]{64}', digest):
        raise ValueError('Unexpected asset, size or digest')
    v = m[1]
    channel = 'prerelease' if '-' in v else 'stable'
    tag = ('macos-v' if name.endswith('.dmg') and '-' in v else 'v') + v
    return f'Vulporyn-Update-v1\n{channel}\n{tag}\n{name}\n{size}\n{digest}\n'.encode('ascii')


def regular(path, limit):
    st = path.lstat()
    if (path.resolve(strict=True) != path.absolute() or not stat.S_ISREG(st.st_mode)
            or not 0 < st.st_size <= limit or getattr(st, 'st_file_attributes', 0) & 0x400):
        raise ValueError('Expected a bounded regular file without links')
    return st


def pin(path):
    regular(path, 96)
    m = re.fullmatch(rb"PUBLIC_KEY = '([0-9a-f]{64})'\r?\n", path.read_bytes())
    if not m:
        raise ValueError('Bad public pin')
    return Ed25519PublicKey.from_public_bytes(bytes.fromhex(m[1].decode('ascii')))


def check_pair(key, public):
    if key.public_key().public_bytes_raw() != public.public_bytes_raw():
        raise ValueError('Signing key does not match the application trust anchor')


def exclusive(path, data):
    with path.open('xb') as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    if path.read_bytes() != data:
        raise ValueError('File readback failed')


def current_sid():
    import win32api, win32con, win32security as w
    token = w.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    return w.GetTokenInformation(token, w.TokenUser)[0]


def check_folder(folder):
    import win32file
    if (not folder.is_absolute() or folder.resolve() != folder or folder.is_relative_to(ROOT)
            or not re.fullmatch('[a-zA-Z]:', folder.drive)
            or win32file.GetDriveType(folder.anchor) != 3):
        raise ValueError('Use an absolute local, non-redirected private folder outside the repo')


def check_acl(path):
    import win32security as w
    sd = w.GetNamedSecurityInfo(str(path), w.SE_FILE_OBJECT, w.DACL_SECURITY_INFORMATION)
    acl = sd.GetSecurityDescriptorDacl()
    if not acl or acl.GetAceCount() != 1:
        raise ValueError('Unexpected key ACL')
    ace, mask, sid = acl.GetAce(0)
    if (ace[0] != w.ACCESS_ALLOWED_ACE_TYPE or sid != current_sid() or mask != 0x1f01ff
            or (path.is_dir() and not sd.GetSecurityDescriptorControl()[0] & w.SE_DACL_PROTECTED)):
        raise ValueError('Not a private key ACL')


def create(folder, anchor):
    import win32security as w, win32file, win32crypt
    check_folder(folder)
    if os.path.lexists(folder) or os.path.lexists(anchor):
        raise FileExistsError('Refusing to overwrite key directory or public pin')
    if not anchor.parent.is_dir() or anchor.parent.resolve() != anchor.parent:
        raise ValueError('Unexpected pin location')
    owner = w.ConvertSidToStringSid(current_sid())
    attrs = w.SECURITY_ATTRIBUTES()
    attrs.SECURITY_DESCRIPTOR = w.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f'D:P(A;OICI;FA;;;{owner})', 1)
    win32file.CreateDirectory(str(folder), attrs)
    check_acl(folder)
    key = Ed25519PrivateKey.generate()
    public = key.public_key()
    sealed = win32crypt.CryptProtectData(key.private_bytes_raw(), DESCRIPTION, None, None, None, NO_UI)
    exclusive(folder / BLOB, sealed)
    unlock(folder, public)  # Check the on-disk blob before committing its public half.
    exclusive(anchor, f"PUBLIC_KEY = '{public.public_bytes_raw().hex()}'\n".encode('ascii'))
    check_pair(key, pin(anchor))


def unlock(folder, public):
    import win32crypt
    check_folder(folder)
    check_acl(folder)
    path = folder / BLOB
    if regular(path, 4096).st_nlink != 1:
        raise ValueError('Unexpected key file links')
    check_acl(path)
    description, raw = win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, NO_UI)
    if description != DESCRIPTION:
        raise ValueError('Unexpected DPAPI purpose')
    key = Ed25519PrivateKey.from_private_bytes(raw)
    check_pair(key, public)
    return key


def asset_message(asset, expected=None):
    st = regular(asset, LIMIT)
    digest = hashlib.sha256()
    with asset.open('rb') as f:
        opened = os.fstat(f.fileno())
        if not os.path.samestat(st, opened) or st.st_size != opened.st_size:
            raise ValueError('Changed input')
        while block := f.read(1024 * 1024):
            if f.tell() > st.st_size:
                raise ValueError('Changed input')
            digest.update(block)
        if f.tell() != st.st_size:
            raise ValueError('Truncated input')
    if expected is not None and digest.hexdigest() != expected:
        raise ValueError('Asset differs from approved SHA-256')
    return message(asset.name, st.st_size, digest.hexdigest())


def verify(asset, public):
    sig = asset.with_name(asset.name + '.sig')
    regular(sig, 64)
    public.verify(sig.read_bytes(), asset_message(asset))


def sign(asset, expected, key, public):
    check_pair(key, public)
    data = asset_message(asset, expected)
    signature = key.sign(data)
    public.verify(signature, data)
    sig = asset.with_name(asset.name + '.sig')
    exclusive(sig, signature)
    verify(asset, public)
    return sig


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    subs = cli.add_subparsers(dest='operation', required=True)
    for name in ('init', 'check-key', 'sign', 'verify'):
        parser = subs.add_parser(name)
        if name != 'verify':
            parser.add_argument('--key-dir', required=True, type=Path)
        if name in ('sign', 'verify'):
            parser.add_argument('asset', type=Path)
        if name == 'sign':
            parser.add_argument('--sha256', required=True, help='independently approved lower-case digest')
    args = cli.parse_args()
    if args.operation == 'init':
        create(args.key_dir, PIN)
    public = pin(PIN)
    if args.operation == 'verify':
        verify(args.asset, public)
    elif args.operation != 'init':
        key = unlock(args.key_dir, public)
        if args.operation == 'sign':
            sign(args.asset, args.sha256, key, public)
    print(args.operation, 'OK; SHA256(public key):', hashlib.sha256(public.public_bytes_raw()).hexdigest())


if __name__ == '__main__':
    main()
