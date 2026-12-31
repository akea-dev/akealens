"""Camera recording edits. Keep source selection and policy in one reviewed change."""
import hmac
import json
from dataclasses import dataclass

from itsdangerous import BadSignature, TimestampSigner

from . import credential_ui
from .camera_actions import STREAMS, StaleEdit, require_admin
from .runtime_settings import BY_KEY, validate


RECORDING_KEYS = ('motion_events', 'motion_pre_seconds', 'motion_post_seconds')
POLICIES = {'IsMotion': 'recording_policy_all_motion', 'IsPeople': 'recording_policy_people_only',
            'Continuous': 'recording_policy_continuous'}


class InvalidRecording(ValueError):
    """The submitted fields are inconsistent or outside the supported range."""


class CameraNotFound(Exception):
    """The camera is absent or unavailable to this user."""


@dataclass(frozen=True)
class Review:
    token: str
    name: str
    quality: tuple[str, str] | None
    changes: tuple[tuple[str, object, object, object], ...]


@dataclass(frozen=True)
class Saved:
    name: str
    probe_ok: bool | None  # None when no connection result was recorded.


def version(secret, camera, defaults):
    """An opaque edit stamp. Exclude volatile activity and unrelated defaults."""
    source = {k: camera[k] for k in ('id', 'name', 'host', 'stream', 'enabled', 'manually_disabled',
                                    'resume_after_check', 'username_enc', 'password_enc', 'recording')}
    system = {key: defaults[key] for key in (*RECORDING_KEYS, 'native_audio')}
    return hmac.digest(secret.encode(), json.dumps([source, system], sort_keys=True).encode(), 'sha256').hex()


def parse(form, defaults, audio_only=False):
    def field(key):
        if len(form.getlist(key)) > 1:
            raise InvalidRecording
        return form.get(key)

    changes = {}
    audio = field('native_audio')
    if audio is not None or audio_only:
        if audio not in ('inherit', '0', '1'):
            raise InvalidRecording
        changes['native_audio'] = None if audio == 'inherit' else int(audio)
    stream = field('stream')
    if stream is not None and stream not in STREAMS:
        raise InvalidRecording
    for key in RECORDING_KEYS:
        raw, inherit = field(key), field('inherit_' + key)
        if raw is None and inherit is None:
            continue
        if defaults['motion_events'] == 'Continuous':
            raise StaleEdit
        if inherit is not None:
            if inherit != '1' or key == 'motion_events' or raw is not None:
                raise InvalidRecording
            changes[key] = None
        elif raw == '' and (key == 'motion_events' or 'recording_version' not in form):
            # The older event-only form also used empty timing values for inheritance.
            changes[key] = None
        else:
            if key == 'motion_events' and raw not in POLICIES:
                raise InvalidRecording
            try:
                changes[key] = validate(BY_KEY[key], raw)
            except ValueError:
                raise InvalidRecording
    if (not changes and stream is None) or (audio_only and (stream or len(changes) > 1)):
        raise InvalidRecording
    return stream, changes


def review(secret, revision, camera, defaults, stream, changes, approval):
    """Review only active interruptions, binding the answer to every submitted change."""
    quality = stream and stream != camera['stream']
    old = camera['recording']
    new = {k: v for k, v in {**old, **changes}.items() if v is not None}
    audio = old.get('native_audio', defaults['native_audio']) != new.get('native_audio', defaults['native_audio'])
    if not camera['enabled'] or not (quality or audio):
        return None
    signer = TimestampSigner(secret, salt='camera-recording')
    digest = signer.get_signature(json.dumps([revision, stream, changes], sort_keys=True).encode())
    if approval:
        try:
            if hmac.compare_digest(signer.unsign(approval, max_age=300), digest):
                return None
        except BadSignature:
            pass
        raise StaleEdit
    edits = tuple((k, old.get(k), v, defaults[k]) for k, v in changes.items() if old.get(k) != v)
    return Review(signer.sign(digest).decode(), camera['name'],
                  (camera['stream'], stream) if quality else None, edits)


def save(state, secret, camera_id, form, authorize, *, require_version=True, audio_only=False,
         on_write=None) -> Review | Saved:
    """Review or commit one recording edit. Authorize again before publishing a slow check."""
    db, settings = state['db'], state['settings']
    with state['camera_access_lock'], settings.lock, db._lock:
        actor = require_admin(authorize)
        camera = db.camera_for_user(actor['id'], camera_id)
        if camera is None:
            raise CameraNotFound
        if db.camera_deletion(camera_id):
            raise StaleEdit
        defaults = settings.snapshot()
        stream, changes = parse(form, defaults, audio_only)
        revision = version(secret, camera, defaults)
        if ((require_version or stream or 'recording_version' in form)
                and form.getlist('recording_version') != [revision]):
            raise StaleEdit
        if stream == camera['stream']:
            stream = None
        preview = review(secret, revision, camera, defaults, stream, changes, form.get('review'))
        if preview:
            return preview
        previous = camera['recording'].get('native_audio', defaults['native_audio'])
        target = changes.get('native_audio', previous)
        format_changed = previous != (defaults['native_audio'] if target is None else target)
        written = db.save_recording_options(camera_id, changes, stream=stream)
        if written and on_write:
            on_write()

    # Draining and probing must never hold the shared locks above.
    probe_ok = None
    if stream and (camera['enabled'] or camera['resume_after_check']):
        checks = credential_ui.reconnect_results(
            state, [camera_id], invalidate=False, before_save=lambda: require_admin(authorize))
        probe_ok, _ = checks[0]
    elif format_changed and camera['enabled'] and (supervisor := state.get('supervisor')):
        supervisor.wake.set()
    return Saved(camera['name'], probe_ok)
