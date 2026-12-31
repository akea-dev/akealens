"""Operator-initiated checks on the camera's own site."""
from dataclasses import dataclass

from . import credential_ui
from .camera_actions import StaleEdit, require_admin
from .cameras import ProbeResult


class CameraNotFound(Exception):
    """The camera is missing or unavailable to the administrator."""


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
