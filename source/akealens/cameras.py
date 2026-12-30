"""Cameras of the multi-account mode: ports, the context handed to the workers, the connection test and the pages."""
from .runtime_settings import BY_KEY, FACTORY, env_default
from types import MappingProxyType
import dataclasses
import hmac
import json
from itsdangerous import BadSignature, TimestampSigner
import logging
import re
import shutil
import socket
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from dataclasses import dataclass


from camera_context import CameraContext

from . import credential_ui, camera_recording as recording_edit
from .camera_recording import RECORDING_KEYS, STREAMS
from .credential_profiles import same_account, same_secret
from .crypto import VaultError
from .security import UnsafeHost, assert_public_host, checked_host

log = logging.getLogger("akealens.web")


def camera_data_dir(settings, camera):
    return settings.data_dir / "users" / str(camera["user_id"]) / f"camera-{camera['id']}"


def remove_camera_files(settings, db, camera, supervisor, user_id):
    from .storage import build, resolve

    cid = camera["id"]
    work = camera_data_dir(settings, camera).absolute()
    destination = resolve(settings, db, None, camera["user_id"])
    destination = dataclasses.replace(destination, root=str(Path(destination.root).resolve()))
    archive = build(destination, settings, SimpleNamespace(data_dir=work, playlist_prefix="Tapo")).root.absolute()
    job = db.begin_camera_deletion(cid, archive)
    archive = Path(job["archive_root"])
    if supervisor:
        supervisor.stop_for_deletion(cid)

    # Reject redirected paths, including a symlink in the numeric namespace.
    # Archive roots intentionally configured as symlinks can be supplied as their real path.
    if work.resolve() != work or archive.resolve() != archive:
        raise OSError("camera directory is a symbolic link")
    staged = archive.with_name(f".deleting-camera-{cid}")
    witness = archive.with_name(f".deletion-volume-{cid}")
    if staged.is_symlink() or witness.is_symlink():
        raise OSError("invalid staging directory")
    if job["phase"] == "pending":
        if archive.is_dir():
            if staged.exists():
                raise OSError("archive and staging directory both exist")
            witness.touch(exist_ok=True)
            archive.rename(staged)
        elif not staged.is_dir():
            # Previously archived clips require positive evidence of the volume.
            # A missing external disk may leave an empty mount point behind.
            external = archive.parent.parent != (settings.data_dir / "videos").absolute()
            if camera["last_upload"] is not None or (external and not archive.parent.parent.is_dir()):
                raise OSError("expected archive is unavailable")
            if archive.exists():
                raise OSError("invalid camera archive")
        db.set_archive_phase(cid, "staged" if staged.is_dir() else "removed")
        job = db.camera_deletion(cid)

    if job["phase"] == "staged":
        if not witness.is_file():
            raise OSError("archive volume unavailable during deletion")
        if staged.exists():
            shutil.rmtree(staged)
        db.set_archive_phase(cid, "removed")
    witness.unlink(missing_ok=True)
    try:
        work.lstat()
    except FileNotFoundError:
        pass  # A previous attempt may already have removed the work directory.
    else:
        shutil.rmtree(work)
    if getattr(db, 'nas', None):
        db._run("UPDATE nas_jobs SET status='delete',retry=0 WHERE camera=?", (cid,))
        db.nas.wake.set()
    if not db.delete_camera(user_id, cid):
        raise OSError("camera deletion could not be finalized")
    if supervisor:
        try:
            supervisor.forget_deleted_buffer(work / CameraContext.buffer_name)
        except OSError:
            log.exception("could not purge temporary segments for deleted camera %s", cid)


def prefers_native_audio(camera, settings):
    """Audio overrides apply even while 24/7 temporarily replaces motion policies."""
    return bool(camera.get('recording', {}).get('native_audio', getattr(settings, 'native_audio', False)))


