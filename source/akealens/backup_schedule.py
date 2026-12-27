"""Scheduled SMB configuration backups. All calendar calculations use site time."""
from contextlib import contextmanager
from datetime import datetime, timedelta
import json
import re
import secrets
import threading
import time

from durable_files import write_json
from . import nas

CONFIG = 'backup-settings.json'
NAME = re.compile(r'akealens-auto-\d{8}-\d{6}-[0-9a-f]{32}\.akeabackup')
DEFAULTS = dict(enabled=False, frequency='daily', weekday=0, clock='03:00', keep=14,
                require_encryption=True, encrypted=False)
PUBLIC = (*DEFAULTS, 'host', 'share', 'folder', 'revision')
EXPORTED = set(PUBLIC) | {'secret'}


def validate(config):
    if not isinstance(config, dict):
        raise ValueError
    if not all(isinstance(config.get(k), str) for k in ('host', 'share', 'folder', 'clock', 'revision', 'secret')):
        raise ValueError
    if not all(type(config.get(k)) is bool for k in ('enabled', 'encrypted', 'require_encryption')):
        raise ValueError
    if not (config['secret'] and re.fullmatch('[a-f0-9]{32}', config['revision'])
            and config.get('frequency') in ('daily', 'weekly')
            and type(config.get('weekday')) is int and 0 <= config['weekday'] <= 6
            and type(config.get('keep')) is int and 1 <= config['keep'] <= 365
            and re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', config['clock'], re.ASCII)
            and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}', config['host'])
            and len(config['folder']) <= 220):
        raise ValueError
    parts = [config['share']] + (config['folder'].split('/') if config['folder'] else [])
    if any(not re.fullmatch(r'[\w-][\w .()-]{0,100}\$?', s) or s.endswith(('.', ' ')) for s in parts):
        raise ValueError


def export_settings(settings):
    path = settings.data_dir / CONFIG
    if not path.exists():
        return None
    raw = json.loads(path.read_bytes())
    validate(raw)
    # Exclude the reusable backup password, publication journal and prune list.
    data = {k: raw[k] for k in EXPORTED}
    data.update(enabled=False, revision=secrets.token_hex(16))
    return json.dumps(data).encode()


def validate_settings(data):
    value = json.loads(data)
    validate(value)
    if value['enabled'] or set(value) != EXPORTED:
        raise ValueError


def password_from(form, old=None):
    value = form.get('backup_password', '')
    if value != form.get('confirmation', '') or (value and form.get('disable_encryption')):
        raise ValueError('mismatch')
    if value:
        return value
    if old and old['encrypted'] and not form.get('disable_encryption'):
        if not old.get('protected'):
            raise ValueError('needs_password')
        return None
    if form.get('confirm_clear') != '1':
        raise ValueError('confirm_clear')
    return ''


def most_recent_slot(cfg, now):
    """A wall-clock slot runs once even when the local clock repeats an hour."""
    wall = datetime.fromtimestamp(now)
    hour, minute = map(int, cfg['clock'].split(':'))
    slot = wall.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if slot > wall:
        slot -= timedelta(days=1)
    if cfg['frequency'] == 'weekly':
        slot -= timedelta(days=(slot.weekday() - cfg['weekday']) % 7)
    return slot


def destination(cfg):
    return tuple(cfg.get(k) for k in ('host', 'share', 'folder'))


def smb_credentials(archive, cfg):
    # Neither the backup password nor its vault ciphertext belongs in the SMB subprocess.
    return archive.credentials({k: cfg[k] for k in ('host', 'share', 'folder', 'secret', 'require_encryption')})


def failure(exc):
    return str(exc) if str(exc) in nas.ERRORS else 'backup_failed'


