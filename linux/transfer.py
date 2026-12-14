"""Direct OpenSSH SFTP v3 uploads, with per-file no-replace publication.

Only simple Host blocks in ~/.ssh/config are supported. Never evaluate Match
exec (even via ssh -G). As with any path-based SFTP v3 client, use a trusted
server and destination tree: another writer could swap parents after LSTAT.
"""
from contextlib import suppress
from fnmatch import fnmatchcase
import os
from pathlib import Path
import re
import secrets
import shlex
import stat
import struct
import subprocess
import threading


def _command(args, config=None):
    if len(args) != 1 and not (len(args) == 3 and args[0] == '-p'):
        raise ValueError('Expected SSH destination and optional port')
    user, _, alias = args[-1].rpartition('@')
    if not re.fullmatch(r'[\w.:][\w.:-]*', alias, re.ASCII) or args[-1].startswith('@'):
        raise ValueError('Invalid SSH host')
    config = config or Path.home() / '.ssh' / 'config'
    values = {}
    keys = []
    active = True
    try:
        lines = config.read_text(encoding='utf-8').splitlines()
    except FileNotFoundError:
        lines = []
    for line in lines:
        fields = shlex.split(re.sub(r'^\s*(\w+)\s*=\s*', r'\1 ', line), comments=True)
        if not fields:
            continue
        key, rest = fields[0].lower(), fields[1:]
        if key == 'host':
            hits = [p for p in rest if fnmatchcase(alias.lower(), p.lstrip('!').lower())]
            active = bool(hits) and not any(p.startswith('!') for p in hits)
            continue
        if key == 'match' or (active and key == 'include'):
            raise ValueError('Unsupported SSH configuration: ' + key)
        if not active:
            continue
        if key in ('proxycommand', 'proxyjump', 'localcommand', 'remotecommand'):
            if [x.lower() for x in rest] != ['none']:
                raise ValueError('Direct SSH required: ' + key)
        if key in ('hostname', 'port', 'user', 'identityfile', 'hostkeyalias',
                   'identitiesonly', 'userknownhostsfile', 'identityagent'):
            if len(rest) != 1 or not rest[0]:
                raise ValueError('Unsupported SSH value: ' + key)
            if key == 'identityfile':
                keys.append(os.path.expanduser(rest[0]))
            else:
                values.setdefault(key, rest[0])
    host = values.get('hostname', alias).replace('%h', alias)
    user = user or values.get('user', '')
    port = args[1] if len(args) == 3 else values.get('port', '22')
    if (not re.fullmatch(r'[\w.:][\w.:-]*', host, re.ASCII)
            or (user and not re.fullmatch(r'[\w.][\w.-]*', user, re.ASCII))
            or not re.fullmatch('[0-9]{1,5}', port) or not 1 <= int(port) <= 65535):
        raise ValueError('Invalid SSH endpoint')
    cmd = ['/usr/bin/ssh', '-F', 'none', '-T', '-s', '-p', port]
    for option in ('StrictHostKeyChecking=yes', 'BatchMode=yes', 'ProxyCommand=none',
                   'ClearAllForwardings=yes', 'UpdateHostKeys=no', 'ConnectTimeout=15',
                   'ServerAliveInterval=10', 'ServerAliveCountMax=3',
                   'PreferredAuthentications=publickey'):
        cmd.extend(['-o', option])
    for name in ('HostKeyAlias', 'IdentitiesOnly', 'UserKnownHostsFile', 'IdentityAgent'):
        if name.lower() in values:
            value = values[name.lower()]
            if any(c in value for c in '\\"\r\n\0'):
                raise ValueError('Invalid SSH value: ' + name)
            cmd.extend(['-o', name + '=' + ('"' + value + '"' if ' ' in value else value)])
    for key in keys:
        cmd.extend(['-i', key])
    return cmd + ['--', (user + '@' if user else '') + host, 'sftp']