def recording_snapshot(settings, overrides):
    """Keep snapshot identity stable between edits, including across idle ticks."""
    cached = None

    def snapshot():
        nonlocal cached
        system, local = settings.snapshot(), overrides()
        if not local or system.get('motion_events') == 'Continuous':
            return system
        previous = cached
        if previous and previous[0] is system and previous[1] is local:
            return previous[2]
        effective = MappingProxyType({**system, **local})
        cached = system, local, effective
        return effective
    return snapshot


def context_for(camera, vault, settings):
    """The CameraContext the recording code needs, built from a database row (secrets decrypted here only)."""
    snapshot = recording_snapshot(settings, lambda: camera.get('recording'))
    values = snapshot() if hasattr(settings, "snapshot") else camera.get('recording', {})
    return CameraContext(
        name=f"camera-{camera['id']}",
        host=camera["host"],
        port=camera["port"],
        user=vault.decrypt(camera["username_enc"]),
        password=vault.decrypt(camera["password_enc"]),
        stream=camera["stream"],
        onvif_host=camera["host"],
        onvif_port=camera["onvif_port"],
        data_dir=camera_data_dir(settings, camera),
        pre=int(values.get("motion_pre_seconds", env_default('motion_pre_seconds'))),
        post=int(values.get("motion_post_seconds", env_default('motion_post_seconds'))),
        rotation_default=values.get('max_clip_seconds'),
        rotation_settings=snapshot if 'max_clip_seconds' in values else None,
        segment=int(values.get("buffer_segment_seconds", env_default('buffer_segment_seconds'))),
        motion_state_timeout=values.get('motion_state_timeout', FACTORY['motion_state_timeout']),
        motion_sync_enabled=values.get('motion_sync_enabled', FACTORY['motion_sync_enabled']),
        disk_min_free_gb=values.get("disk_min_free_gb", settings.disk_min_free_gb),
        live_video_copy=values.get("live_video_copy"),
        native_audio=prefers_native_audio(camera, settings),
        recorder_copy=getattr(settings, "go2rtc_enabled", False),
        motion_events=frozenset(
            value.strip().lower()
            for value in values.get("motion_events", env_default('motion_events')).split(",")
            if value.strip()
        ),
    )


def safe_context(camera, vault, settings, resolver=socket.getaddrinfo):
    """Like context_for, but the host is resolved and checked now and the context connects to that exact IP,
    so the name cannot point somewhere private between the check and the connection. Raises UnsafeHost."""
    ip = checked_host(camera["host"], settings.allow_private_hosts, resolver)
    return dataclasses.replace(context_for(camera, vault, settings), host=ip, onvif_host=ip)


@dataclass
class ProbeResult:
    tcp: bool
    rtsp: bool
    onvif: bool
    detail: str
    rtsp_diagnostic: str = ''
    video: str = ''
    ptz_services: tuple | None = dataclasses.field(default=None, repr=False)

    @property
    def ok(self):
        return self.tcp and self.rtsp and self.onvif


