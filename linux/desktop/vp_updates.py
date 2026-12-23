"""Anonymous release checks and explicit, bounded downloads with detached signatures."""
from contextlib import contextmanager
from dataclasses import dataclass, replace
import json
import os
import tempfile
import time
from pathlib import Path
import re
import sys


API = 'https://api.github.com/repos/Ramiras88/Vulporyn/releases'
BASE = 'https://github.com/Ramiras88/Vulporyn/releases/download/'
KINDS = {'amd64.deb': 'DEB', 'x86_64.AppImage': 'AppImage', 'linux-desktop.tar.gz': 'tar.gz'}
MAC = {'arm64': 'macos-arm64.dmg', 'x86_64': 'macos-x86_64.dmg'}
KINDS.update(dict.fromkeys(MAC.values(), 'DMG'))
META_LIMIT = 2 * 1024**2
MAX_SIZE = 256 * 1024**2
INVALID = 'Некорректный релиз'
UNVERIFIED = 'Нет проверенного файла'


class UpdateError(Exception):
    """Only fixed display strings, never arbitrary network or filesystem errors."""


def package(here=Path(__file__).resolve().parent):
    if sys.platform == 'darwin':
        import platform
        arch = platform.machine()
        if arch not in MAC:
            raise UpdateError('Неизвестная архитектура Mac')
        return MAC[arch]
    if here == Path('/usr/share/vulporyn'):
        return 'amd64.deb'
    if (sys.flags.isolated and sys.flags.no_site and (here / 'bootstrap.py').is_file()
            and here == Path(sys.prefix).resolve() / 'share/vulporyn'):
        return 'x86_64.AppImage'
    return 'linux-desktop.tar.gz'


_NUMBER = r'(0|[1-9][0-9]{0,8})'
_TAG = re.compile('v' + r'\.'.join([_NUMBER] * 3) + r'(?:-(alpha|beta|rc)\.' + _NUMBER + ')?')


def version(tag):
    m = isinstance(tag, str) and _TAG.fullmatch(tag)
    if not m:
        return None
    a, b, c, stage, n = m.groups()
    return int(a), int(b), int(c), ('alpha', 'beta', 'rc', None).index(stage), int(n or 0)


def summary(text):
    if not isinstance(text, str):
        return ''
    text = ''.join(c if c.isprintable() else ' ' for c in text[:4096])
    text = re.sub(r'\[([^\]]{1,160})\]\([^)]*\)', r'\1', text)
    text = re.sub(r'(?i)\b\w{1,12}://\S+|<[^>]*>|[*`#]', '', text)
    text = ' '.join(text.split())
    return text if len(text) <= 400 else text[:399] + '…'


@dataclass(frozen=True)
class Release:
    tag: str
    kind: str
    size: int
    digest: str
    notes: str
    signed: bool = False

    @property
    def name(self):
        return f'Vulporyn-{self.tag[1:]}-{self.kind}'

    @property
    def release_tag(self):
        # Mac-only betas are invisible to existing Windows/Linux clients.
        return ('macos-' if self.kind in MAC.values() and '-' in self.tag else '') + self.tag

    @property
    def url(self):
        return BASE + self.release_tag + '/' + self.name