class Scheduler:
    """Single owner per installation. Never hold recorder locks across I/O."""

    def __init__(self, state):
        self.state = state
        self.settings = state['settings']
        self.path = self.settings.data_dir / CONFIG
        self.status = self.settings.data_dir / 'backup-status.json'
        self.spool = self.settings.data_dir / '.backup-outgoing'
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.thread = None
        self.running = False
        self.active = False
        self.cfg = {}
        self.record = {}
        self.load_error = False
        try:
            if self.path.exists():
                cfg = json.loads(self.path.read_bytes())
                validate(cfg)
                self.cfg = cfg
            if self.status.exists():
                saved = json.loads(self.status.read_bytes())
                if isinstance(saved, dict) and saved.get('revision') == self.cfg.get('revision'):
                    self.record = saved
        except (OSError, ValueError):
            self.load_error = True

    @contextmanager
    def exclusive(self):
        if not self.lock.acquire(False):
            raise ValueError('backup_busy')
        try:
            yield
        finally:
            self.lock.release()

    def _save(self, **changes):
        record = dict(self.record, revision=self.cfg.get('revision'), **changes)
        write_json(self.status, record)
        self.record = record

    def snapshot(self):
        cfg = self.cfg
        record = self.record
        view = dict(DEFAULTS, **{k: cfg[k] for k in PUBLIC if k in cfg})
        for k in ('last', 'manual', 'manual_encrypted', 'error', 'failed', 'retry'):
            view[k] = record.get(k)
        view['active'] = self.active or bool(record.get('queued'))
        view['paused'] = cfg.get('encrypted') and not cfg.get('protected')
        if self.load_error:
            view['error'] = 'backup_failed'
        if cfg.get('enabled'):
            slot = most_recent_slot(cfg, time.time())
            interval = 1 if cfg['frequency'] == 'daily' else 7
            view['next'] = record.get('retry') or (slot + timedelta(days=interval)).timestamp()
        return view

    def configure(self, form, *, test=False):
        """Copy an existing NAS credential only on an explicit reuse action."""
        old = self.cfg
        if form.get('revision', '') != old.get('revision', ''):
            raise ValueError('stale')
        cfg = dict(host=form.get('host', '').strip(), share=form.get('share', '').strip(),
                   folder=form.get('folder', '').strip(), frequency=form.get('frequency', 'daily'),
                   weekday=int(form.get('weekday', '0')), clock=form.get('clock', '03:00'),
                   keep=int(form.get('keep', '14')), revision=secrets.token_hex(16),
                   enabled=True, encrypted=False, require_encryption=bool(form.get('require_encryption')))
        vault = self.state['vault']
        archive = self.state['nas']
        if form.get('reuse'):
            video = archive.config
            if not cfg['folder'] or cfg['folder'].casefold() == video.get('folder', '').casefold():
                raise ValueError('separate')
            cfg.update(host=video['host'], share=video['share'], secret=video['secret'],
                       require_encryption=video.get('require_encryption', True))
        else:
            user = form.get('user', '').strip()
            password = form.get('password', '')
            if user and password and len(user) <= 255 and '\0' not in user and len(password) <= 1024:
                cfg['secret'] = vault.encrypt(json.dumps(dict(user=user, password=password)))
            elif not user and not password and old and destination(cfg) == destination(old):
                cfg['secret'] = old['secret']
            else:
                raise ValueError
        validate(cfg)
        if not test:
            value = password_from(form, old)
            cfg['encrypted'] = value != ''
            if cfg['encrypted']:
                cfg['protected'] = old['protected'] if value is None else vault.encrypt(value)
        nas.operation(smb_credentials(archive, cfg), 'probe')
        if test:
            return
        same = destination(old) == destination(cfg)
        rec = self.record
        new = dict(issued=rec.get('issued', []) if same else [], last=rec.get('last') if same else None,
                   manual=rec.get('manual'), manual_encrypted=rec.get('manual_encrypted'),
                   slot=most_recent_slot(cfg, time.time()).isoformat())
        write_json(self.path, cfg)
        self.cfg = cfg
        self.record = new
        self.load_error = False
        self._save()
        self._drop_spool()
        self._launch()

    def pause(self):
        cfg = dict(self.cfg, enabled=False, revision=secrets.token_hex(16))
        validate(cfg)
        write_json(self.path, cfg)
        self.cfg = cfg
        self._save(pending=None, retry=None, queued=False)
        self._drop_spool()
        self.wake.set()

    def request_run(self):
        if not self.cfg.get('enabled') or self.load_error:
            raise ValueError('backup_failed')
        self._save(queued=True, retry=None)
        self._launch()

    def start(self):
        self.running = True
        self._launch()

    def _launch(self):
        if self.running and self.cfg.get('enabled') and not self.load_error and not self.thread:
            self.thread = threading.Thread(target=self._run, name='smb-backup', daemon=True)
            self.thread.start()
        self.wake.set()

    def close(self):
        self.stop.set()
        self.wake.set()
        if self.thread:
            self.thread.join(2)

    def _run(self):
        while not self.stop.is_set():
            self.wake.clear()
            if self.lock.acquire(False):
                try:
                    self.step(time.time())
                except Exception:
                    self.load_error = True
                finally:
                    self.lock.release()
            self.wake.wait(30 if self.cfg.get('enabled') else None)

    def _drop_spool(self):
        if self.spool.is_dir() and not self.spool.is_symlink():
            for path in self.spool.iterdir():
                if NAME.fullmatch(path.name):
                    path.unlink(missing_ok=True)

    def step(self, now):
        from .backup import create_backup
        cfg, record = self.cfg, self.record
        if not cfg.get('enabled') or self.load_error or now < (record.get('retry') or 0):
            return
        slot = most_recent_slot(cfg, now).isoformat()
        if not record.get('queued') and not record.get('pending') and record.get('slot', '') >= slot:
            return
        self.active = True
        try:
            archive = self.state['nas']
            target = smb_credentials(archive, cfg)
            pending = record.get('pending')
            if self.spool.is_symlink():
                raise ValueError
            self.spool.mkdir(mode=0o700, exist_ok=True)
            if not pending:
                self._drop_spool()
                pending = datetime.fromtimestamp(now).strftime('akealens-auto-%Y%m%d-%H%M%S-')
                pending += secrets.token_hex(16) + '.akeabackup'
                self._save(pending=pending, queued=False, slot=slot)
            if not NAME.fullmatch(pending):
                raise ValueError
            path = self.spool / pending
            if path.is_symlink():
                raise ValueError
            if not path.exists():
                password = ''
                if cfg['encrypted']:
                    password = self.state['vault'].decrypt(cfg['protected'])
                    if not password:
                        raise ValueError
                create_backup(self.settings, path, password)
            # Existing SMB upload checks the entire staged file by readback.
            # A restart reuses the same immutable name and local bytes.
            digest = nas.operation(target, 'upload', key=pending, source=str(path), size=path.stat().st_size)
            issued = [*record.get('issued', []), [pending, digest]]
            self._save(issued=issued, pending=None, queued=False, last=time.time(),
                       error=None, failed=None, retry=None, attempts=0)
            path.unlink(missing_ok=True)
            while len(issued) > cfg['keep']:
                name, checksum = issued[0]
                if not NAME.fullmatch(name) or not re.fullmatch('[0-9a-f]{64}', checksum):
                    raise ValueError
                nas.operation(target, 'prune_backup', key=name, checksum=checksum)
                issued = issued[1:]
                self._save(issued=issued)
        except Exception as exc:
            retry = min(record.get('attempts', 0) + 1, 6)
            self._save(failed=time.time(), error=failure(exc), attempts=retry,
                       retry=now + min(1800, 60 * 2 ** (retry - 1)) if self.record.get('pending') else None,
                       queued=False)
        finally:
            self.active = False