def probe_camera(ctx, runner=subprocess.run, connect=socket.create_connection, onvif=None, recorder_evidence=None):
    """Check, one stage at a time, that the server can reach the camera: the RTSP port, the video stream, ONVIF."""
    notes = []
    tcp = rtsp = onvif_ok = False
    diagnostic = video = ''
    try:
        with connect((ctx.host, ctx.port), timeout=5):
            tcp = True
    except OSError as err:
        notes.append(f"The video port {ctx.port} does not answer ({type(err).__name__}). Check the port forwarding rule.")
    if recorder_evidence == 'fresh':
        rtsp = True
        diagnostic = 'setup_rtsp_recorder_verified'
    elif tcp:
        try:
            done = runner(["ffprobe", "-v", "error", "-rtsp_transport", "tcp", "-select_streams", "v:0", "-show_entries", "stream=codec_name,width,height",
                           "-of", "default=nw=1", ctx.rtsp_url()],
                          capture_output=True, text=True, errors="replace", timeout=25)
            rtsp = done.returncode == 0 and "codec_name" in done.stdout
            if rtsp:
                # Reuse this explicit check. Record only bounded, typed properties.
                fields = dict(line.split('=', 1) for line in done.stdout.splitlines() if '=' in line)
                codec = fields.get('codec_name', '')
                size = (fields.get('width', ''), fields.get('height', ''))
                if re.fullmatch('[a-z0-9_]{1,16}', codec):
                    video = codec
                    if all(re.fullmatch('[1-9][0-9]{0,4}', item) for item in size):
                        video += f' · {size[0]} × {size[1]}'
            if not rtsp:
                # Never forward raw subprocess output: it may contain credentials.
                error = (done.stderr or '').lower()
                diagnostic = ('setup_rtsp_unverified_busy'
                              if recorder_evidence == 'active' and any(
                                  marker in error for marker in ('operation not permitted', '453 not enough bandwidth', '503 service unavailable'))
                              else 'setup_rtsp_error')
        except subprocess.TimeoutExpired:
            diagnostic = 'setup_rtsp_unverified_busy' if recorder_evidence == 'active' else 'setup_rtsp_error'
            notes.append("Reading the video stream timed out.")
        except OSError as err:
            notes.append(f"ffprobe could not run on the server ({type(err).__name__}).")
    services = None
    if onvif is None:
        import akealens_motion
        def onvif(context):
            nonlocal services
            device = f"http://{context.onvif_netloc}/onvif/device_service"
            reply = akealens_motion.soap(
                context, device,
                '<GetCapabilities xmlns="http://www.onvif.org/ver10/device/wsdl">'
                '<Category>All</Category></GetCapabilities>',
                timeout=10
            )
            if "Events" not in reply:
                raise RuntimeError("ONVIF events capability not found")
            # Reuse the explicit test. Service paths stay on the validated address.
            from .ptz import endpoint, xml_reply
            from xml.etree.ElementTree import ParseError
            try:
                caps = xml_reply(reply)
                services = endpoint(context, caps, 'Media'), endpoint(context, caps, 'PTZ')
            except (ValueError, ParseError):
                pass
    try:
        onvif(ctx)
        onvif_ok = True
    except Exception:
        notes.append("setup_onvif_error")
    detail = "; ".join(notes) if notes else (diagnostic or "RTSP and ONVIF capability reachable; event delivery is not tested.")
    return ProbeResult(tcp, rtsp, onvif_ok, ctx.scrub(detail), diagnostic, video, services)


