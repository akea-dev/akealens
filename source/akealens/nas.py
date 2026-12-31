"""Local journal for finalized recordings. No network work under the archive lock."""

import hashlib
import hmac
import json
import logging
import os
import re
import select
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

from durable_files import write_json
from recording_activity import recording_id
from .application_log import history
from recording_validation import media_identity
from timeline_index import connect_index, indexed_media, discard_media
from timeline_metadata import file_key, metadata_path, read_metadata

log = logging.getLogger('akealens.storage')
READERS = threading.BoundedSemaphore(2)
CHILD = [sys.executable, '-B', '-m', 'akealens.smb_io']
OPTIONS = dict(
    cwd=Path(__file__).resolve().parents[1],
    stderr=subprocess.DEVNULL,
    env={k: os.environ[k] for k in ('PATH', 'PYTHONPATH', 'SYSTEMROOT') if k in os.environ},
)


def operation(cfg, op, **args):
    try:
        result = subprocess.run(
            CHILD,
            input=json.dumps(dict(cfg=cfg, op=op, **args)).encode(),
            stdout=subprocess.PIPE,
            timeout=15 if op in ('probe', 'capacity', 'remove', 'missing') else 900,
            **OPTIONS,
        )
    except subprocess.TimeoutExpired:
        raise OSError('nas_offline') from None
    if result.returncode:
        raise OSError(
            {3: 'nas_auth', 4: 'nas_full', 5: 'nas_invalid', 6: 'nas_encryption'}.get(
                result.returncode, 'nas_offline'
            )
        )
    return json.loads(result.stdout)


def download(cfg, key, size, start, length, *, check=None):
    if not READERS.acquire(False):
        raise OSError('nas_busy')
    try:
        with subprocess.Popen(CHILD, stdin=subprocess.PIPE, stdout=subprocess.PIPE, **OPTIONS) as proc:
            timer = threading.Timer(900, proc.kill)
            timer.daemon = True
            timer.start()
            try:
                proc.stdin.write(
                    json.dumps(
                        dict(cfg=cfg, op='read', key=key, size=size, start=start, length=length)
                    ).encode()
                )
                proc.stdin.close()
                while length:
                    amount = min(length, 128 * 1024)
                    if check is None:
                        block = proc.stdout.read(amount)
                    else:
                        # A stalled share must not monopolize the sole audio
                        # converter while a browser has already gone away.
                        while not select.select([proc.stdout], [], [], .25)[0]:
                            check()
                        block = proc.stdout.read1(amount)
                    if not block:
                        raise OSError('nas_offline')
                    length -= len(block)
                    yield block
            finally:
                timer.cancel()
                proc.kill()
    finally:
        READERS.release()


