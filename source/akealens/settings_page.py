"""Central settings navigation; server-wide settings remain administrator only. No arbitrary environment or command editor."""
from .runtime_settings import INTEGRITY_DEFAULT
import sqlite3
from itsdangerous import URLSafeTimedSerializer, BadSignature
from .application_log import camera_label, history
from .impact import STORAGE, effects, estimate
import time
from flask import jsonify, abort, flash, redirect, render_template, request, url_for
from .runtime_settings import FIELDS, RESTART_KEYS, validate


def register(app):
    state = app.extensions['akealens']
    settings, db, vault = state['settings'], state['db'], state['vault']

    @app.get('/settings')
    @app.admin_required
    def settings_page():
        state = app.extensions['akealens']
        tab = request.args.get('tab') or 'normal'
        legacy = {'cameras': 'cameras_index', 'storage': 'storage_page',
                  'users': 'admin', 'checks': 'setup_checks'}
        if tab in legacy:
            return redirect(url_for(legacy[tab]))
        if tab not in ('normal','advanced'): abort(404)
        group = tab
        values = settings.snapshot()
        supervisor = state.get('supervisor')
        return render_template('settings.html',
                               now=time.time(), group=group, fields=[f for f in FIELDS if f.group==group],
                               values=values, explicit_env=settings.explicit_env, defaults=settings.defaults, load_error=settings.load_error,
                               recorder_state=supervisor.configuration_state() if supervisor else None,
                               credential_states={kind: (bool(db.credential_default(kind)), db.inherited_camera_names(kind))
                                                  for kind in ('local', 'tapo')},
                               credential_sources=db.all_cameras(), talk_secret=db.talk_secret,
                               separate_turn_host=bool(state['turn'] and state['turn'].separate_turn_host),
                               turn_configured=bool(state["turn"]), turn_host=state["turn"].turn_host if state["turn"] else None,
                               restart_pending=any(values[k]!=settings.startup[k] for k in RESTART_KEYS))

    @app.get('/diagnostics/logs')
    @app.admin_required
    def application_logs():
        from flask import Response
        from datetime import datetime, timezone
        export = bool(request.args.get('txt'))
        page = history.page(0 if export else request.args.get('after',0,type=int),request.args,export)
        rows = page if export else page['rows']
        ids = {row[4] for row in rows if row[4]}
        names = {c['id']: camera_label(c['name']) for c in db._all('SELECT id,name FROM cameras')
                 if c['id'] in ids} if ids else {}
        if export:
            def lines():
                for _,ts,level,component,cid,message,_ in rows:
                    stamp = datetime.fromtimestamp(ts,timezone.utc).isoformat(timespec='milliseconds')
                    camera = f"#{cid} {names.get(cid,'')}".rstrip() if cid else '-'
                    yield f"{stamp} {level} {component} {camera} {message}\n"
            response = Response(lines(), mimetype='text/plain')
            response.headers['Content-Disposition'] = 'attachment; filename=akealens.txt'
        else:
            response = jsonify(dict(page,camera_names=names))
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.post('/diagnostics/options')
    @app.admin_required
    def diagnostic_options():
        action = request.form.get('action')
        keys = {'log_mode','log_keep','log_capacity'} if action == 'logs' else {'rec_enabled'}
        try:
            if action == 'delete' and request.form.get('confirm') == 'yes':
                history.clear(settings)
            elif action in ('save', 'reset'):
                # Integrity has its own SQLite epochs. Validate before changing either store.
                fields = [f for f in FIELDS if f.group == 'tools']
                reset = action == 'reset'
                if not reset:
                    changes = {f.key: validate(f, request.form.get(f.key, '0') if f.kind == 'bool'
                                               else request.form[f.key]) for f in fields}
                    if request.form.get('integrity_enabled', '0') not in ('0', '1'):
                        abort(400)
                with settings.lock:
                    if settings.load_error:
                        raise OSError('settings locked')
                    if reset:
                        settings.reset({f.key for f in fields})
                    else:
                        # Leave unchanged ENV-backed values inherited, as on General.
                        current = settings.snapshot()
                        changed = {k:v for k,v in changes.items() if current[k] != v}
                        if changed:
                            settings.save(changed)
                    state['incidents'].configure(settings.rec_enabled)
                    history.configure(settings)
                    try:
                        state['integrity'].set_enabled(INTEGRITY_DEFAULT if reset else request.form.get('integrity_enabled') == '1')
                    except (OSError, sqlite3.Error):
                        flash('integrity_setting_error', 'danger')
                        return redirect(url_for('setup_checks', tab='tools'), 303)
                flash('settings_saved', 'success')
            elif action in ('logs','recorder'):
                if request.form.get('reset'):
                    settings.reset(keys)
                else:
                    settings.save({f.key:validate(f,request.form[f.key]) for f in FIELDS if f.key in keys})
                if action == 'recorder':
                    state['incidents'].configure(settings.rec_enabled)
                else:
                    history.configure(settings)
                flash('settings_saved','success')
            else:
                abort(400)
        except ValueError:
            abort(400)
        except OSError:
            flash('settings_write_error','danger')
        return redirect(url_for('setup_checks',tab='logs' if action=='delete' else 'tools'),303)

    @app.get('/diagnostics/collection')
    @app.admin_required
    def collection():
        evidence = state['incidents']
        if not evidence.enabled:
            abort(409)
        response = jsonify(progress=evidence.progress(), errors=evidence.errors,
                           reports=evidence.reports(summary=True))
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.post('/diagnostics/ping')
    @app.admin_required
    def monitoring_ping():
        try:
            if request.form.get('action') == 'reset':
                settings.reset({'ping_history'})
            elif request.form.get('enabled') in ('0','1'):
                settings.save({'ping_history':request.form['enabled']})
            else:
                abort(400)
        except OSError:
            flash('settings_write_error', 'danger')
        else:
            flash('settings_saved', 'success')
        return redirect(url_for('setup_checks', tab='tools', _anchor='ping_history'), code=303)

    @app.get('/settings/recorder.json')
    @app.admin_required
    def recorder_export():
        evidence = state['incidents']
        reports = evidence.reports(export=True)
        if not reports:
            abort(404)
        response = jsonify(version=1, columns=['monotonic_s', 'utc_epoch_s', 'run', 'event', 'data'],
                           observations=dict(fps='FFmpeg output counts over observed monotonic seconds. Idle observations count. Stale windows are null.',
                                             coverage='Elapsed seconds between sampled endpoints, including any unsampled interval.',
                                             report_age_s='Age of latest counter report. advance_age_s tracks advancing output.',
                                             video='segment number, UTC anchor s, duration s, frames, longest s, optional archive statistics',
                                             peak='non-overlapping 1 s decode bins, archive video only',
                                             longest='duration s, zero-based sample, decode offset s, frames since explicit sync',
                                             limits='Extended needs a readable segment. With Integrity off only the latest closed segment per sample is inspected. Missing means unavailable.',
                                             original_rtp=None, input_pts_dts=None, attribution='unknown'),
                           queue_overflow=evidence.overflow, critical_overflow=evidence.critical_overflow,
                           queue_loss_by_camera=evidence.events.dropped(),
                           failed_checkpoints=evidence.write_failures,
                           dropped_or_errors=evidence.errors, reports=reports)
        response.headers['Content-Disposition'] = 'attachment; filename=recorder.json'
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.post('/settings/recorder')
    @app.admin_required
    def recorder_mode():
        evidence = state['incidents']
        action = request.form.get('action')
        cameras = {c['id'] for c in db.all_cameras()}
        selected = request.form.getlist('camera', type=int)
        if len(selected) != len(request.form.getlist('camera')) or not set(selected) <= cameras:
            abort(400)
        if action in ('start','snapshot') and not evidence.enabled:
            abort(409)
        if action == 'start':
            hours = request.form.get('hours', type=int)
            if hours not in (24, 48):
                abort(400)
            with evidence.lock:
                if not evidence.enabled:
                    abort(409)
                evidence.mode = (time.time() + hours*3600, tuple(sorted(set(selected))))
        elif action == 'stop':
            evidence.mode = (0, ())
        elif action == 'snapshot':
            if not cameras:
                abort(400)
            for cid in set(selected) or cameras:
                evidence.emit(cid, 'snapshot')
        elif action == 'clear' and request.form.get('confirm') == 'yes':
            try:
                evidence.clear()
            except sqlite3.Error:
                flash('settings_write_error', 'danger')
        else:
            abort(400)
        return redirect(url_for('setup_checks', tab='recorder', collecting=int(action=='snapshot'),
                                _anchor='recorder-diagnostics'))

    @app.post('/settings/camera-credentials/<kind>')
    @app.admin_required
    def camera_defaults_save(kind):
        if kind not in ('local', 'tapo') or request.form.get('confirm') != 'yes':
            abort(400)
        source = request.form.get('source', '')
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        if password == '••••••••':
            password = ''
        affected = request.form.getlist('affected', type=int)
        if (source and (not source.isascii() or not source.isdecimal() or len(source) > 18)
                or len(username) > 512 or len(password) > 512 or (kind == 'tapo' and username)
                or len(affected) != len(request.form.getlist('affected'))):
            abort(400)
        if source and (username or password):
            abort(400)
        try:
            if not (source or username or password):
                raise ValueError('credential_defaults_missing')
            with state['camera_access_lock']:
                changed = db.change_credential_default(
                    kind, vault.encrypt(username) if username else None, vault.encrypt(password) if password else None,
                    int(source) if source else None, set(affected), vault=vault)
                if changed and (gateway := state.get('gateway')):
                    for cid in set(affected):
                        gateway.revoke(camera_id=cid)
        except ValueError as exc:
            flash(str(exc), 'danger')
        else:
            if changed and kind == 'local':
                state['live_manager'].invalidate(affected)
                if supervisor := state.get('supervisor'):
                    supervisor.credentials_changed(affected)
            flash('credential_defaults_saved', 'success')
        return redirect(url_for('settings_page', _anchor='camera-credentials'))

    @app.post('/settings')
    @app.admin_required
    def settings_save():
        group = request.form.get('tab')
        if group not in ('normal','advanced'): abort(400)
        fields = [f for f in FIELDS if f.group==group]
        target = url_for('settings_page', tab=group)
        diagnostics = app.extensions['akealens']['turn_checks']
        action = request.form.get('action')
        if action not in ('save', 'reset'):
            abort(400)
        current = settings.snapshot()
        try:
            overrides = dict(settings.overrides)
            payload = {}
            for f in fields:
                if action == 'reset':
                    overrides.pop(f.key, None)
                    continue
                if f.key in ('max_clip_seconds', 'max_export_hours', 'hls_profile', 'hls_max_cameras', 'native_audio') and f.key not in request.form:
                    continue
                if f.key == 'native_audio' and len(request.form.getlist(f.key)) != 1:
                    abort(400)
                raw = ','.join(request.form.getlist(f.key)) if f.kind=='events' else request.form.get(f.key, '')
                if f.kind == 'bool' and not raw:
                    raw = '0'
                if (f.key in ('motion_pre_seconds', 'motion_post_seconds') and f.key not in request.form
                        and request.form.get('motion_events') == 'Continuous'):
                    continue
                if f.key == 'ram_buffer_mib' and not raw:
                    raw = current[f.key]
                value = validate(f, raw)
                payload[f.key] = int(value) if f.kind == 'bool' else value
                if value != current[f.key]:
                    overrides[f.key] = value
            proposed = settings._effective(settings.defaults, overrides)
            if proposed['turn_enabled'] and not current['turn_enabled'] and not state['turn']:
                flash('turn_not_configured', 'danger')
                return redirect(target)
            if group == 'advanced' and proposed['turn_tls_enabled'] and not (
                    state['turn'] and state['turn'].separate_turn_host):
                flash('hint_turn_tls_enabled', 'danger')
                return redirect(target)
            policy = state['nas'].config
            if policy['mode'] == 'archive' and not 0 < proposed['local_keep_days'] < policy['days']:
                flash('nas_days_error', 'danger')
                return redirect(target)
            changes, warnings = effects(current, proposed, settings.startup)
            if not changes and action != 'reset':
                flash('impact_same', 'info')
                return redirect(target)
            preview = estimate(state, current, proposed) if changes.keys() & set(STORAGE) else None
            cameras = [(c['id'], c['name']) for c in db.all_enabled_cameras()]
            archives = [(c['id'], c['name']) for c in db.all_cameras()] if preview else []
            token = request.form.get('review')
            # Bind approval to effective settings, intent, camera scope and both
            # cleanup prefixes. Ordinary disk writes outside the risk set are OK.
            signer = URLSafeTimedSerializer(app.secret_key, salt='settings-review-v1')
            plan = [group, action, dict(current), dict(proposed), warnings, [list(c) for c in cameras],
                    [list(c) for c in archives],
                    {k:v for k,v in preview.items() if k not in ('used','free')} if preview else None]
            try:
                approved = token and signer.loads(token, max_age=300) == plan
            except BadSignature:
                approved = False
            if (warnings or preview or token) and not approved:
                return render_template('settings_review.html', changes=changes, warnings=warnings,
                    current=current, proposed=proposed, preview=preview, cameras=cameras, archives=archives,
                    pending=any(proposed[k]!=settings.startup[k] for k in RESTART_KEYS),
                    storage=STORAGE, target=target, stale=bool(token), review=signer.dumps(plan),
                    group=group, action=action, payload=payload)
            with diagnostics.settings_change(), settings.lock:
                if settings.snapshot() is not current:
                    flash('impact_stale', 'danger')
                    return redirect(target)
                if settings.load_error:
                    raise OSError
                if overrides != settings.overrides:
                    settings._commit(overrides)
        except ValueError as err:
            flash('clip_dependency' if str(err) in ('clip_dependency','max_clip_seconds') else 'settings_invalid','danger')
        except OSError:
            flash('settings_write_error','danger')
        else:
            if changes:
                history.add('configuration', ', '.join(sorted(changes)))
                if supervisor := state.get('supervisor'):
                    supervisor.wake.set()
            flash(next(iter(changes.values())) if len(changes)==1 and not warnings and not preview
                  else 'settings_saved', 'success')
        return redirect(target)
