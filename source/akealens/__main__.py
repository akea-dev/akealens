"""Command line: `python -m akealens create-admin` and `python -m akealens run`."""
import argparse
import getpass
import logging
import os
import sys
import signal
import threading
from recording_stop import StopBudget

from .auth_local import hash_password
from .config import Settings, SettingsError
from .db import Database
from .startup import configure_lan, configure_timezone, installation_keys


from .http_config import WAITRESS_OUTPUT, waitress_proxy_options


def create_admin(db, username, password):
    """Create a local administrator. Returns its id, or None if that username already exists."""
    if db.user_by_username("local", username):
        return None
    return db.add_user("local", username, username, "admin", hash_password(password))


def _open(environ):
    settings = installation_keys(Settings.from_env(environ))
    db = Database(settings.data_dir / "tapo.db")
    try:
        db.migrate()
    except BaseException:
        db.close()
        raise
    return settings, db


def bootstrap_admin(db, environ):
    if db.list_users():
        return
    password = environ.get("ADMIN_PASSWORD")
    if not password:
        return
    if password.strip().lower() in ("change_me", "changeme", "password", "meinpasswort", ""):
        raise SettingsError("Replace the example ADMIN_PASSWORD with a unique password")
    username = (environ.get("ADMIN_USERNAME") or "admin").strip()
    if not username:
        raise SettingsError("ADMIN_USERNAME must not be blank")
    create_admin(db, username, password)