def select(payload, current, kind, pre=False):
    local = version('v' + current)
    if not local or kind not in KINDS or pre != isinstance(payload, list):
        raise UpdateError(INVALID)
    candidates = []
    for row in payload[:30] if pre else [payload]:
        if not isinstance(row, dict) or row.get('draft') is not False:
            continue
        tag = row.get('tag_name')
        if not isinstance(tag, str):
            continue
        if kind in MAC.values():
            if row.get('prerelease') is True:
                if not tag.startswith('macos-v'):
                    continue
                tag = tag[len('macos-'):]
        key = version(tag)
        if not key or row.get('prerelease') is not (key[3] < 3) or (key[3] < 3 and not pre):
            continue
        candidates.append((key, row, tag))
    if not candidates:
        raise UpdateError(INVALID)
    key, row, tag = max(candidates, key=lambda item: item[0])
    if key <= local:
        return None
    assets = row.get('assets')
    name = f'Vulporyn-{tag[1:]}-{kind}'
    matches = [a for a in assets if isinstance(a, dict) and a.get('name') == name] if isinstance(assets, list) else []
    if len(matches) != 1:
        raise UpdateError(UNVERIFIED)
    asset = matches[0]
    digest, size = asset.get('digest'), asset.get('size')
    if (asset.get('state') != 'uploaded' or type(size) is not int or not 0 < size <= MAX_SIZE
            or not isinstance(digest, str) or not re.fullmatch('sha256:[a-fA-F0-9]{64}', digest)):
        raise UpdateError(UNVERIFIED)
    result = Release(tag, kind, size, digest[7:].lower(), summary(row.get('body')))
    if asset.get('browser_download_url') != result.url:
        raise UpdateError(UNVERIFIED)
    signatures = [a for a in assets if isinstance(a, dict) and a.get('name') == name + '.sig']
    if signatures:
        sig = signatures[0]
        if (len(signatures) != 1 or sig.get('state') != 'uploaded' or type(sig.get('size')) is not int
                or sig['size'] != 64 or sig.get('browser_download_url') != result.url + '.sig'):
            raise UpdateError(UNVERIFIED)
        return replace(result, signed=True)
    if kind in MAC.values():
        raise UpdateError('Нет подписи DMG')
    return result


OFFLINE = 'Нет связи с GitHub'
CORRUPT = 'Ошибка SHA-256 или размера'


def tls_context():
    import ssl
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if sys.platform == 'darwin':
        context.load_verify_locations(cafile='/etc/ssl/cert.pem')
    else:
        context.load_default_certs()
    if not context.cert_store_stats()['x509_ca'] and package() == 'x86_64.AppImage':
        context.load_verify_locations(cafile=str(Path(__file__).with_name('mozilla.pem')))
    return context


def redirect(url):
    if isinstance(url, str):
        match = re.fullmatch(r'https://((?:release-assets|objects)\.githubusercontent\.com)(?::443)?(/[!-~]+)', url)
        if match and '#' not in url and '\\' not in url:
            return match.groups()
    raise UpdateError('Переадресация отклонена')


def _guard(cancel, deadline):
    if cancel.is_set():
        raise UpdateError('Отменено')
    if time.monotonic() >= deadline:
        raise UpdateError(OFFLINE)


@contextmanager
def _open(url, cancel, deadline):
    # Direct connection: no ambient proxy credentials, cookies, .netrc or referrer.
    from http.client import HTTPSConnection
    from urllib.parse import urlsplit
    uri = urlsplit(url)
    metadata = url in (API+'/latest', API+'?per_page=30')
    if not metadata and not url.startswith(BASE):
        raise UpdateError(INVALID)
    host, path = uri.netloc, uri.path + ('?' + uri.query if uri.query else '')
    context = tls_context()
    for _ in range(4):
        _guard(cancel, deadline)
        conn = HTTPSConnection(host, timeout=10, context=context)
        try:
            conn.request('GET', path, headers={'User-Agent': 'Vulporyn', 'Connection': 'close',
                                              'Accept': 'application/vnd.github+json' if metadata else '*/*'})
            with conn.getresponse() as response:
                if response.status == 200:
                    yield response
                    return
                if response.status in (403, 429):
                    raise UpdateError('Лимит GitHub. Попробуйте позже')
                if metadata or response.status not in (301, 302, 303, 307, 308):
                    raise UpdateError(OFFLINE)
                host, path = redirect(response.getheader('Location'))
        finally:
            conn.close()
    raise UpdateError(OFFLINE)


def _chunks(url, limit, cancel, metadata=False):
    from http.client import HTTPException
    deadline = time.monotonic() + (30 if metadata else 600)
    try:
        with _open(url, cancel, deadline) as stream:
            while True:
                _guard(cancel, deadline)
                chunk = stream.read1(min(limit + 1, 65536))
                _guard(cancel, deadline)
                if not chunk:
                    return
                limit -= len(chunk)
                if limit < 0:
                    raise UpdateError(INVALID if metadata else CORRUPT)
                yield chunk
    except (HTTPException, OSError, ValueError, ImportError):
        raise UpdateError(OFFLINE) from None


def check(current, kind, pre, cancel):
    url = API + ('?per_page=30' if pre else '/latest')
    data = b''.join(_chunks(url, META_LIMIT, cancel, metadata=True))
    try:
        payload = json.loads(data.decode('utf-8'))
    except (ValueError, RecursionError):
        raise UpdateError(INVALID) from None
    return select(payload, current, kind, pre)