class NetworkArchive:
    def __init__(self, state):
        import queue

        self.state = state
        self.db = state['db']
        self.settings = state['settings']
        self.lock = state['archive_lifecycle_lock']
        self.inbox = queue.Queue(512)
        self.wake = threading.Event()
        self.stopping = threading.Event()
        self.worker = None
        self.deleting = False
        self.running = self.pressure = False
        self.used = 0
        self.details = {}
        self.last_error = self.checked = None
        self.backoff = 0
        row = self.db._one("SELECT value FROM application_meta WHERE key='nas'")
        self.config = json.loads(row['value']) if row else {'mode': 'local', 'days': 90}
        self.db.nas = self

    @property
    def active(self):
        return self.config['mode'] != 'local'

    def credentials(self, cfg):
        from .crypto import VaultError

        try:
            return dict(cfg, **json.loads(self.state['vault'].decrypt(cfg['secret'])))
        except (KeyError, ValueError, VaultError):
            raise OSError('nas_auth') from None

    def policy_revision(self, cfg):
        # Never include credentials or the address in the form token.
        key = self.settings.secret_key
        payload = json.dumps([cfg, self.settings.local_keep_days, self.settings.local_quota_gb,
                              self.settings.disk_min_free_gb], sort_keys=True).encode()
        return hmac.new(key.encode() if isinstance(key, str) else key, payload, hashlib.sha256).hexdigest()

    def configure(self, form, save, *, web=False):
        old = self.config
        if web and save and form.get('revision') != self.policy_revision(old):
            raise OSError('impact_stale')
        mode = form.get('mode')
        if mode == 'local' and save:
            cfg = dict(old, mode='local')
        else:
            host, share, folder, user = (form.get(k, '').strip() for k in ('host', 'share', 'folder', 'user'))
            days = int(form.get('days', old['days']))
            if (
                mode not in ('primary', 'backup', 'archive')
                or not 1 <= days <= 36500
                or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}', host)
                or not all(
                    re.fullmatch(r'[\w-][\w .()-]{0,100}\$?', x) and not x.endswith('.')
                    for x in ([share] + (folder.split('/') if folder else []))
                )
                or len(folder) > 220
                or len(user) > 255
                or '\x00' in user
            ):
                raise ValueError
            if mode == 'archive' and not 0 < self.settings.local_keep_days < days:
                raise OSError('nas_days_error')
            same = (host, share, folder) == tuple(old.get(k) for k in ('host', 'share', 'folder'))
            password = form.get('password')
            if not password and not user and same:
                secret = old['secret']
            elif user and password and len(password) <= 1024:
                secret = self.state['vault'].encrypt(json.dumps(dict(user=user, password=password)))
            else:
                raise ValueError
            for key in ('overflow', 'require_encryption'):
                if key in form and form[key] not in ('1', 'on', '0'):
                    raise ValueError(key)
            cfg = dict(
                host=host,
                share=share,
                folder=folder,
                secret=secret,
                mode=mode,
                days=days,
                overflow=old.get('overflow', False) if mode == 'primary' or 'overflow' not in form
                else form['overflow'] in ('1', 'on'),
                require_encryption=(form['require_encryption'] in ('1', 'on') if 'require_encryption' in form
                                    else not form.get('encryption_control') and old.get('require_encryption', 'secret' in old)),
                namespace=old.get('namespace') or uuid.uuid4().hex,
            )
            if web and save and form.get('confirm') != '1' and (
                mode != old['mode'] or not same or days < old['days']
                or (cfg['overflow'] and not old.get('overflow'))
            ):
                raise OSError('storage_confirm')
            if not same and self.db._one('SELECT 1 FROM nas_jobs LIMIT 1'):
                raise OSError('nas_locked')
            details = operation(self.credentials(cfg), 'probe')
            if not save:
                return details
        with self.lock:
            if web and form.get('revision') != self.policy_revision(self.config):
                raise OSError('impact_stale')
            if mode == 'archive' and not 0 < self.settings.local_keep_days < cfg['days']:
                raise OSError('nas_days_error')
            if (
                self.deleting
                or self.config is not old
                or (mode != 'local' and not same and self.db._one('SELECT 1 FROM nas_jobs LIMIT 1'))
            ):
                raise OSError('nas_locked')
            self.db._run("INSERT OR REPLACE INTO application_meta VALUES ('nas',?)", (json.dumps(cfg),))
            self.config = cfg
            if self.active:
                # Reconsider local-only backups if a longer NAS lifetime is requested.
                expiry = (date.today() - timedelta(days=cfg['days'])).isoformat()
                self.db._run(
                    "UPDATE nas_jobs SET status='waiting',checksum=NULL WHERE status='expired' AND day>=?",
                    (expiry,),
                )
            self.last_error = None
            self.backoff = 0
            self.pressure = False
            if self.active:
                self.details, self.checked = details, time.time()
                self.db._run('UPDATE nas_jobs SET retry=0 WHERE attempts>0')
                if self.running:
                    self.start()
            self.wake.set()

    def start(self):
        with self.lock:
            if self.stopping.is_set():
                return
            self.running = True
            if self.active and not self.worker:
                self.worker = threading.Thread(target=self.run, name='smb-storage', daemon=True)
                self.worker.start()

    def stop_for_restore(self):
        """No new SMB jobs. Let any in-flight transfer finish its DB update."""
        self.stopping.set()
        self.wake.set()
        with self.lock:
            return self.worker

    def notify(self, path):
        import queue

        if self.active:
            try:
                self.inbox.put_nowait(path)
                self.wake.set()
            except queue.Full:
                pass  # Timeline recovery offers the file again.

    def index(self, cid, uid):
        return self.settings.data_dir / 'users' / str(uid) / f'camera-{cid}' / 'timeline-index.sqlite3'

    def proof(self, path, cid, identity):
        with closing(connect_index(self.index(cid, path.parents[2].name), timeout=0.1)) as cache:
            media = indexed_media(cache, file_key(path), identity, read_metadata(path))
        if not media or not media.seconds:
            raise OSError('nas_invalid')
        return media

    def enqueue(self, path):
        from .media import NAME_RE

        if not path.is_file() or self.row(path):
            return
        cid = int(path.parent.parent.name.removeprefix('camera-'))
        camera = self.db.camera_by_id(cid)
        if not camera or not NAME_RE.fullmatch(path.name):
            return
        root = Path(self.settings.local_root) / str(camera['user_id']) / f'camera-{cid}'
        day = date.fromisoformat(path.parent.name.removeprefix('Tapo ')).isoformat()
        if path.parent != root / ('Tapo ' + day) or any(
            p.is_symlink() for p in (path, path.parent, root, root.parent)
        ):
            return
        stat = path.stat()
        identity = media_identity(stat)
        if stat.st_nlink != 1 or not self.index(cid, camera['user_id']).is_file():
            return
        try:
            self.proof(path, cid, identity)
        except OSError:
            return
        with self.lock:
            if (
                not self.active
                or self.db.camera_deletion(cid)
                or not self.db.camera_by_id(cid)
                or media_identity(path.stat()) != identity
            ):
                return
            key = f'akealens-{self.config["namespace"]}/camera-{cid}/{day}/{uuid.uuid4().hex}-{path.name}'
            self.db._run(
                """INSERT OR IGNORE INTO nas_jobs(path,camera,day,identity,object,size,status)
                            VALUES (?,?,?,?,?,?,'waiting')""",
                (str(path), cid, day, json.dumps(identity), key, stat.st_size),
            )

    def row(self, path):
        return self.db._one('SELECT * FROM nas_jobs WHERE path=?', (str(path),))

    def purge(self, path):
        from timeline_metadata import receipt_path

        self.db._run("UPDATE nas_jobs SET status='delete',retry=0 WHERE path=?", (str(path),))
        receipt_path(path).unlink(missing_ok=True)
        self.wake.set()

    def rules(self):
        cfg = self.config
        gb = 1024**3
        minimum = max(1, self.settings.disk_min_free_gb) * gb
        limit = self.settings.local_quota_gb * gb
        root = Path(self.settings.local_root)
        free = shutil.disk_usage(root if root.is_dir() else self.settings.data_dir).free
        margin = 1.2 if self.pressure else 1
        self.pressure = bool(
            cfg['mode'] in ('backup', 'archive') and cfg.get('overflow')
            and (free < minimum * margin or (limit and self.used >= limit * (0.9 if self.pressure else 1)))
        )
        keep = self.settings.local_keep_days
        cutoff = (date.today() - timedelta(days=keep)).isoformat() if keep else ''
        expiry = (date.today() - timedelta(days=cfg['days'])).isoformat()
        if cfg['mode'] == 'archive' and not 0 < keep < cfg['days']:
            raise OSError('nas_days_error')
        release = '9999' if self.pressure or cfg['mode'] == 'primary' else cutoff
        return release, expiry, cutoff

    def step(self):
        cfg = self.config
        if not self.active:
            return False
        release, expiry, cutoff = self.rules()
        transfer = release if cfg['mode'] == 'archive' else '9999'
        now = time.time()
        for status, before in [
            ('delete', '9999'),
            ('remote', expiry),
            ('copy', max(release, expiry)),
            # Overflow may only free space by moving a surviving copy to the NAS.
            ('expired', cutoff),
            ('waiting', transfer),
        ]:
            if not before:
                continue
            job = self.db._one(
                """SELECT * FROM nas_jobs WHERE status=? AND day<? AND retry<=?
                                  ORDER BY day,path LIMIT 1""",
                (status, before, now),
            )
            if job:
                break
        else:
            return False
        try:
            if cfg is not self.config:
                return False
            if (
                status == 'delete'
                or status in ('expired', 'remote')
                or (status == 'copy' and job['day'] < expiry)
            ):
                self.remove(cfg, job)
            else:
                self.upload(cfg, job)
            self.last_error = None
            return True
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.last_error = str(exc) if str(exc) in ERRORS else 'nas_invalid'
            history.event('storage','SMB operation failed',job['camera'],30,target='SMB',
                          clip=recording_id(Path(job['path']).name),reason=self.last_error)
            if self.last_error in ('nas_auth', 'nas_offline', 'nas_full'):
                self.backoff = now + (300 if self.last_error == 'nas_auth' else 30)
            delay = min(1800, 15 * 2 ** min(7, job['attempts']))
            self.db._run(
                """UPDATE nas_jobs SET attempts=attempts+1,retry=?,error=?
                            WHERE object=? AND status=?""",
                (now + delay, self.last_error, job['object'], status),
            )
            return False

    def _needs_original(self, cfg, job):
        return cfg['mode'] == 'backup' and job['status'] == 'copy' and job['day'] >= self.rules()[2]

    def verify(self, job, path, *, local=False):
        from timeline_metadata import archive_stat, receipt, receipt_path

        identity = tuple(json.loads(job['identity']))
        if any(p.is_symlink() for p in (path, *path.parents[:3])) or media_identity(
            path.stat() if local else archive_stat(path)
        ) != identity:
            raise OSError('nas_invalid')
        if local:
            # A previous expiry may have already cleared its receipt. Never
            # discard a conflicting one, even if the original still matches.
            marker = receipt_path(path)
            if marker.is_symlink() or (marker.exists() and tuple(receipt(path)['identity']) != identity):
                raise OSError('nas_invalid')

    def _restored_copy(self, cfg, job, path):
        """Rebind only a restored backup after matching both complete byte streams."""
        import stat
        from timeline_metadata import receipt, receipt_path

        key = 'restore_copy:' + job['object']
        if (job['status'] != 'copy' or not re.fullmatch('[0-9a-f]{64}', job['checksum'] or '')
                or not self.db._one('SELECT 1 FROM application_meta WHERE key=? AND value=?',
                                    (key, job['identity']))
                or any(p.is_symlink() for p in (path, *path.parents[:4]))):
            raise OSError('nas_invalid')
        previous = json.loads(job['identity'])
        before = path.stat()
        identity = media_identity(before)
        marker = receipt(path)
        if (not stat.S_ISREG(before.st_mode) or identity[2:] != tuple(previous[2:])
                or marker['identity'] not in (previous, list(identity))):
            raise OSError('nas_invalid')
        with open(path, 'rb', opener=lambda p, flags: os.open(p, flags | os.O_NOFOLLOW)) as src:
            if (media_identity(os.fstat(src.fileno())) != identity
                    or hashlib.file_digest(src, 'sha256').hexdigest() != job['checksum']):
                raise OSError('nas_invalid')
        # Upload reconciles an existing immutable final object by reading it
        # completely. If absent, it verifies the temporary copy before rename.
        checksum = operation(self.credentials(cfg), 'upload', source=str(path), key=job['object'],
                             size=job['size'], checksum=job['checksum'])
        with self.lock:
            current = path.stat()
            if (checksum != job['checksum'] or self.deleting or cfg is not self.config
                    or self.row(path) != job or media_identity(current) != identity
                    or current.st_ctime_ns != before.st_ctime_ns or receipt(path) != marker
                    or any(p.is_symlink() for p in (path, *path.parents[:4]))):
                raise OSError('nas_invalid')
            write_json(receipt_path(path), dict(marker, identity=identity))
            self.db._run("UPDATE nas_jobs SET identity=? WHERE object=? AND status='copy'",
                         (json.dumps(identity), job['object']))
            self.db._run('DELETE FROM application_meta WHERE key=?', (key,))
            self.state['invalidate_timeline_recording'](path)
            return self.row(path)

    def _verified_job(self, cfg, job, path):
        try:
            self.verify(job, path)
            return job
        except OSError as exc:
            if str(exc) != 'nas_invalid' or job['status'] != 'copy':
                raise
            return self._restored_copy(cfg, job, path)

    def upload(self, cfg, job):
        from timeline_metadata import receipt_path

        if self.deleting:
            return
        path = Path(job['path'])
        job = self._verified_job(cfg, job, path)
        if job['status'] == 'copy' and not path.is_file():
            if self._needs_original(cfg, job):
                # Pressure alone cannot prove an earlier intentional handoff.
                raise OSError('nas_invalid')
            # Interrupted between local unlink and the final database update.
            self.db._run(
                "UPDATE nas_jobs SET status='remote',attempts=0,error=NULL,retry=0 "
                "WHERE object=? AND status='copy'",
                (job['object'],),
            )
            return
        started = time.monotonic()
        checksum = operation(
            self.credentials(cfg),
            'upload',
            source=str(path),
            key=job['object'],
            size=job['size'],
            checksum=job['checksum'],
        )
        elapsed = time.monotonic()-started
        with self.lock:
            if self.deleting or cfg is not self.config or self.row(path) != job:
                return
            self.verify(job, path)
            identity = tuple(json.loads(job['identity']))
            media = self.proof(path, job['camera'], identity)
            write_json(
                receipt_path(path), dict(identity=identity, seconds=media.seconds, signature=media.signature)
            )
            self.db._run(
                """UPDATE nas_jobs SET status='copy',checksum=?,synced=?,attempts=0,error=NULL,retry=0
                            WHERE object=?""",
                (checksum, time.time(), job['object']),
            )
            history.event('storage','Clip uploaded',job['camera'],clip=recording_id(path.name),
                          target='SMB',duration=media.seconds,size=job['size'],elapsed=elapsed)
            release, expiry, cutoff = self.rules()
            if cfg['mode'] == 'backup' and job['day'] < expiry:
                release = cutoff
            if job['day'] < release:
                path.unlink(missing_ok=True)
                self.state['invalidate_timeline_recording'](path)
                self.used = max(0, self.used - job['size'])
                self.db._run("UPDATE nas_jobs SET status='remote' WHERE object=?", (job['object'],))

    def _missing_expiry_key(self, cfg, job, path):
        """Only reconcile a fully removed, previously verified RC1 recording."""
        from types import SimpleNamespace
        from .backup_catalog import validate_job
        from akealens_storage.base import sidecar_name
        from timeline_metadata import receipt_path

        camera = self.db.camera_by_id(job['camera'])
        if not camera or not re.fullmatch('[0-9a-f]{64}', job['checksum'] or ''):
            raise OSError('nas_invalid')
        if self._needs_original(cfg, job):
            # The original is still required. Its absence is not normal expiry.
            raise OSError('nas_invalid')
        validate_job(self.settings, dict(job, user_id=camera['user_id']), cfg['namespace'])
        for item in (path, receipt_path(path), metadata_path(path), path.with_name(sidecar_name(path.name))):
            try:
                item.lstat()
            except FileNotFoundError:
                continue
            raise OSError('nas_invalid')
        _, inode, size, modified = json.loads(job['identity'])
        return file_key(path, SimpleNamespace(st_ino=inode, st_size=size, st_mtime_ns=modified))

    def remove(self, cfg, job):
        from .integrity import mark_removal
        from akealens_storage.base import sidecar_name
        from timeline_metadata import receipt_path

        path = Path(job['path'])
        missing = False
        with self.lock:
            if self.deleting or self.config is not cfg or self.row(path) != job:
                return
            retain = self._needs_original(cfg, job)
            if job['status'] != 'delete':
                index = self.index(job['camera'], path.parents[2].name)
                try:
                    self.verify(job, path, local=retain)
                except FileNotFoundError:
                    self._missing_expiry_key(cfg, job, path)
                    missing = True
                else:
                    # Defer before destructive I/O if another writer is busy.
                    # Never hold the transaction across SMB or prune on outage.
                    if job['status'] != 'expired' and index.is_file():
                        with closing(connect_index(index, timeout=.1)) as cache:
                            cache.execute('BEGIN IMMEDIATE')
            self.deleting = True
        try:
            if retain:
                # A receipt can outlive its local original, especially after
                # restore. Check the surviving bytes outside the archive lock.
                with open(path, 'rb', opener=lambda p, flags: os.open(p, flags | os.O_NOFOLLOW)) as src:
                    if hashlib.file_digest(src, 'sha256').hexdigest() != job['checksum']:
                        raise OSError('nas_invalid')
                with self.lock:
                    if self.row(path) != job:
                        return
                    self.verify(job, path, local=True)
            if job['status'] != 'expired':
                if missing:
                    if operation(self.credentials(cfg), 'missing', key=job['object']) is not True:
                        raise OSError('nas_invalid')
                else:
                    operation(self.credentials(cfg), 'remove', key=job['object'])
            with self.lock:
                if self.row(path) != job:
                    return
                if missing:
                    key = self._missing_expiry_key(cfg, job, path)
                    # RC1 already removed the media and its receipt. A stale
                    # cache must not keep a confirmed dead job in backups.
                    try:
                        discard_media(index, [key])
                    except (OSError, sqlite3.Error):
                        log.warning('Could not prune expired SMB index for camera %s', job['camera'])
                    self.state['invalidate_timeline_recording'](path)
                elif job['status'] != 'delete':
                    self.verify(job, path, local=retain)
                    _, _, cutoff = self.rules()
                    if path.is_file() and cfg['mode'] == 'backup' and job['day'] >= cutoff:
                        receipt_path(path).unlink(missing_ok=True)
                        self.db._run(
                            """UPDATE nas_jobs SET status='expired',error=NULL,retry=0,attempts=0
                                        WHERE object=?""",
                            (job['object'],),
                        )
                        return
                    # An intervening writer can still race the preflight.
                    # Keep the proof until the exact index key is retired.
                    discard_media(index, [file_key(path)])
                    mark_removal(self.db, job['camera'], job['day'], path.name, read_metadata(path))
                    metadata_path(path).unlink(missing_ok=True)
                    path.with_name(sidecar_name(path.name)).unlink(missing_ok=True)
                    path.unlink(missing_ok=True)
                    receipt_path(path).unlink(missing_ok=True)
                    self.db._run('DELETE FROM recording_deletions WHERE path=?', (str(path),))
                    self.state['invalidate_timeline_recording'](path)
                self.db._run('DELETE FROM nas_jobs WHERE object=?', (job['object'],))
        finally:
            with self.lock:
                self.deleting = False

    def run(self):
        import queue

        try:
            while self.active and not self.stopping.is_set():
                self.wake.clear()
                if self.stopping.is_set():
                    break
                try:
                    for _ in range(32):
                        try:
                            path = self.inbox.get_nowait()
                        except queue.Empty:
                            break
                        self.enqueue(path)
                    if self.active and not self.stopping.is_set() and time.time() >= self.backoff:
                        if self.step():
                            continue
                        if (not self.stopping.is_set() and time.time() >= self.backoff
                                and time.time() - (self.checked or 0) > 600):
                            cfg = self.config
                            if self.active:
                                try:
                                    self.details = operation(self.credentials(cfg), 'capacity')
                                    self.checked = time.time()
                                    self.last_error = None
                                except OSError:
                                    self.details, self.checked = {}, None
                                    self.backoff = time.time() + 300
                                    raise
                    if not self.inbox.empty():
                        continue
                except Exception as exc:
                    self.last_error = str(exc) if str(exc) in ERRORS else 'nas_invalid'
                    log.warning('Network storage deferred (%s)', self.last_error)
                self.wake.wait(30)
        finally:
            with self.lock:
                self.worker = None
                if self.active and not self.stopping.is_set():
                    self.start()

    def reader(self, path):
        job = self.row(path)
        if not job or job['status'] not in ('remote', 'copy'):
            raise OSError('nas_invalid')
        cfg = self.config
        return self.credentials(cfg), self._verified_job(cfg, job, path)

    def stage(self, path, target, reserve, *, check=None):
        cfg, job = self.reader(path)
        digest = hashlib.sha256()
        options = {'check': check} if check is not None else {}
        with (
            closing(download(cfg, job['object'], job['size'], 0, job['size'], **options)) as chunks,
            target.open('xb') as f,
        ):
            for chunk in chunks:
                # download() checks while waiting. Also stop a continuously flowing transfer.
                if check is not None:
                    check()
                if shutil.disk_usage(target.parent).free < reserve() + len(chunk):
                    raise OSError('nas_full')
                digest.update(chunk)
                f.write(chunk)
        if digest.hexdigest() != job['checksum']:
            raise OSError('nas_invalid')

    def snapshot(self):
        from .pending import size_label

        cfg = self.config
        result = {k: v for k, v in cfg.items() if k not in ('secret', 'namespace')}
        result['revision'] = self.policy_revision(cfg)
        result['require_encryption'] = cfg.get('require_encryption', 'secret' in cfg)
        if 'secret' not in cfg:
            return result
        row = self.db._one("""SELECT count(*) AS total,
            count(CASE WHEN status IN ('copy','remote') THEN 1 END) AS stored,
            count(CASE WHEN status IN ('waiting','delete') THEN 1 END) AS pending,
            min(CASE WHEN status='waiting' THEN day END) AS oldest,
            sum(CASE WHEN status='waiting' THEN size ELSE 0 END) AS bytes,
            count(error) AS failed, max(error) AS error, max(synced) AS synced FROM nas_jobs""")
        result.update(
            row,
            pressure=self.pressure,
            security=self.details,
            free=size_label(self.details.get('free')) or '–',
        )
        try:
            root = Path(self.settings.local_root)
            available = shutil.disk_usage(root if root.is_dir() else self.settings.data_dir).free
            available -= max(1, self.settings.disk_min_free_gb) * 1024**3
            if self.settings.local_quota_gb:
                available = min(available, self.settings.local_quota_gb * 1024**3 - self.used)
            result['headroom'] = size_label(max(0, available))
        except OSError:
            result['headroom'] = '–'
        result['error'] = self.last_error or row['error']
        result['checked'] = datetime.fromtimestamp(self.checked).strftime('%H:%M') if self.checked else '–'
        result['synced'] = (
            datetime.fromtimestamp(row['synced']).strftime('%Y-%m-%d %H:%M') if row['synced'] else '–'
        )
        result['bytes'] = size_label(row['bytes'] or 0)
        return result