def main(argv=None, environ=None, *, recovery=None):
    environ = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(prog="python -m akealens")
    commands = parser.add_subparsers(dest="command", required=True)
    admin = commands.add_parser("create-admin", help="create a local administrator")
    admin.add_argument("--username", default=environ.get("ADMIN_USERNAME"))
    admin.add_argument("--password", default=environ.get("ADMIN_PASSWORD"))
    commands.add_parser("run", help="start the web app")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        configure_lan(environ)
        configure_timezone(environ)
        if args.command == "run":
            from .backup_restore import JOURNAL, begin_startup
            raw = Settings.from_env(environ)
            begin_startup(raw)
            if recovery is not None and (raw.data_dir / JOURNAL).exists():
                recovery.append(raw.data_dir / JOURNAL)
        settings, db = _open(environ)
    except SettingsError as err:
        sys.exit(f"Configuration error: {err}")

    if args.command == "create-admin":
        try:
            username = args.username or input("Username: ").strip()
            password = args.password or getpass.getpass("Password: ")
            try:
                created = create_admin(db, username, password)
            except ValueError as err:
                sys.exit(str(err))
            if created is None:
                sys.exit("That username already exists.")
            print(f"Administrator {username} created.")
        finally:
            db.close()
        return

    # run: the first start can create the administrator from the environment
    try:
        proxy_options = waitress_proxy_options(environ, settings.trusted_proxy_hops)
        bootstrap_admin(db, environ)
    except ValueError as err:
        sys.exit(f"Configuration error: {err}")
    if "trusted_proxy" in proxy_options:
        logging.info("HTTP: trusted reverse proxy %s (%s hop(s))",
                     proxy_options["trusted_proxy"], proxy_options["trusted_proxy_count"])
    elif settings.trusted_proxy_hops:
        logging.warning("HTTP: TRUSTED_PROXY_HOPS set without TRUSTED_PROXY_IP; forwarded headers ignored")
    from waitress import serve

    from .app import create_app
    from .crypto import Vault
    from .supervisor import Supervisor

    from .runtime_settings import RuntimeSettings
    settings = RuntimeSettings(settings, environ)
    db.initialize_shared_limits(settings)
    supervisor = Supervisor(db, Vault(settings.encryption_key), settings)
    try:
        app = create_app(settings, db)
        turn = app.extensions['akealens']['turn']
        if turn and turn.shared_host and ('trusted_proxy' not in proxy_options or settings.trusted_proxy_hops != 1):
            raise SettingsError('Shared hostname requires exactly one reserved trusted reverse proxy IP')
    except (ValueError, OSError, KeyError) as err:
        sys.exit(f"Configuration error: {err}")
    from .backup import review_required
    from .backup_restore import commit_startup, install_restart, restrict_review
    app.extensions["akealens"]["supervisor"] = supervisor  # the personal page shows what the workers report
    restart = install_restart(app)
    if review_required(settings):
        # The first boot of restored data must never start a camera, retention,
        # SMB or scheduled worker before the destination has been reviewed.
        restrict_review(app)
        from waitress import create_server
        server = create_server(app, host=environ.get("HOST", "0.0.0.0"), port=int(environ.get("PORT", "8080")),
                               **WAITRESS_OUTPUT, **proxy_options)
        commit_startup(settings)
        try:
            server.run()
        except KeyboardInterrupt:
            pass
        finally:
            server.close()
            if restart.is_set():
                os.execv(sys.executable, [sys.executable, "-u", "-m", "akealens", "run"])
        return
    app.extensions["akealens"]["benchmark"].recover_interrupted()
    supervisor.archive_lifecycle_lock = app.extensions["akealens"]["archive_lifecycle_lock"]
    indexer = app.extensions["akealens"]["timeline_indexer"]
    supervisor.index_recording = indexer.enqueue
    supervisor.recording_published = app.extensions["akealens"]["invalidate_timeline_recording"]
    integrity = app.extensions["akealens"]["integrity"]
    try:
        integrity.start()
    except Exception:
        integrity.reconcile_failed = True
        logging.warning("Recording integrity startup deferred", exc_info=True)
    supervisor.integrity = integrity
    app.extensions["akealens"]["incidents"].start(supervisor)
    from .application_log import history
    history.restore(app.extensions['akealens']['settings'])
    app.extensions["akealens"]["nas"].start()
    supervisor.camera_reconnected = app.extensions["akealens"]["ptz"].reconnected
    supervisor.start()
    app.extensions["akealens"]["federation"].defaults.start(supervisor._stop)
    app.extensions["akealens"]["ptz"].start()
    app.extensions["akealens"]["start_timeline_recovery"]()
    from .gateway import Gateway
    gateway = Gateway(settings, turn=app.extensions["akealens"]["turn"])
    app.extensions["akealens"]["gateway"] = gateway
    gateway.start()
    health = app.extensions["akealens"]["health"]
    health.start()
    app.extensions["akealens"]["ping_history"].start(supervisor)
    app.extensions["akealens"]["backup_scheduler"].start()
    budget = None
    def terminate(_signum, _frame):
        nonlocal budget
        if budget is None:
            budget = StopBudget()
            supervisor._stop.set()
            raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, terminate)
    try:
        serve(app, host=environ.get("HOST", "0.0.0.0"), port=int(environ.get("PORT", "8080")),
              **WAITRESS_OUTPUT, **proxy_options)
    finally:
        budget = budget or StopBudget()
        supervisor._stop.set()
        app.extensions["akealens"]["ptz"].quit.set()
        nas = app.extensions["akealens"]["nas"]
        transfer = nas.stop_for_restore() if restart.is_set() else None
        # Independent services can exit while cameras are still capturing.
        cleanup = [threading.Thread(target=service.close, daemon=True)
                   for service in (app.extensions["akealens"]["benchmark"], gateway,
                                   app.extensions["akealens"]["backup_scheduler"])]
        for task in cleanup:
            task.start()
        drained = supervisor.stop_all(budget)
        if drained:
            health.close(timeout=budget.remaining())
            indexer.close()
            handoff = threading.Thread(target=history.save,
                                       args=(app.extensions['akealens']['settings'], budget.deadline), daemon=True)
            handoff.start()
            handoff.join(budget.remaining())
        for task in cleanup:
            task.join(budget.remaining())
        if transfer:
            transfer.join(budget.remaining())
        # Keep repeated SIGTERM harmless during interpreter teardown too.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if restart.is_set():
            from .backup_restore import finish_shutdown
            finish_shutdown(settings, drained and not (transfer and transfer.is_alive()))
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            os.execv(sys.executable, [sys.executable, "-u", "-m", "akealens", "run"])


if __name__ == "__main__":
    recovery = []
    try:
        main(recovery=recovery)
    except BaseException:
        if recovery and recovery[0].exists():
            # Drop all handles before rollback. No retry loop if rollback fails.
            logging.error("Restored configuration failed startup. Restarting with rollback.")
            os.execv(sys.executable, [sys.executable, "-u", "-m", "akealens", "run"])
        raise