@contextmanager
def _target(folder, name):
    # Pin a verified local directory. Never replace an entry, even a dangling link
    # or a file created between selection and publication.
    if sys.platform.startswith('linux'):
        from vp_export import check_directory, directory
        pin = directory(str(folder))
        fd = os.open(folder, os.O_DIRECTORY | os.O_PATH | os.O_NOFOLLOW)
        try:
            check_directory(str(folder), fd, pin)
            base = Path('/proc/self/fd') / str(fd)
            yield base / name
        finally:
            os.close(fd)
    else:  # Standalone offline tests on non-Linux hosts.
        yield folder / name


def _valid(item):
    return (version(item.tag) and item.kind in KINDS and type(item.size) is int
            and 0 < item.size <= MAX_SIZE and isinstance(item.digest, str)
            and re.fullmatch('[0-9a-f]{64}', item.digest) and type(item.signed) is bool)


def message(item):
    channel = 'prerelease' if version(item.tag)[3] < 3 else 'stable'
    return f'Vulporyn-Update-v1\n{channel}\n{item.release_tag}\n{item.name}\n{item.size}\n{item.digest}\n'.encode('ascii')


def _ed25519(data, signature):
    # Pure Ed25519: EVP_DigestVerify is single-shot, with no external digest.
    import ctypes as c
    from vp_portable_crypto import _evp
    from vp_update_key import PUBLIC_KEY
    if not re.fullmatch('[0-9a-f]{64}', PUBLIC_KEY):
        return False
    lib = _evp()
    ptr, num, size = c.c_void_p, c.c_int, c.c_size_t
    for name, result, args in (
        ('OBJ_txt2nid', num, [c.c_char_p]),
        ('EVP_PKEY_new_raw_public_key', ptr, [num, ptr, ptr, size]),
        ('EVP_PKEY_free', None, [ptr]), ('EVP_MD_CTX_new', ptr, []),
        ('EVP_MD_CTX_free', None, [ptr]),
        ('EVP_DigestVerifyInit', num, [ptr, ptr, ptr, ptr, ptr]),
        ('EVP_DigestVerify', num, [ptr, ptr, size, ptr, size]),
    ):
        fn = getattr(lib, name)
        fn.argtypes, fn.restype = args, result
    nid = lib.OBJ_txt2nid(b'ED25519')
    key = lib.EVP_PKEY_new_raw_public_key(nid, None, bytes.fromhex(PUBLIC_KEY), 32)
    if not key:
        return False
    try:
        ctx = lib.EVP_MD_CTX_new()
        if not ctx:
            return False
        try:
            return (lib.EVP_DigestVerifyInit(ctx, None, None, None, key) == 1
                    and lib.EVP_DigestVerify(ctx, signature, len(signature), data, len(data)) == 1)
        finally:
            lib.EVP_MD_CTX_free(ctx)
    finally:
        lib.EVP_PKEY_free(key)


def verify(item, signature):
    try:
        if (_valid(item) and item.signed and isinstance(signature, bytes) and len(signature) == 64
                and _ed25519(message(item), signature)):
            return
    except (AttributeError, OSError, ImportError, ValueError, TypeError):
        pass
    raise UpdateError('Подпись не подтверждена')


@dataclass(frozen=True)
class Saved:
    item: Release
    path: Path
    signature: bytes
    identity: tuple


