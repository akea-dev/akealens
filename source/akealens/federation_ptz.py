"""Delegate logical PTZ commands. The camera owner executes and stores every change."""
import secrets
import threading
import time

from flask import abort, request, session

from .federation_transport import FederationError
from .ptz_control import ACTIONS, MANAGEMENT
from .roles import PTZ_ACTIONS


class EdgeAccess:
    """Live checks for a signed request, including a hold or a manual patrol."""

    def __init__(self, fed, peer, cid, data):
        self.fed, self.peer, self.cid = fed, peer, cid
        self.rights = data.get("rights", ["ptz"])
        sources = data.get("source_ids", [])
        if (not isinstance(self.rights, list) or any(not isinstance(r, str) for r in self.rights)
                or not isinstance(sources, list) or len(sources) > 256
                or any(type(s) is not int or not 0 < s < 2**63 for s in sources)):
            abort(400)
        self.sources = set(sources)
        self.expires = data.get("expires")
        if self.expires is None and "rights" not in data:
            # A legacy controller sends one bounded direction command.
            self.expires = time.time() + 10
        if type(self.expires) not in (int, float):
            abort(403)
        self.patrol = data.get("patrol_session")
        self.until = time.monotonic() + 8 if self.patrol else None

    def __call__(self, right, source=None):
        if not time.time() < self.expires or self.until is not None and time.monotonic() >= self.until:
            return False
        if source is not None:
            return (right == "source" and source != self.cid and source in self.sources
                    and self.fed.edge_allowed(self.peer, source, "live"))
        return right in self.rights and self.fed.edge_allowed(self.peer, self.cid, right)

    def renew(self, current):
        # A renewal may extend only the same, still-authorised route. No
        # restart after a timeout, a scheduled patrol, or a manual takeover.
        if (not self.patrol or self.patrol != current.patrol or self.peer["site"] != current.peer["site"]
                or not self("ptz_patrol") or not current("ptz_patrol")):
            abort(403)
        self.until = time.monotonic() + 8


def renew_patrol(fed, peer, cid, check, token, expires):
    """Limit remote manual patrols to a live session on both sites."""
    def current():
        if not check():
            raise FederationError(403)

    payload = dict(action="patrol_keep", rights=["ptz_patrol"], patrol_session=token, expires=expires)
    while not fed.state["ptz"].quit.wait(5):
        try:
            current()
            fed.post(peer, cid, "ptz_patrol", payload, before_send=current)
        except FederationError:
            return


def register_ptz(app, fed, access, path):
    def edge_ptz(peer, cid, data):
        permitted = EdgeAccess(fed, peer, cid, data)
        if data.get("action") == "patrol_keep":
            channel = fed.state["ptz"].channel(cid)
            patrol = channel.patrol_allowed
            if not channel.next_stop or not isinstance(patrol, EdgeAccess):
                abort(409)
            patrol.renew(permitted)
            return {"ok": True}
        camera = fed.db.camera_by_id(cid)
        result = fed.state["control_ptz"](camera, data, permitted)
        if permitted.patrol and result.status_code == 200:
            return dict(result.get_json(), leased=True)
        return result

    for action in ("ptz", "ptz_state", "ptz_gesture", *PTZ_ACTIONS):
        fed.handler(action)(edge_ptz)

    @app.post(path)
    @app.login_required
    def federation_ptz(site, camera_id):
        data = request.form.to_dict()
        command = data.get("action", "move")
        action = ACTIONS.get(command)
        if not action:
            abort(400)
        if action == "live":
            action = "ptz_state"
        elif action == "ptz" and (command != "move" or data.get("fine") == "1" or data.get("hold") == "1"):
            # A 1.0 edge interprets every "ptz" payload as a coarse tap.
            action = "ptz_gesture"
        uid, sid = app.current_user()["id"], session["sid"]
        peer, lease = access(site, camera_id, action)
        for key in ("csrf_token", "source_ids", "patrol_session"):
            data.pop(key, None)

        def delegation():
            user = fed.db.viewer_session(uid, sid)
            if not user:
                raise FederationError(403)
            rights = [r for r in MANAGEMENT if fed.allowed(uid, site, camera_id, r, user=user)]
            sources = []
            if (data.get("editor") == "1" or command in ("state", "configure", "save")) and "ptz_settings" in rights:
                # Only this site's IDs have meaning on this edge. Recheck
                # before sending and before disclosing any names to the UI.
                sources = sorted(cid for cid, cam in fed._snapshot(peer).items()
                                 if cid != camera_id and cam["enabled"]
                                 and fed.allowed(uid, site, cid, "live", user=user))
            return rights, sources

        def current():
            if not lease.allowed() or (data["rights"], data["source_ids"]) != delegation():
                raise FederationError(403)

        session_row = fed.db._one("SELECT expires FROM login_sessions WHERE id=? AND user_id=?", (sid, uid))
        if not session_row:
            abort(403)
        data["expires"] = session_row["expires"]
        if command == "patrol" and data.get("start") == "1":
            data["patrol_session"] = secrets.token_hex(16)
        try:
            data["rights"], data["source_ids"] = delegation()
            result = fed.post(peer, camera_id, action, data, before_send=current)
            current()
            if data.get("patrol_session") and result.pop("leased", False):
                # Never retry the initial command, even after a lost reply.
                threading.Thread(target=renew_patrol, daemon=True, name="remote-patrol",
                                 args=(fed, peer, camera_id, lease.check, data["patrol_session"], data["expires"])).start()
            return result
        except FederationError as error:
            return {"error": "ptz_unconfirmed"}, error.status
