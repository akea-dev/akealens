"""Camera edits on the site that owns the camera, independent of the editor."""
import hmac
import json

from . import credential_ui
from .security import assert_public_host


STREAMS = ('stream1', 'stream2')


class StaleEdit(Exception):
    """The operator must review a fresh version before saving."""


class AccessDenied(Exception):
    """The administrator or delegated grant is no longer valid."""


def require_admin(authorize):
    user = authorize()
    if not user or user['role'] != 'admin':
        raise AccessDenied
    return user


def connection_version(secret, db, camera=None):
    # Include the named choices offered in the form. An administrator must
    # see a new default before a new camera silently starts following it.
    profiles = [db.profiles(kind) for kind in ('local', 'tapo')]
    fields = ('id', 'name', 'host', 'enabled', 'manually_disabled', 'username_enc', 'password_enc',
              'inherit_local', 'inherit_tapo', 'local_profile', 'tapo_profile')
    bound = [profiles, [camera[key] for key in fields] if camera else None,
             db.talk_secret(camera['id']) if camera else None]
    return hmac.digest(secret.encode(), json.dumps(bound, sort_keys=True).encode(), 'sha256').hex()


def check_version(secret, db, form, camera=None):
    if 'connection_version' in form and form.getlist('connection_version') != [connection_version(secret, db, camera)]:
        raise StaleEdit


def connection_data(state, form, camera=None):
    name, host = form.get('name', '').strip(), form.get('host', '').strip()
    stream = form.get('stream', camera['stream'] if camera else 'stream1')
    if not 1 <= len(name) <= 60:
        raise ValueError('Give the camera a name of up to 60 characters.')
    if stream not in STREAMS:
        raise ValueError('Choose stream1 or stream2.')
    if not camera or camera['host'] != host:
        assert_public_host(host, state['settings'].allow_private_hosts, state['resolver'])
    credentials = credential_ui.assignments(state['db'], state['vault'], form, camera)
    return dict(credentials, name=name, host=host, stream=stream)


def create(state, secret, form, authorize):
    """Resolve and validate first, then recheck the administrator and profiles under the access lock."""
    db = state['db']
    data = connection_data(state, form)
    with state['camera_access_lock']:
        require_admin(authorize)
        check_version(secret, db, form)
        cid = db.add_camera(0, data['name'], data['host'], 554, 2020, data['stream'],
                            data['username_enc'], data['password_enc'],
                            inherit_local=data['local_mode'] == 'default',
                            inherit_tapo=data['tapo_mode'] == 'default',
                            tapo_secret=data['tapo_secret'], local_profile=data['local_profile'],
                            tapo_profile=data['tapo_profile'],
                            save_local_default=form.get('save_local_default') == '1',
                            save_tapo_default=form.get('save_tapo_default') == '1')
    db.set_camera_status(cid, ptz_inverted=int(form.get('ptz_inverted') == '1'))
    return cid
