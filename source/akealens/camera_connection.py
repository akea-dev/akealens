"""Review and save a camera's address, name and two independent logins."""
import hmac
import json
from dataclasses import dataclass

from itsdangerous import BadSignature, TimestampSigner

from . import camera_actions, credential_ui
from .camera_actions import StaleEdit, require_admin
from .credential_profiles import KINDS, same_account, same_secret


class CameraNotFound(Exception):
    """The camera is absent or unavailable to this user."""


@dataclass(frozen=True)
class Review:
    token: str
    name: str
    disruptive: bool
    detach_profile: str | None


@dataclass(frozen=True)
class Saved:
    name: str
    probe_ok: bool | None  # None when no check was recorded.


def _snapshot(db, secret, camera_id, form, authorize):
    actor = require_admin(authorize)
    camera = db.camera_for_user(actor['id'], camera_id)
    if camera is None:
        raise CameraNotFound
    if db.camera_deletion(camera_id):
        raise StaleEdit
    camera_actions.check_version(secret, db, form, camera)
    # Bind legacy forms without an explicit revision to the same camera,
    # account tokens and profile choices throughout validation and review.
    revision = form.get('connection_version') or camera_actions.connection_version(secret, db, camera)
    return camera, (revision, camera['stream'], camera['resume_after_check'])


def _review(secret, db, camera, revision, form, data, disruptive):
    detach = data['tapo_mode'] == 'individual' and (camera['inherit_tapo'] or camera['tapo_profile'])
    if not (disruptive or detach):
        if form.get('review'):
            raise StaleEdit
        return None
    signer = TimestampSigner(secret, salt='connection-change')
    submitted = {k: v for k, v in form.items() if k not in ('csrf_token', 'review')}
    digest = signer.get_signature(json.dumps([revision, submitted], sort_keys=True).encode())
    if approval := form.get('review'):
        try:
            if hmac.compare_digest(signer.unsign(approval, max_age=300), digest):
                return None
        except BadSignature:
            pass
    profile = db.profile('tapo', camera['inherit_tapo'], camera['tapo_profile']) if detach else None
    return Review(signer.sign(digest).decode(), camera['name'], disruptive, profile['name'] if profile else None)


def save(state, secret, camera_id, form, authorize, *, on_write=None) -> Review | Saved:
    """Resolve the address outside shared locks, then review or commit one edit."""
    db, vault = state['db'], state['vault']
    camera, revision = _snapshot(db, secret, camera_id, form, authorize)
    data = camera_actions.connection_data(state, form, camera)
    access_changed = data['host'] != camera['host'] or not same_account(vault, data, camera)
    connection_changed = access_changed or data['stream'] != camera['stream']
    with state['camera_access_lock']:
        with db._lock:
            fresh, current = _snapshot(db, secret, camera_id, form, authorize)
            if current != revision:
                raise StaleEdit
            preview = _review(secret, db, fresh, revision, form, data, connection_changed and bool(fresh['enabled']))
            if preview:
                return preview
            talk_changed = not same_secret(vault, db.talk_secret(camera_id), data['tapo_secret'])
            reassigned = any(fresh[f'{kind}_profile'] != data[f'{kind}_profile']
                             or bool(fresh[f'inherit_{kind}']) != (data[f'{kind}_mode'] == 'default')
                             for kind in KINDS)
            if connection_changed or talk_changed or reassigned or data['name'] != fresh['name']:
                db.save_connection(camera_id, data, connection_changed)
                if on_write:
                    on_write()
        if access_changed or talk_changed:
            credential_ui.revoke(state, [camera_id])

    probe_ok = None
    if connection_changed:
        checks = credential_ui.reconnect_results(
            state, [camera_id], invalidate=access_changed, before_save=lambda: require_admin(authorize))
        probe_ok, _ = checks[0]
    return Saved(data['name'], probe_ok)
