"""One-time provisioning from a manager's vault to one managed camera."""
import hmac
import json
import re

from flask import abort, session
from werkzeug.datastructures import MultiDict

from .credential_profiles import KINDS


def _consent(app, peer, cid, ticket, kind, row):
    # Bind the visible choice to this session, pairing, camera, editor and exact
    # version of this typed profile. No account material goes into HTML.
    scope = ['managed-copy-v1', session['sid'], peer['site'], peer['auth'], cid,
             ticket, kind, row]
    return hmac.digest(app.secret_key.encode(), json.dumps(scope, sort_keys=True).encode(),
                       'sha256').hex()


def offers(app, fed, peer, cid, ticket):
    return {kind: [dict(id=row['id'], name=row['name'], is_default=row['is_default'],
                        consent=_consent(app, peer, cid, ticket, kind, row))
                   for row in fed.db.profiles(kind).values()] for kind in KINDS}


def selections(app, fed, peer, cid, ticket, fields):
    """Reject conflicting fields and never infer a match by name or numeric ID."""
    form = MultiDict(fields)
    selected = {}
    for kind in KINDS:
        mode = form.get(kind + '_mode', '')
        consent = form.getlist('copy_' + kind)
        if len(form.getlist(kind + '_mode')) > 1:
            abort(400)
        if not mode.startswith('copy:'):
            if consent:
                abort(400)
            continue
        match = re.fullmatch(r'copy:([1-9][0-9]{0,17})', mode)
        manual = ('camera_user', 'camera_password') if kind == 'local' else ('tapo_password',)
        if not match or any(key in form for key in manual) or len(consent) != 1:
            abort(400)
        row = fed.db.profiles(kind).get(int(match[1]))
        if (not row or not consent[0].isascii()
                or not hmac.compare_digest(consent[0], _consent(app, peer, cid, ticket, kind, row))):
            abort(409)
        selected[kind] = row
    return selected


def individual(vault, fields, selected):
    """Called after confirmation and authorization on both sites. B re-encrypts
    the values under its own key via the normal individual-account form.
    """
    form = MultiDict(fields)
    for kind, row in selected.items():
        del form['copy_' + kind]
        form[kind + '_mode'] = 'individual'
        if kind == 'local':
            form['camera_user'] = vault.decrypt(row['username_enc'])
        field = 'camera_password' if kind == 'local' else 'tapo_password'
        form[field] = vault.decrypt(row['password_enc'])
    return list(form.items(multi=True))