def identity(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mode, st.st_mtime_ns, (st.st_ctime_ns if os.name == 'posix' else 0), st.st_nlink


def download(item, folder, cancel, progress):
    return fetch(item, folder, cancel, progress).path


def _receive(item, f, cancel, progress):
    import hashlib
    digest = hashlib.sha256()
    count = last = 0
    for chunk in _chunks(item.url, item.size, cancel):
        f.write(chunk)
        digest.update(chunk)
        count += len(chunk)
        percent = count * 100 // item.size
        if percent != last:
            progress(percent)
            last = percent
    f.flush()
    os.fsync(f.fileno())
    original = identity(os.fstat(f.fileno()))
    if count != item.size or digest.hexdigest() != item.digest:
        raise UpdateError(CORRUPT)
    sig = b''
    if item.signed:
        sig = b''.join(_chunks(item.url + '.sig', 64, cancel))
        verify(item, sig)
    if cancel.is_set():
        raise UpdateError('Отменено')
    return original, sig


def _dmg(item, folder, cancel, progress):
    import secrets
    from vp_darwin import quarantine
    from vp_export import darwin_directory, directory, check_directory
    # Keep both the stage and the final link relative to the verified APFS fd.
    root = str(folder)
    pin = directory(root)
    with darwin_directory(root) as (fd, _):
        check_directory(root, fd, pin)
        try:
            os.stat(item.name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError
        part = '.vulp-' + secrets.token_hex(16) + '.part'
        raw = os.open(part, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        with os.fdopen(raw, 'wb') as f:
            def same_file():
                try:
                    return os.path.samestat(os.stat(part, dir_fd=fd, follow_symlinks=False), os.fstat(raw))
                except FileNotFoundError:
                    return False
            try:
                quarantine(raw)
                original, sig = _receive(item, f, cancel, progress)
                if (directory(root) != pin or not same_file() or original[-1] != 1
                        or identity(os.fstat(raw)) != original or cancel.is_set()):
                    raise UpdateError(CORRUPT)
                os.link(part, item.name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            finally:
                if same_file():
                    os.unlink(part, dir_fd=fd)
            stamp = identity(os.stat(item.name, dir_fd=fd, follow_symlinks=False))
            if stamp != identity(os.fstat(raw)) or stamp[:5] != original[:5] or directory(root) != pin:
                raise UpdateError(CORRUPT)
    return Saved(item, folder / item.name, sig, stamp)


def fetch(item, folder, cancel, progress):
    if not _valid(item) or (item.kind in MAC.values() and not item.signed):
        raise UpdateError(UNVERIFIED)
    try:
        if sys.platform == 'darwin':
            if item.kind != package():
                raise UpdateError(UNVERIFIED)
            return _dmg(item, folder, cancel, progress)
        with _target(folder, item.name) as target:
            if os.path.lexists(target):
                raise FileExistsError
            with tempfile.TemporaryDirectory(prefix='.vulp-', dir=target.parent) as stage:
                part = Path(stage) / 'download.part'
                with part.open('xb') as f:
                    original, sig = _receive(item, f, cancel, progress)
                if identity(part.lstat()) != original:
                    raise UpdateError(CORRUPT)
                os.link(part, target)
                part.unlink()
                stamp = identity(target.lstat())
        return Saved(item, folder / item.name, sig, stamp)
    except FileExistsError:
        raise UpdateError('Файл уже существует') from None
    except (OSError, ValueError):
        raise UpdateError('Выберите другую локальную папку') from None


@dataclass(frozen=True)
class Preferences:
    auto: bool = False
    pre: bool = False
    skip: str = ''
    last: int = 0

    def __post_init__(self):
        if (type(self.auto) is not bool or type(self.pre) is not bool or type(self.last) is not int
                or self.last < 0 or (self.skip != '' and not version(self.skip))):
            raise ValueError


class Settings:
    def __init__(self, path):
        self.path = path
        self.session = Preferences()

    def read(self):
        from vp_core import _read_book
        if self.path is None:
            return self.session
        try:
            data = _read_book(self.path, 1024)
            if data:
                fields = json.loads(data)
                if isinstance(fields, dict) and fields.keys() == vars(self.session).keys():
                    return Preferences(**fields)
        except (ValueError, OSError, RecursionError):
            pass
        return Preferences()

    def _save(self, options):
        from vp_core import _atomic_setting
        _atomic_setting(self.path, json.dumps(vars(options)).encode('ascii'))
        return options

    def change(self, **fields):
        from vp_core import _lock_directory
        if self.path is None:
            fields['auto'] = False
            self.session = replace(self.session, **fields)
            return self.session
        self.path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
        with _lock_directory(self.path.parent):
            return self._save(replace(self.read(), **fields))

    def reserve(self, now=None):
        from vp_core import _lock_directory
        if self.path is None or not self.read().auto:
            return None
        try:
            with _lock_directory(self.path.parent):
                current = self.read()
                now = int(time.time()) if now is None else now
                if current.auto and (not current.last or now - current.last >= 86400):
                    return self._save(replace(current, last=now))
        except (ValueError, OSError):
            pass  # Lock contention or failed persistence must never trigger a request.
        return None