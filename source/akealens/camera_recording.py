"""Camera recording edits. Keep source selection and policy in one reviewed change."""
import hmac
import json

from flask import abort
from itsdangerous import BadSignature, TimestampSigner

from .camera_actions import STREAMS
from .i18n import t
from .runtime_settings import BY_KEY, validate


RECORDING_KEYS = ('motion_events', 'motion_pre_seconds', 'motion_post_seconds')
POLICIES = {'IsMotion': 'recording_policy_all_motion', 'IsPeople': 'recording_policy_people_only',
            'Continuous': 'recording_policy_continuous'}


def version(secret, camera, defaults):
    """An opaque edit stamp. Exclude volatile activity and unrelated defaults."""
    source = {k: camera[k] for k in ('id', 'name', 'host', 'stream', 'enabled', 'manually_disabled',
                                    'resume_after_check', 'username_enc', 'password_enc', 'recording')}
    system = {key: defaults[key] for key in (*RECORDING_KEYS, 'native_audio')}
    return hmac.digest(secret.encode(), json.dumps([source, system], sort_keys=True).encode(), 'sha256').hex()


def parse(form, defaults, audio_only=False):
    def field(key):
        if len(form.getlist(key)) > 1:
            abort(400)
        return form.get(key)

    changes = {}
    audio = field('native_audio')
    if audio is not None or audio_only:
        if audio not in ('inherit', '0', '1'):
            abort(400)
        changes['native_audio'] = None if audio == 'inherit' else int(audio)
    stream = field('stream')
    if stream is not None and stream not in STREAMS:
        abort(400)
    for key in RECORDING_KEYS:
        raw, inherit = field(key), field('inherit_' + key)
        if raw is None and inherit is None:
            continue
        if defaults['motion_events'] == 'Continuous':
            abort(409)
        if inherit is not None:
            if inherit != '1' or key == 'motion_events' or raw is not None:
                abort(400)
            changes[key] = None
        elif raw == '' and (key == 'motion_events' or 'recording_version' not in form):
            # The older event-only form also used empty timing values for inheritance.
            changes[key] = None
        else:
            if key == 'motion_events' and raw not in POLICIES:
                abort(400)
            try:
                changes[key] = validate(BY_KEY[key], raw)
            except ValueError:
                abort(400)
    if (not changes and stream is None) or (audio_only and (stream or len(changes) > 1)):
        abort(400)
    return stream, changes


def describe(key, value, defaults):
    actual = defaults[key] if value is None else value
    if key == 'motion_events':
        label = t(POLICIES[actual])
    elif key == 'native_audio':
        label = 'MOV / G.711' if actual else 'MP4 / AAC'
    else:
        label = f'{actual} s'
    return f"{t('camera_system_default')} ({label})" if value is None else label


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
        abort(409)
    summary = [camera['name']]
    if quality:
        summary.append(f"{t('Video quality')} · {camera['stream']} → {stream}")
    for key, value in changes.items():
        if old.get(key) != value:
            summary.append(f"{t('setting_' + key)} · {describe(key, old.get(key), defaults)} → {describe(key, value, defaults)}")
    summary.append(t('impact_camera' if quality else 'camera_audio_change'))
    return dict(review=signer.sign(digest).decode(), warning='\n'.join(summary))
