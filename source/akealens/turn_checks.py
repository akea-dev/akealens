"""Persist explicit local probes and administrator attestations independently."""
import hmac
import json
import os
import secrets
import threading
import time
from contextlib import contextmanager
from dataclasses import astuple

from .turn import setup_rows

PROBE_FAILURES = {'listener':'turn_check_listener_failed', 'allocation':'turn_check_allocation_failed',
                  'permission':'turn_check_permission_failed'}
MEDIA = {'hd':'turn_manual_hd', 'sd':'turn_manual_sd', 'audio':'turn_manual_audio',
         'talkback':'turn_manual_talkback'}


class TurnChecks:
    def __init__(self, state):
        self.state = state
        self.db = state['db']
        self.lock = threading.Lock()
        with self.lock:
            self._current()

    def fingerprint(self):
        cfg, settings = self.state['turn'], self.state['settings']
        values = settings.snapshot()
        parts = [
            astuple(cfg) if cfg else None, settings.public_url, settings.trusted_proxy_hops,
            os.getenv('TRUSTED_PROXY_IP'), os.getenv('PORT', '8080'), values['turn_enabled'],
            values['turn_tls_enabled'], values['turn_ttl_seconds'], values['go2rtc_enabled'], values['go2rtc_lan_ip'],
            settings.startup['go2rtc_enabled'], settings.startup['go2rtc_lan_ip'],
        ]
        return hmac.digest(settings.secret_key.encode(), json.dumps(parts).encode(), 'sha256').hex()

    def _current(self):
        record = self.db.read_turn_checks()
        fingerprint = self.fingerprint()
        if record.get('fingerprint') != fingerprint:
            record.update(fingerprint=fingerprint, revision=secrets.token_hex(16), pending=False)
            self.db.write_turn_checks(record)
        return record

    @contextmanager
    def settings_change(self):
        with self.lock:
            yield
            self._current()

    def available(self):
        return bool(self.state['turn'] and self.state['settings'].turn_enabled)

    def begin_probe(self):
        with self.lock:
            record = self._current()
            if not self.available():
                return None
            record['pending'] = True
            self.db.write_turn_checks(record)
            return record['revision']

    def finish_probe(self, revision, results):
        statuses = {key: results[key] for key in PROBE_FAILURES}
        if any(status not in ('ok', 'failed', 'untested') for status in statuses.values()):
            raise ValueError('Unexpected TURN probe status')
        with self.lock:
            record = self._current()
            if record['revision'] != revision or not self.available():
                return False
            record.update(pending=False, automated=dict(revision=revision, at=time.time(), results=statuses))
            self.db.write_turn_checks(record)
            return True

    def attest(self, revision, outcome, user, media):
        with self.lock:
            record = self._current()
            if not self.available() or record['revision'] != revision:
                return False
            if outcome == 'reset':
                record.pop('manual', None)
            else:
                record['manual'] = dict(revision=revision, at=time.time(), outcome=outcome,
                                        actor=user['display_name'], actor_id=user['id'], media=media)
            self.db.write_turn_checks(record)
            return True

    def page(self):
        with self.lock:
            record = self._current()
            available = self.available()
        rows = setup_rows(self.state)
        live = {row['key']: row['state'] for row in rows}
        automated = record.get('automated')
        manual = record.get('manual')
        for row in rows:
            key = row['key']
            if key in PROBE_FAILURES:
                if not available:
                    row.update(state='optional', detail=None)
                elif record.get('pending'):
                    row.update(state='stale', detail='turn_check_incomplete')
                elif automated and (automated['revision'] != record['revision']
                                    or live['gateway'] != 'ok' or live['peer'] != 'ok'):
                    row.update(state='stale', detail='turn_check_retest')
                elif automated:
                    status = automated['results'][key]
                    row.update(state=status, detail=PROBE_FAILURES[key] if status == 'failed' else None)
                if automated:
                    row['at'] = automated['at']
            elif key == 'external':
                if not available:
                    row.update(state='optional', detail=None)
                elif manual and manual['revision'] != record['revision']:
                    row.update(state='stale', detail='turn_check_retest')
                elif manual:
                    row.update(state=manual['outcome'], detail=None)
                if manual:
                    row.update(at=manual['at'], actor=manual['actor'],
                               media=[MEDIA[medium] for medium in manual['media']] if row['state'] == 'ok' else [])
        return rows, available, record['revision']
