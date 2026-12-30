"""Central settings navigation; server-wide settings remain administrator only. No arbitrary environment or command editor."""
from .runtime_settings import FIELDS, INTEGRITY_DEFAULT, RESTART_KEYS
from .settings_form import editor, fields_for, proposal, revision
import sqlite3
from itsdangerous import URLSafeTimedSerializer, BadSignature
from .application_log import camera_label, history
from .impact import STORAGE, effects, estimate
from .managed_defaults import editable, SHARED
import time
from flask import jsonify, abort, flash, redirect, render_template, request, url_for


def register(app):
    state = app.extensions['akealens']
    settings, db = state['settings'], state['db']

    def stale(token, reset):
        # Only a reset implicitly addresses fields absent from the payload.
        # A legacy partial save can still update its explicitly supplied fields.
        submitted = request.form.getlist('revision')
        return (reset or bool(submitted)) and submitted != [token]

    @app.get('/settings')
    @app.admin_required
    def settings_page():
        state = app.extensions['akealens']
        if request.args.get('view') == 'camera-credentials':
            return redirect(url_for('admin_credentials'))
        tab = request.args.get('tab') or 'normal'
        legacy = {'cameras': 'cameras_index', 'storage': 'storage_page',
                  'users': 'admin', 'checks': 'setup_checks'}
        if tab in legacy:
            return redirect(url_for(legacy[tab]))
        if tab not in ('normal', 'advanced', 'remote', 'effective'):
            abort(404)
        model = editor(settings, app.secret_key, tab)
        supervisor = state.get('supervisor')
        budget = getattr(supervisor, 'buffer_budget', None)
        if tab == 'effective':
            model.update(all_fields=FIELDS, rules=[
                dict(id=c['id'], name=c['name'], recording=c['recording'])
                for c in db.all_cameras() if c['recording']])
        return render_template('settings.html', **model, now=time.time(),
                               buffer=budget.snapshot() if budget and tab == 'advanced' else None,
                               recorder_state=supervisor.configuration_state() if supervisor else None,
                               separate_turn_host=bool(state['turn'] and state['turn'].separate_turn_host),
                               relay=state['turn_checks'].summary() if tab in ('remote', 'effective') else None,
                               turn_configured=bool(state['turn']), turn_host=state["turn"].turn_host if state["turn"] else None)

    def tools_form():
        with settings.lock:
            options = settings.snapshot()
            enabled = state['integrity'].enabled
            return dict(options=options, integrity_enabled=enabled,
                        revision=revision(app.secret_key, 'tools', options, settings.overrides, enabled))

    state['tools_form'] = tools_form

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
            elif action in ('save', 'reset', 'logs', 'recorder'):
                combined = action in ('save', 'reset')
                fields = [f for f in FIELDS if (f.group == 'tools' if combined else f.key in keys)]
                reset = action == 'reset' or (not combined and bool(request.form.get('reset')))
                with state['federation'].lock, settings.lock:
                    fields = editable(state['federation'], fields)
                    if settings.load_error:
                        raise OSError('settings locked')
                    current = settings.snapshot()
                    previous = dict(settings.overrides)
                    integrity = state['integrity']
                    if stale(revision(app.secret_key, 'tools', current, previous, integrity.enabled), reset):
                        flash('settings_reset_stale' if reset else 'impact_stale', 'danger')
                        return redirect(url_for('setup_checks', tab='tools'), 303)
                    updated, _ = proposal(request.form, fields, current, previous, reset)
                    enabled = integrity.enabled
                    if combined and reset:
                        enabled = INTEGRITY_DEFAULT
                    elif combined and 'integrity_enabled' in request.form:
                        if request.form.getlist('integrity_enabled') not in (['0'], ['1']):
                            abort(400)
                        enabled = request.form['integrity_enabled'] == '1'
                    if updated != previous:
                        settings._commit(updated)
                    try:
                        if enabled != integrity.enabled:
                            integrity.set_enabled(enabled)
                    except (OSError, sqlite3.Error):
                        if updated != previous:
                            settings._commit(previous)
                        flash('integrity_setting_error', 'danger')
                        return redirect(url_for('setup_checks', tab='tools'), 303)
                    if current['rec_enabled'] != settings.rec_enabled:
                        state['incidents'].configure(settings.rec_enabled)
                        state['federation'].defaults.wake.set()
                    if any(current[k] != settings.snapshot()[k] for k in ('log_mode','log_keep','log_capacity')):
                        history.configure(settings)
                flash('settings_saved', 'success')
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

    @app.post('/settings')
    @app.admin_required
    def settings_save():
        group = request.form.get('tab')
        if group not in ('normal', 'advanced', 'remote', 'storage'): abort(400)
        fields = editable(state['federation'], fields_for(group))
        target = url_for('storage_page', tab='settings') if group == 'storage' else url_for('settings_page', tab=group)
        diagnostics = app.extensions['akealens']['turn_checks']
        action = request.form.get('action')
        if action not in ('save', 'reset'):
            abort(400)
        with settings.lock:
            current = settings.snapshot()
            overrides = dict(settings.overrides)
            original = revision(app.secret_key, group, current, overrides)
        if stale(original, action == 'reset'):
            flash('settings_reset_stale' if action == 'reset' else 'impact_stale', 'danger')
            return redirect(target)
        try:
            overrides, payload = proposal(request.form, fields, current, overrides, action == 'reset')
            proposed = settings._effective(settings.defaults, overrides)
            if proposed['turn_enabled'] and not current['turn_enabled'] and not state['turn']:
                flash('turn_not_configured', 'danger')
                return redirect(target)
            if proposed['turn_tls_enabled'] and not current['turn_tls_enabled'] and not (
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
            plan = [group, action, original, revision(app.secret_key, group, proposed, overrides),
                    state['nas'].policy_revision(policy) if preview else None, warnings, [list(c) for c in cameras],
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
                    group=group, action=action, payload=payload, revision=original)
            # Coordinate local retention with a concurrent SMB policy edit.
            with state['archive_lifecycle_lock'], diagnostics.settings_change(), state['federation'].lock, settings.lock:
                if fields != editable(state['federation'], fields_for(group)):
                    abort(409)
                if settings.snapshot() is not current or state['nas'].config is not policy:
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
                if set(changes).intersection(SHARED):
                    state['federation'].defaults.wake.set()
                history.add('configuration', ', '.join(sorted(changes)))
                if supervisor := state.get('supervisor'):
                    supervisor.wake.set()
            flash(next(iter(changes.values())) if len(changes)==1 and not warnings and not preview
                  else 'settings_saved', 'success')
        return redirect(target)