def register(app):
    from flask import abort, flash, g, redirect, render_template, request, url_for
    from .i18n import t, host_detail
    state = app.extensions["akealens"]
    settings, db, vault = state["settings"], state["db"], state["vault"]
    deletion_lock = state.setdefault('archive_lifecycle_lock', threading.RLock())
    credential_ui.register(app)
    state.setdefault("probe", probe_camera)
    state.setdefault("supervisor", None)

    def stored_value(camera, field):
        try:
            return vault.decrypt(camera[field])
        except VaultError:
            return None

    def camera_account_username(camera):
        actor = app.current_user()
        if not actor or actor['role'] != 'admin':
            return ''
        return stored_value(camera, 'username_enc') or ''

    app.jinja_env.globals['camera_account_username'] = camera_account_username
    app.jinja_env.globals['has_credential_default'] = lambda kind: bool(db.credential_default(kind))

    @app.template_global()
    def camera_audio_state(camera_id):
        return state['health'].current.get('audio', {}).get(camera_id, {})

    def me():
        return app.current_user()

    def owned(camera_id):
        camera = db.camera_for_user(me()["id"], camera_id)
        if camera is None:
            abort(404)
        return camera

    @app.template_global()
    def connection_version(camera=None):
        # Include the named choices offered in the form. An administrator must
        # see a new default before a new camera silently starts following it.
        profiles = [db.profiles(kind) for kind in ('local', 'tapo')]
        fields = ('id', 'name', 'host', 'enabled', 'manually_disabled', 'username_enc', 'password_enc',
                  'inherit_local', 'inherit_tapo', 'local_profile', 'tapo_profile')
        bound = [profiles, [camera[key] for key in fields] if camera else None,
                 db.talk_secret(camera['id']) if camera else None]
        return hmac.digest(app.secret_key.encode(), json.dumps(bound, sort_keys=True).encode(), 'sha256').hex()

    def check_version(camera=None):
        if 'connection_version' in request.form and request.form.getlist('connection_version') != [connection_version(camera)]:
            abort(409)

    def read_form(camera=None):
        form = request.form
        name, host = form.get("name", "").strip(), form.get("host", "").strip()
        stream = form.get("stream", camera["stream"] if camera else "stream1")
        if not 1 <= len(name) <= 60:
            return None, "Give the camera a name of up to 60 characters."
        if stream not in STREAMS:
            return None, "Choose stream1 or stream2."
        try:
            if not camera or camera['host'] != host:
                assert_public_host(host, settings.allow_private_hosts, state["resolver"])
            credentials = credential_ui.assignments(db, vault, form, camera)
        except UnsafeHost as err:
            return None, t("address_not_allowed", detail=host_detail(str(err)))
        except ValueError as err:
            return None, str(err)
        return dict(credentials, name=name, host=host, stream=stream), None

    def form_page(error=None, status=200, camera=None):
        return render_template("camera_form.html", error=error, camera=camera), status

    def managed_form_error(error):
        # Only fixed keys may leave this site. Never include form or host data.
        allowed = ('credential_profile_invalid', 'credential_defaults_missing',
                   'Give the camera a name of up to 60 characters.', 'Choose stream1 or stream2.',
                   'Enter the camera account username and password (created in the Tapo app).')
        return dict(form_error=error if error in allowed else 'settings_invalid'), 400

    def management_cameras():
        from .dashboard import camera_cards
        return camera_cards(db, state.get("supervisor"), me()["id"])

    app.jinja_env.globals['management_cameras'] = management_cameras
    app.jinja_env.globals['users_losing_last_camera'] = db.users_losing_last_camera

    @app.get("/cameras")
    @app.admin_required
    def cameras_index():
        cameras = management_cameras()
        if cameras:
            return camera_view(cameras[0]["id"])
        return render_template("camera_settings_list.html", cameras=cameras)

    @app.get("/cameras/new")
    @app.admin_required
    def camera_new():
        return form_page()

    @app.post("/cameras/new")
    @app.admin_required
    def camera_create():
        data, error = read_form()
        if error:
            if getattr(g, 'managed_check', None):
                return managed_form_error(error)
            return form_page(error, 400)
        rtsp_port, onvif_port = 554, 2020  # local Tapo connection, no WAN port forwarding
        try:
            with state['camera_access_lock']:
                if (app.current_user(refresh=True) or {}).get('role') != 'admin':
                    abort(403)
                check_version()
                camera_id = db.add_camera(0, data["name"], data["host"], rtsp_port, onvif_port, data["stream"],
                                          data["username_enc"], data["password_enc"],
                                          inherit_local=data['local_mode'] == 'default',
                                          inherit_tapo=data['tapo_mode'] == 'default',
                                          tapo_secret=data['tapo_secret'], local_profile=data['local_profile'],
                                          tapo_profile=data['tapo_profile'],
                                          save_local_default=request.form.get('save_local_default') == '1',
                                          save_tapo_default=request.form.get('save_tapo_default') == '1')
        except ValueError as err:
            return form_page(str(err), 400)
        db.set_camera_status(camera_id, ptz_inverted=int(request.form.get("ptz_inverted") == "1"))
        if request.headers.get('X-Review') == 'camera':
            return dict(saved=True, target=url_for('camera_view', camera_id=camera_id))
        return redirect(url_for("camera_view",camera_id=camera_id))

    @app.get("/cameras/<int:camera_id>")
    @app.admin_required
    def camera_view(camera_id):
        camera = owned(camera_id)
        camera['has_tapo'] = bool(db.talk_secret(camera_id))
        return render_template("camera_view.html", camera=camera, result=None, configured=camera['has_tapo'])

    @app.post("/cameras/<int:camera_id>")
    @app.admin_required
    def camera_update(camera_id):
        camera = owned(camera_id)
        check_version(camera)
        data, error = read_form(camera)
        if error:
            if getattr(g, 'managed_check', None):
                return managed_form_error(error)
            return render_template("camera_view.html", camera=camera, result=None, error=error, configured=bool(db.talk_secret(camera_id))), 400
        access_changed = data['host'] != camera['host'] or not same_account(vault, data, camera)
        connection_changed = access_changed or data['stream'] != camera['stream']
        old_tapo = db.talk_secret(camera_id)
        talk_changed = not same_secret(vault, old_tapo, data['tapo_secret'])
        detach = data['tapo_mode'] == 'individual' and (camera['inherit_tapo'] or camera['tapo_profile'])
        disruptive = connection_changed and camera['enabled']
        if disruptive or detach:
            # Bind both assignments and their effective profile versions to
            # this preview. Never send a saved credential to the browser.
            signer = TimestampSigner(app.secret_key, salt='connection-change')
            form = {k: v for k, v in request.form.items() if k not in ('csrf_token', 'review')}
            try:
                tokens = [db.profile(kind, data[f'{kind}_mode'] == 'default', data[f'{kind}_profile'])
                          for kind in ('local', 'tapo')]
                if detach:
                    tokens.append(db.profile('tapo', camera['inherit_tapo'], camera['tapo_profile']))
            except ValueError:
                abort(409)
            plan = json.dumps([camera_id, camera['host'], camera['stream'], camera['username_enc'],
                               camera['password_enc'], old_tapo, form, tokens], sort_keys=True).encode()
            digest = signer.get_signature(plan)
            try:
                approved = hmac.compare_digest(signer.unsign(request.form.get('review',''), max_age=300), digest)
            except BadSignature:
                approved = False
            if not approved:
                if request.headers.get('X-Review') == 'camera':
                    warnings = [t('impact_camera')] if disruptive else []
                    if detach:
                        warnings.append(t('camera_detach', name=camera['name'], profile=tokens[-1]['name']))
                    return dict(review=signer.sign(digest).decode(), warning='\n'.join(warnings))
                return render_template("camera_view.html", camera=camera, result=None, error='impact_camera',
                                       configured=bool(old_tapo)), 409
        with state['camera_access_lock']:
            if (app.current_user(refresh=True) or {}).get('role') != 'admin':
                abort(403)
            fresh = owned(camera_id)
            check_version(fresh)
            fields = ('name', 'host', 'stream', 'username_enc', 'password_enc', 'enabled',
                      'manually_disabled', 'inherit_local', 'inherit_tapo', 'local_profile', 'tapo_profile')
            if (any(camera[k] != fresh[k] for k in fields) or db.camera_deletion(camera_id)
                    or old_tapo != db.talk_secret(camera_id)):
                abort(409)
            for kind in ('local', 'tapo'):
                try:
                    p = db.profile(kind, data[f'{kind}_mode'] == 'default', data[f'{kind}_profile'])
                except ValueError:
                    abort(409)
                if p and (p['password_enc'] != data['password_enc' if kind == 'local' else 'tapo_secret']
                          or kind == 'local' and p['username_enc'] != data['username_enc']):
                    abort(409)
            if (connection_changed or talk_changed or data['name'] != camera['name']
                    or any(camera[f'{kind}_profile'] != data[f'{kind}_profile']
                           or bool(camera[f'inherit_{kind}']) != (data[f'{kind}_mode'] == 'default')
                           for kind in ('local', 'tapo'))):
                db.save_connection(camera_id, data, connection_changed)
            if access_changed or talk_changed:
                credential_ui.revoke(state, [camera_id])
        if not connection_changed or credential_ui.reconnect(state, [camera_id], invalidate=access_changed):
            flash("camera_settings_saved", "info")
        elif getattr(g, 'managed_check', None):
            return dict(saved=True, probe_ok=False)
        if request.headers.get('X-Review') == 'camera':
            return dict(saved=True)
        return redirect(url_for('camera_view', camera_id=camera_id, _anchor='connection'))

    @app.template_global()
    def storage_forecast(camera=None):
        from .impact import continuous_forecast
        return continuous_forecast(state, camera)

    @app.template_global()
    def recording_form(camera):
        defaults = settings.snapshot()
        desired = recording_snapshot(settings, lambda: camera.get('recording'))()
        supervisor = state.get('supervisor')
        worker = getattr(supervisor, 'running', {}).get(camera['id'], {}).get('worker')
        slot = getattr(getattr(worker, 'ctx', None), 'policy_slot', None)
        active = slot and slot[0]
        pending = bool(active and (active.pre, active.post, active.motion_events) != (
            desired['motion_pre_seconds'], desired['motion_post_seconds'],
            {desired['motion_events'].lower()}))
        current = desired['motion_events']
        if pending:
            current = next((mode for mode in ('Continuous', 'IsPeople', 'IsMotion')
                            if mode.lower() in active.motion_events), current)
        return [BY_KEY[k] for k in RECORDING_KEYS], defaults, pending, current

    @app.template_global()
    def recording_version(camera, defaults):
        return recording_edit.version(app.secret_key, camera, defaults)

    @app.post("/cameras/<int:camera_id>/recording")
    @app.post("/cameras/<int:camera_id>/audio", endpoint='camera_audio')
    @app.admin_required
    def camera_recording(camera_id):
        ajax = request.headers.get('X-Review') == 'camera'
        form = request.form
        with state['camera_access_lock'], settings.lock, db._lock:
            if (app.current_user(refresh=True) or {}).get('role') != 'admin':
                abort(403)
            camera = owned(camera_id)
            if db.camera_deletion(camera_id):
                abort(409)
            defaults = settings.snapshot()
            stream, changes = recording_edit.parse(form, defaults, request.endpoint == 'camera_audio')
            revision = recording_version(camera, defaults)
            if (ajax or stream or 'recording_version' in form) and form.getlist('recording_version') != [revision]:
                abort(409)
            if stream == camera['stream']:
                stream = None
            review = recording_edit.review(app.secret_key, revision, camera, defaults,
                                           stream, changes, form.get('review'))
            if review:
                if ajax:
                    return review
                abort(409)
            previous = camera['recording'].get('native_audio', defaults['native_audio'])
            target = changes.get('native_audio', previous)
            format_changed = previous != (defaults['native_audio'] if target is None else target)
            db.save_recording_options(camera_id, changes, stream=stream)

        # Connection checks can take seconds. Never hold a shared lock while
        # draining, probing or waiting for this camera to reconnect.
        resume = camera['enabled'] or camera['resume_after_check']
        if stream and resume:
            connected = credential_ui.reconnect(state, [camera_id], invalidate=False)
        else:
            connected = True
            if format_changed and camera['enabled'] and (supervisor := state.get('supervisor')):
                supervisor.wake.set()
        if connected:
            flash('camera_settings_saved', 'info')
        if getattr(g, 'managed_check', None):
            return dict(saved=True, probe_ok=connected if stream and resume else None)
        anchor = 'recording' if connected else 'overview'
        target = url_for('camera_view', camera_id=camera_id, _anchor=anchor)
        if ajax:
            return dict(saved=True, target=target)
        return redirect(target)

    @app.post("/cameras/<int:camera_id>/check-ptz")
    @app.admin_required
    def camera_check_ptz(camera_id):
        from .camera_evidence import check_ptz_profile
        with state['live_manager'].camera_lock(camera_id):
            camera = owned(camera_id)
            if camera['manually_disabled'] or db.camera_deletion(camera_id):
                abort(409)
            try:
                ctx = safe_context(camera, vault, settings, resolver=state['resolver'])
                supported = check_ptz_profile(ctx)
            except Exception:
                # Timeout, incomplete XML and denied access are all inconclusive.
                supported = None
            if getattr(g, 'managed_check', None) and not g.managed_check():
                abort(403)
            if not db.save_camera_check(camera, None, 'ptz', supported is not None, {'supported': supported}):
                abort(409)
        return redirect(url_for('camera_view', camera_id=camera_id, _anchor='features'), 303)

    @app.post("/cameras/<int:camera_id>/orientation")
    @app.admin_required
    def camera_orientation(camera_id):
        owned(camera_id)
        values = request.form.getlist('ptz_inverted')
        if values not in (['0'], ['1']):
            abort(400)
        db.set_camera_status(camera_id, ptz_inverted=int(values[0]))
        if request.headers.get('X-Review') == 'camera':
            flash('camera_settings_saved', 'info')
            return dict(saved=True, target=url_for('camera_view', camera_id=camera_id, _anchor='features'))
        return redirect(url_for('camera_view', camera_id=camera_id, _anchor='features'))

    @app.get("/cameras/<int:camera_id>/guide")
    @app.admin_required
    def camera_guide(camera_id):
        owned(camera_id)
        return redirect(url_for('camera_view',camera_id=camera_id)+'#network')

    @app.post("/cameras/<int:camera_id>/deactivate")
    @app.admin_required
    def camera_deactivate(camera_id):
        if request.form.get('confirm') != 'yes':
            abort(400)
        with state['camera_access_lock']:
            if (app.current_user(refresh=True) or {}).get('role') != 'admin':
                abort(403)
            owned(camera_id)
            if not db.deactivate(camera_id):
                abort(409)
            credential_ui.revoke(state, [camera_id])
        if supervisor := state.get('supervisor'):
            supervisor.deactivate(camera_id)
        state['live_manager'].invalidate([camera_id])
        flash('camera_disabled', 'info')
        return redirect(url_for('camera_view', camera_id=camera_id), 303)

    @app.post("/cameras/<int:camera_id>/test")
    @app.admin_required
    def camera_test(camera_id):
        with state['live_manager'].camera_lock(camera_id):
            camera = owned(camera_id)
            setup = request.form.get('setup') == '1'
            reactivate = request.form.get('reactivate') == 'yes' and not setup
            if db.camera_deletion(camera_id) or (camera['manually_disabled'] and not reactivate):
                abort(409)
            result, saved = credential_ui.check_connection(state, camera, activate=not setup, reactivate=reactivate)
        if request.form.get('setup') == '1':
            if not saved:
                flash('setup_changed', 'warning')
            return redirect(url_for('setup_checks', _anchor=f'camera-{camera_id}'), code=303)
        current = owned(camera_id)
        check = db.camera_checks(current, None).get('stream') if saved else None
        if not check or check['ok'] != result.ok or (result.ok and not current['enabled']):
            return render_template("camera_view.html", camera=current, result=None, error='setup_changed',
                                   configured=bool(db.talk_secret(camera_id))), 409
        if getattr(g, 'managed_check', None):
            return dict(saved=True, probe_ok=result.ok)
        return render_template("camera_view.html", camera=current, result=result,
                               tested_at=check['at'] if check else None,
                               configured=bool(db.talk_secret(camera_id)))

    @app.post("/cameras/<int:camera_id>/delete")
    @app.admin_required
    def camera_delete(camera_id):
        if request.form.get('confirm') != 'yes': abort(400)
        try:
            with deletion_lock, state['camera_access_lock']:
                actor = app.current_user(refresh=True)
                if not actor or actor['role'] != 'admin':
                    abort(403)
                camera = owned(camera_id)
                affected = db.users_losing_last_camera(camera_id)
                if affected and set(request.form.getlist('confirm_affected', type=int)) != {u['id'] for u in affected}:
                    return render_template("camera_view.html", camera=camera, error="camera_permissions_delete_warning",
                                           result=None, configured=bool(db.talk_secret(camera_id))), 409
                gateway = state.get('gateway')
                if gateway:
                    gateway.revoke(camera_id=camera_id)
                state['live_manager'].invalidate([camera_id])
                state['exports'].invalidate(camera_id)
                remove_camera_files(settings, db, camera, state["supervisor"], actor["id"])
        except OSError:
            log.exception("camera %s deletion is pending", camera_id)
            return render_template("camera_view.html", camera=owned(camera_id), error="deletion_pending",
                                   result=None, configured=bool(db.talk_secret(camera_id))), 409
        flash("Camera deleted, with its recordings on the server.", "info")
        return redirect(url_for("cameras_index"))