ERRORS = (
    'impact_stale',
    'storage_confirm',
    'nas_encryption',
    'nas_invalid',
    'nas_offline',
    'nas_full',
    'nas_auth',
    'nas_days_error',
    'nas_locked',
)


def register(app):
    from flask import abort, request, flash, redirect, jsonify
    from .i18n import t

    state = app.extensions['akealens']
    manager = state['nas'] = NetworkArchive(state)
    state['exports'].nas = manager
    state['timeline_indexer'].discover = manager.notify
    app.jinja_env.globals['network_storage'] = manager.snapshot

    @app.post('/settings/storage/smb')
    @app.admin_required
    def storage_smb():
        if (request.form.getlist('action') not in (['save'], ['test'])
                or any(len(v) > 1 for _, v in request.form.lists())):
            abort(400)
        test = request.form['action'] == 'test'
        try:
            details = manager.configure(request.form, not test, web=True)
            msg, ok = 'nas_test_ok' if test else 'nas_saved', True
        except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
            msg, ok = str(exc) if str(exc) in ERRORS else 'nas_invalid', False
        if test and request.accept_mimetypes.best == 'application/json':
            message = t(msg)
            if ok:
                label = t('nas_secure' if details['encrypted'] else 'nas_clear')
                message += f' SMB {details["dialect"]} · {label}'
            return jsonify(message=message, ok=ok, security=details if ok else None)
        flash(msg, 'success' if ok else 'danger')
        return redirect('/settings/storage?tab=settings#nas')
