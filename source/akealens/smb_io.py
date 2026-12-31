"""One bounded SMB operation per child. No credentials in argv, logs or paths."""

import hashlib
import ipaddress
import json
import logging
import ntpath
import os
import socket
import sys
import uuid

CHUNK = 256 * 1024


class EncryptionRequired(Exception):
    pass


def private_address(host):
    addresses = {r[4][0] for r in socket.getaddrinfo(host, 445, socket.AF_INET, socket.SOCK_STREAM)}
    allowed = [ipaddress.ip_network(s) for s in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')]
    if not addresses or not all(any(ipaddress.ip_address(a) in n for n in allowed) for a in addresses):
        raise ValueError('private IPv4 required')
    return sorted(addresses)[0]


def digest(stream):
    h = hashlib.sha256()
    for chunk in iter(lambda: stream.read(CHUNK), b''):
        h.update(chunk)
    return h.hexdigest()


def execute(cfg, op, key='', source=None, size=0, checksum=None, start=0, length=0):
    from functools import partial
    from types import SimpleNamespace
    import smbclient
    from smbprotocol.connection import Connection

    address = private_address(cfg['host'])
    if not cfg['user'].strip() or not cfg['password']:
        raise PermissionError
    # Negotiate once before authentication. Never fall back after an error.
    os.environ['LM_COMPAT_LEVEL'] = '5'
    client = smbclient.ClientConfig(skip_dfs=True)
    conn = Connection(client.client_guid, address, 445, require_signing=True)
    try:
        conn.connect(timeout=5)
    except ValueError as exc:
        # DirectTcp wraps a failed socket connection in ValueError.
        if isinstance(exc.__cause__, OSError):
            raise ConnectionError from exc
        raise
    dialect = {0x202: '2.0.2', 0x210: '2.1', 0x300: '3.0', 0x302: '3.0.2', 0x311: '3.1.1'}.get(conn.dialect)
    if not dialect:
        raise ValueError('unsupported dialect')
    if cfg.get('require_encryption', True) and not conn.supports_encryption:
        raise EncryptionRequired
    # Reuse that exact connection in smbclient. Session.connect rejects guest/null
    # sessions when signing or encryption is required, including server guest mapping.
    options = dict(
        connection_cache={f'{address}:445': conn},
        require_signing=True,
        encrypt=True if conn.supports_encryption else None,
        connection_timeout=5,
        auth_protocol='ntlm',
    )
    session = smbclient.register_session(address, username=cfg['user'], password=cfg['password'], **options)
    if session.connection is not conn or not session.session_key:
        raise PermissionError
    if options['encrypt'] and not session.encrypt_data:
        raise EncryptionRequired
    if not session.encrypt_data and not session.signing_required:
        raise PermissionError
    details = dict(
        dialect=dialect, encrypted=bool(session.encrypt_data), signed=bool(session.signing_required)
    )
    smb = SimpleNamespace(
        **{
            name: partial(getattr(smbclient, name), **options)
            for name in ('stat_volume', 'open_file', 'remove', 'rename', 'makedirs', 'stat')
        }
    )
    root = ntpath.join('\\\\' + address + '\\' + cfg['share'], cfg['folder'])
    if op == 'capacity':
        return dict(details, free=smb.stat_volume(root).caller_available_size)
    if op == 'probe':
        name = ntpath.join(root, 'akealens-test-' + uuid.uuid4().hex)
        with smb.open_file(name + '.part', 'xb') as out:
            out.write(b'Akealens')
        try:
            smb.rename(name + '.part', name)
            with smb.open_file(name, 'rb') as f:
                if f.read(9) != b'Akealens':
                    raise OSError('verification')
        finally:
            for candidate in (name + '.part', name):
                try:
                    smb.remove(candidate)
                except OSError as exc:
                    if exc.errno != 2:
                        raise
        try:
            return dict(details, free=smb.stat_volume(root).caller_available_size)
        except OSError:
            return dict(details, free=None)

    target = ntpath.join(root, *key.split('/'))
    if op == 'missing':
        # Reconcile interrupted expiry without deleting anything. A missing
        # share or day directory is not evidence about this particular clip.
        smb.stat(ntpath.dirname(target))
        for candidate in (target, target + '.part'):
            try:
                smb.stat(candidate)
                return False
            except OSError as exc:
                if exc.errno != 2:
                    raise
        return True
    if op == 'prune_backup':
        from .backup_schedule import NAME
        if not NAME.fullmatch(key) or not checksum:
            raise ValueError('unmanaged backup')
        try:
            with smb.open_file(target, 'rb') as f:
                if digest(f) != checksum:
                    raise ValueError('replaced backup')
            smb.remove(target)
        except OSError as exc:
            if exc.errno != 2:
                raise
        return True
    if op == 'remove':
        for candidate in (target + '.part', target):
            try:
                smb.remove(candidate)
            except OSError as exc:
                if exc.errno != 2:
                    raise
        return True
    if op == 'read':
        with smb.open_file(target, 'rb') as f:
            if f.seek(0, 2) != size:
                raise ValueError('size')
            f.seek(start)
            while length:
                data = f.read(min(length, CHUNK))
                if not data:
                    raise OSError('short read')
                sys.stdout.buffer.write(data)
                length -= len(data)
        return None

    if op != 'upload':
        raise ValueError('operation')
    smb.makedirs(ntpath.dirname(target), exist_ok=True)
    try:
        existing = smb.stat(target).st_size
    except OSError as exc:
        if exc.errno != 2:
            raise
        existing = None
    # Reconcile a rename completed before a crash. Never replace a final object.
    part = target + '.part'
    with open(source, 'rb', opener=lambda p, flags: os.open(p, flags | os.O_NOFOLLOW)) as src:
        if existing is None:
            h = hashlib.sha256()
            with smb.open_file(part, 'wb') as out:
                for chunk in iter(lambda: src.read(CHUNK), b''):
                    h.update(chunk)
                    out.write(chunk)
            expected = h.hexdigest()
        else:
            expected = digest(src)
    check = part if existing is None else target
    with smb.open_file(check, 'rb') as f:
        if digest(f) != expected or f.tell() != size or (checksum and checksum != expected):
            raise ValueError('verification')
    if existing is None:
        smb.rename(part, target)
    if smb.stat(target).st_size != size:
        raise ValueError('publication')
    return expected


def main():
    logging.disable(logging.CRITICAL)
    try:
        data = json.load(sys.stdin)
        result = execute(**data)
        if data['op'] != 'read':
            print(json.dumps(result))
        sys.stdout.flush()
        return 0
    except EncryptionRequired:
        return 6
    except Exception as exc:
        from smbprotocol.exceptions import LogonFailure, AccessDenied, DiskFull

        if (
            isinstance(exc, (LogonFailure, AccessDenied, PermissionError))
            or getattr(exc, 'errno', None) == 13
        ):
            return 3
        if isinstance(exc, DiskFull) or getattr(exc, 'errno', None) == 28:
            return 4
        if isinstance(exc, (ValueError, FileNotFoundError)):
            return 5
        return 2


if __name__ == '__main__':
    # A stuck SMB disconnect must not hold the caller after a completed operation.
    os._exit(main())
