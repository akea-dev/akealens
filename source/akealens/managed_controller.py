"""Render the normal editor using the recording site's scoped model."""
import hmac
import time

from flask import abort, flash, jsonify, redirect, render_template, request, session, url_for

from . import managed_credentials
from .camera_info import device_error
from .camera_recording import RECORDING_KEYS
from .crypto import VaultError
from .federation_labels import labels
from .federation_transport import FederationError
from .i18n import language, t
from .managed_edge import OPERATIONS
from .runtime_settings import BY_KEY


def register(app, fed):
    @app.context_processor
    def management_index():
        sites = []
        camera_page = request.endpoint in ('cameras_index', 'camera_new', 'managed_new', 'managed_camera',
                                           'camera_view', 'camera_create', 'camera_update', 'camera_recording',
                                           'camera_test', 'camera_delete', 'camera_info')
        if camera_page and (app.current_user() or {}).get('role') == 'admin':
            with fed.lock:
                for peer in fed.config['out'].values():
                    if peer.get('mode') == 'managed':
                        cameras = list(fed._snapshot(peer).values())
                        sites.append(dict(id=peer['site'], name=peer['name'], cameras=cameras,
                                          status=fed.connection_status(peer['site'])))
        receipt = session.get('site_receipt')
        pending = next((s for s in sites if receipt and receipt['site'] == s['id']
                        and receipt['expires'] > time.time()), None)
        return dict(managed_sites=sites, local_site_name=fed.local_name, pending_site=pending)

    def manager(site):
        peer = fed.config['out'].get(site)
        if not peer or peer.get('mode') != 'managed':
            abort(403)
        return peer

    def send(peer, cid, operation, *, validate=None, **values):
        uid = app.current_user()['id']
        binding = hmac.digest(app.secret_key.encode(), str(session['sid']).encode(), 'sha256').hex()

        def guard():
            user = app.current_user(refresh=True)
            current = manager(peer['site'])
            if (not user or user['id'] != uid or user['role'] != 'admin'
                    or current['auth'] != peer['auth']):
                abort(403)
            allowed = ('purge' in fed.deletion_rights(current, 'admin', cid)
                       and fed.allowed(uid, peer['site'], cid, 'purge'))
            if operation == 'delete' and not allowed:
                abort(403)
            return allowed

        def before_send():
            guard()
            if validate:
                validate()

        payload = dict(op=operation, admin=True, actor=uid, binding=binding,
                       until=time.time()+120, purge=guard(), **values)
        if operation == 'recording':
            payload['language'] = language()
        result = fed.post(peer, cid, 'manage', payload, before_send=before_send)
        guard()
        return result

    def context(peer, cid):
        site = peer['site']
        try:
            item = send(peer, cid, 'view')
        except FederationError as error:
            abort(error.status)

        def destination(endpoint, **args):
            if endpoint in OPERATIONS.values():
                operation = next(k for k, v in OPERATIONS.items() if v == endpoint)
                purpose = 'tracking' if operation == 'device' and not args.get('_anchor') else operation
                return url_for('managed_edit', site=site, camera_id=cid, operation=operation,
                               edit=item['tickets'][purpose], _anchor=args.get('_anchor'))
            if endpoint == 'camera_view':
                return url_for('managed_camera', site=site, camera_id=cid, _anchor=args.get('_anchor'))
            if endpoint == 'live_ptz':
                return url_for('federation_ptz', site=site, camera_id=cid)
            if endpoint == 'setup_checks':
                return '#advanced'
            return url_for(endpoint, **args)

        ctx = dict(managed_site=dict(id=site, name=peer['name']), url_for=destination,
                   local_url=url_for, camera_account_username=lambda camera:'',
                   credential_profiles=lambda k:item['profiles'][k],
                   credential_mode=lambda cam,k:item['modes'][k],
                   connection_version=lambda camera=None:item['connection'])
        if request.method == 'GET' and item.get('credential_copy') is True:
            ticket = item['tickets']['connection' if cid else 'create']
            ctx['copy_profiles'] = managed_credentials.offers(app, fed, peer, cid, ticket)
        if cid:
            # These counts describe accounts on the recording site. Use the
            # viewer's language here, independent of the site's own locale.
            names = dict(labels(), delete=t('recording_delete'), purge=t('recording_purge'))
            rights = item['observations']['rights']
            rights['actions'] = [(key, names.get(key) or t(key), count)
                                 for key, _, count in rights['actions']]
            item['observations']['api'] = item['setup']['checks'].get(item['setup']['mode'])
            ctx.update(camera=item['camera'], setup=item['setup'], configured=item['setup']['configured'],
                       recording_version=lambda *_:item['recording'],
                       recording_form=lambda cam:([BY_KEY[k] for k in RECORDING_KEYS], item['defaults'],
                                                   item['pending'], item['current']),
                       camera_observations=lambda *_:(item['setup'],item['observations']),
                       camera_setup=lambda cam:item['setup'], camera_audio_state=lambda cid:item['audio'],
                       tapo_automation=lambda cam:item['automated'], storage_forecast=lambda *_:item['forecast'],
                       impact=item.get('impact'), affected_users=item.get('affected'),
                       users_losing_last_camera=lambda cid:[])
        return ctx

    @app.get('/federation/<site>/manage/cameras/new')
    @app.admin_required
    def managed_new(site):
        return render_template('camera_form.html', **context(manager(site), 0))

    @app.get('/federation/<site>/manage/cameras/<int:camera_id>')
    @app.admin_required
    def managed_camera(site, camera_id):
        return render_template('camera_view.html', **context(manager(site), camera_id))

    def recording_target(peer, cid, result):
        # Older sites only acknowledge the save. The overview renders the
        # current pause notice and retry button, even after a lost response.
        if result.get('probe_ok') is True or result.get('probe_skipped') is True:
            flash('camera_settings_saved', 'info')
            anchor = 'recording'
        else:
            anchor = 'overview'
        return url_for('managed_camera', site=peer['site'], camera_id=cid, _anchor=anchor)

    @app.post('/federation/<site>/manage/receipt')
    @app.admin_required
    def managed_receipt(site):
        receipt = session.get('site_receipt')
        if not receipt or receipt['site'] != site:
            abort(404)
        if request.form.get('dismiss') == 'yes':
            session.pop('site_receipt')
            return redirect(url_for('cameras_index'),303)
        peer = manager(site)
        try:
            result = send(peer, receipt['cid'], 'status', ticket=receipt['ticket'])
        except FederationError:
            result = {}
        if result.get('state') in ('completed', 'rejected', 'unverified'):
            session.pop('site_receipt')
            cid = result.get('created') or receipt['cid']
            if result['operation'] == 'device':
                verified = result['state'] == 'completed' and result.get('verified') is True
                flash('camera_info_saved' if verified else 'camera_info_unverified',
                      'success' if verified else 'warning')
                return redirect(url_for('managed_camera', site=site, camera_id=cid, _anchor='features'), 303)
            if result['operation'] == 'recording' and result['state'] == 'completed':
                fed.refresh(peer)
                return redirect(recording_target(peer, cid, result), 303)
            ok = result['state'] == 'completed' and result.get('probe_ok',True)
            flash('files_done' if ok else 'files_failed', 'success' if ok else 'warning')
            fed.refresh(peer)
            if cid and result['operation'] != 'delete':
                return redirect(url_for('managed_camera',site=site,camera_id=cid),303)
        return redirect(url_for('cameras_index'),303)

    @app.post('/federation/<site>/manage/cameras/<int:camera_id>/<operation>')
    @app.admin_required
    def managed_edit(site, camera_id, operation):
        peer = manager(site)
        if operation not in (*OPERATIONS, 'status'):
            abort(404)
        ticket = request.args.get('edit', '')
        review = request.headers.get('X-Review', '')
        fields = [(k,v) for k,v in request.form.items(multi=True) if k != 'csrf_token']

        def sources():
            return managed_credentials.selections(app, fed, peer, camera_id, ticket, fields)

        values, validate = fields, None
        if operation in ('create', 'connection') and sources():
            # A stale editor or revoked manager must not even send a stored
            # login. Check B before decrypting it, then recheck A at dispatch.
            try:
                check = send(peer, camera_id, 'check_copy', ticket=ticket,
                             host=request.form.get('host', '').strip())
                if check.get('ready') is not True:
                    abort(409)
                values = managed_credentials.individual(fed.vault, fields, sources())
                validate = sources
            except VaultError:
                return dict(error=t('The stored camera credentials cannot be read.')), 409
            except FederationError as error:
                return dict(error=t('camera_edit_stale' if error.status == 409 else
                                    'site_lan' if error.status == 400 else 'camera_info_failed')), error.status
        try:
            if operation == 'status':
                return jsonify(send(peer, camera_id, 'status', ticket=ticket))
            result = send(peer, camera_id, operation, ticket=ticket, review=review,
                          values=values, validate=validate)
        except FederationError as error:
            if error.status < 500:
                abort(error.status)
            # Never resubmit a command after losing its response.
            try:
                result = send(peer, camera_id, 'status', ticket=ticket)
            except FederationError:
                result = {}
            device_edit = operation == 'device' and request.form.get('action') == 'apply'
            if (device_edit and result.get('operation') == 'device' and result.get('state') == 'completed'
                    and result.get('verified') is True):
                # B verified the write, but the lost response contained the
                # new editor. A receipt alone cannot populate that form.
                return dict(verified=True, read_required=True, message=t('camera_info_recovered'))
            if device_edit and result.get('state') == 'unverified':
                return dict(error=t('camera_info_unverified'), verified=False), 409
            # A recorded rejection is final. Only unresolved writes need a later status check.
            rejected = (operation in ('create', 'recording') and result.get('operation') == operation
                        and result.get('state') == 'rejected' and result.get('http') in (400, 403, 404, 409))
            if not rejected and (result.get('state') != 'completed' or operation == 'device'):
                pending_edit = device_edit and result.get('state') in (None, 'uncertain', 'unknown')
                if (pending_edit or operation not in ('device','status')) and len(ticket) < 256:
                    # Keep only a signed receipt. No submitted fields, camera address or password.
                    session['site_receipt'] = dict(site=site,cid=camera_id,ticket=ticket,
                                                   expires=time.time()+1800)
                    if not review:
                        return redirect(url_for('cameras_index'),303)
                return dict(error=t('site_uncertain')), 503
            if not rejected:
                result['saved'] = True
        status = result.pop('http', 502)
        if status >= 400:
            if operation in ('create', 'connection') and 'form_error' in result:
                return dict(error=t(result['form_error'])), status
            if operation == 'device' and 'device_error' in result:
                return dict(error=device_error(result['device_error'], result.get('auth'))), status
            return dict(error=result.get('error') or t('camera_edit_stale' if status == 409
                                                       else 'camera_info_failed')), status
        if 'review' in result:
            return dict(review=result['review'], warning=peer['name'] + ' · ' + result['warning'])
        cid = result.get('created', camera_id)
        if operation in ('create','connection','disable','test','delete'):
            fed.refresh(peer)
        if operation == 'device' and review in ('tracking','device'):
            action = request.form.get('action')
            if action not in ('status','recovery','restart','sweep'):
                ctx = context(peer, cid)
                if 'auth' in result:
                    setup = ctx['setup']
                    check = setup['checks'].get(result['auth'])
                    if (not check or setup['mode'] != result['auth']
                            or check['at'] != result.get('checked')):
                        return dict(error=t('camera_edit_stale')), 409
                result['html'] = render_template('camera_info.html', data=result.pop('device_result',None),
                                                  **ctx)
            if 'next_edit' in result:
                result['next_edit'] = url_for('managed_edit',site=site,camera_id=cid,operation='device',
                                              edit=result['next_edit'])
            return result
        if operation == 'delete':
            return redirect(url_for('cameras_index'), 303)
        if operation == 'recording':
            target = recording_target(peer, cid, result)
            if review == 'camera':
                return dict(saved=True, target=target)
            return redirect(target, 303)
        if operation == 'test':
            flash('Connection OK. Recording is enabled.' if result.get('probe_ok')
                  else 'The connection test failed.', 'success' if result.get('probe_ok') else 'warning')
        elif operation == 'connection' and result.get('probe_ok') is False:
            flash('camera_recheck', 'warning')
        elif operation not in ('check','device'):
            flash('camera_settings_saved', 'info')
        anchor = {'connection':'connection','device':'camera-controls',
                  'check':'features','orientation':'features'}.get(operation, 'overview')
        target = url_for('managed_camera', site=site, camera_id=cid, _anchor=anchor)
        if review == 'camera':
            return dict(saved=True, target=target)
        return redirect(target, 303)
