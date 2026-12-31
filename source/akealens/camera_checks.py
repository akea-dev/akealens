"""Operator-initiated checks on the camera's own site."""
from dataclasses import dataclass

from . import credential_ui
from .camera_actions import StaleEdit, require_admin
from .camera_evidence import check_ptz_profile
from .cameras import ProbeResult, safe_context


class CameraNotFound(Exception):
    """The camera is missing or unavailable to the administrator."""


class InvalidOrientation(Exception):
    """Select exactly one direction setting."""


@dataclass(frozen=True)
class ConnectionCheck:
    camera: dict
    probe: ProbeResult
    tested_at: float


def _camera(db, camera_id, authorize):
    actor = require_admin(authorize)
    camera = db.camera_for_user(actor['id'], camera_id)
    if camera is None:
        raise CameraNotFound
    if db.camera_deletion(camera_id):
        raise StaleEdit
    return camera


def test_connection(state, camera_id, authorize, *, setup=False, reactivate=False, validate_host=None):
    """Return the local diagnostics, or None if the camera changed during the test."""
    db = state['db']
    reactivate = reactivate and not setup
    with state['live_manager'].camera_lock(camera_id):
        camera = _camera(db, camera_id, authorize)
        if camera['manually_disabled'] and not reactivate:
            raise StaleEdit
        if validate_host:
            validate_host(camera['host'])
        fingerprint = db.check_fingerprint(camera, None, 'stream')

        def recheck():
            # Before optional Home discovery and again under the write lock.
            current = _camera(db, camera_id, authorize)
            if (current['manually_disabled'] != camera['manually_disabled']
                    or db.check_fingerprint(current, None, 'stream') != fingerprint):
                raise StaleEdit

        try:
            result, saved = credential_ui.check_connection(
                state, camera, activate=not setup, reactivate=reactivate, before_save=recheck)
            if not saved:
                return None
            current = _camera(db, camera_id, authorize)
        except StaleEdit:
            return None
        check = db.camera_checks(current, None).get('stream')
        if not check or check['ok'] != result.ok or (not setup and result.ok and not current['enabled']):
            return None
        return ConnectionCheck(current, result, check['at'])


def check_ptz(state, camera_id, authorize, *, validate_host=None):
    """Publish capability evidence only. A failed discovery leaves support unknown."""
    db = state['db']
    with state['live_manager'].camera_lock(camera_id):
        camera = _camera(db, camera_id, authorize)
        if camera['manually_disabled']:
            raise StaleEdit
        if validate_host:
            validate_host(camera['host'])
        try:
            ctx = safe_context(camera, state['vault'], state['settings'], resolver=state['resolver'])
            supported = check_ptz_profile(ctx)
        except Exception:
            # A timeout, incomplete XML or denied device access is inconclusive.
            supported = None
        with db._lock:
            _camera(db, camera_id, authorize)
            if not db.save_camera_check(camera, None, 'ptz', supported is not None, {'supported': supported}):
                raise StaleEdit
        return supported


def set_orientation(state, camera_id, authorize, *, values):
    """Change only the local direction mapping. Never send a camera command."""
    db = state['db']
    with db._lock:
        _camera(db, camera_id, authorize)
        if values not in (['0'], ['1']):
            raise InvalidOrientation
        db.set_camera_status(camera_id, ptz_inverted=int(values[0]))
