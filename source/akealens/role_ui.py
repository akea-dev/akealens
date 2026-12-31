"""Administrator role editor. A stale form must not overwrite another admin's edits."""

import hashlib
import json
import sqlite3

from flask import abort, flash, redirect, render_template, request, url_for

from .federation_labels import labels
from .federation_sites import CONFIG
from .i18n import CATALOGS, t
from .permission_groups import read_row, row_state, summary
from .roles import LOCAL_ACTIONS, BUILTINS, actions, grant


def _sites(state):
    fed = state["federation"]
    sites = [dict(id="local", name=t("local_cameras"), cameras=[
        dict(c, grants=LOCAL_ACTIONS) for c in state["db"].permission_cameras()])]
    with fed.lock:
        for site, peer in fed.config["out"].items():
            sites.append(dict(id=site, name=peer["name"], cameras=list(fed._snapshot(peer).values())))
    return sites


def _review(state, role, names):
    db = state["db"]
    if role != "new" and role not in names:
        abort(404)
    federation = state["federation"]
    sites = _sites(state)
    members = [(u["id"], u["created_at"], u["username"], u["active"])
               for u in db.list_users() if u["role"] == role]
    policy = db.role_policy(role)
    # Ignore volatile stream status, but detect changes in membership, grants and inventory.
    catalog = []
    selected = {}
    for site in sites:
        peer = federation.config["out"].get(site["id"])
        if peer:
            catalog.append((site["id"], peer["auth"], peer.get("removals", {}).get(role, {})))
        for camera in site["cameras"]:
            key = f"{site['id']}.{camera['id']}"
            catalog.append((key, camera["name"], camera["grants"]))
            if role == "new":
                selected[key] = []
            else:
                selected[key] = list(db.rights(role, camera["id"], site["id"]))
                if peer:
                    selected[key].extend(sorted(federation.deletion_rights(peer, role, camera["id"])))
    revision = hashlib.sha256(json.dumps([role, names.get(role), members, policy, catalog],
                                          sort_keys=True).encode()).hexdigest()
    return dict(role=role, sites=sites, members=[(name, active) for _, _, name, active in members],
                selected=selected, revision=revision,
                admin_remote_editable=any({"delete", "purge"}.intersection(c["grants"])
                                          for site in sites if site["id"] != "local" for c in site["cameras"]))


def _save_with_pairings(fed, role, name, policy, updates, operation):
    """Commit role and per-pairing exceptions together, publishing only after SQL success."""
    updated = fed.config["out"].copy()

    def write(conn, target):
        for site, peer in fed.config["out"].items():
            before = peer.get("removals", {})
            remaining = dict(before.get(target, {}))
            if operation in ("delete", "reset"):
                remaining.clear()
            for cid, methods in updates.get(site, {}).items():
                if methods:
                    remaining[cid] = sorted(methods)
                else:
                    remaining.pop(cid, None)
            if remaining == before.get(target, {}):
                continue
            removals = dict(before)
            if remaining:
                removals[target] = remaining
            else:
                removals.pop(target, None)
            updated[site] = dict(peer, removals=removals)
        if updated != fed.config["out"]:
            conn.execute("INSERT OR REPLACE INTO application_meta(key,value) VALUES (?,?)",
                         (CONFIG, json.dumps(dict(fed.config, out=updated), separators=(",", ":"))))

    db = fed.db
    if role == "admin":
        with db._lock, db._conn:
            write(db._conn, role)
        result = role, [], {}
    else:
        result = db.save_role(None if role == "new" or operation == "copy" else role,
                              name, policy, delete=operation == "delete", paired_write=write)
    fed.config = dict(fed.config, out=updated)
    return result


def register_roles(app, role_names):
    state = app.extensions["akealens"]
    db = state["db"]
    app.jinja_env.globals.update(permission_row=row_state, permission_summary=summary)

    @app.get("/settings/roles")
    @app.admin_required
    def admin_roles():
        role = request.args.get("role", "user")
        names = role_names()
        duplicate = request.args.get("copy") == "1" and role not in BUILTINS and role != "new"
        with state["federation"].lock:
            review = _review(state, role, names)
        if duplicate:
            # Do not preselect irreversible access when creating a copy.
            for key, rights in review["selected"].items():
                review["selected"][key] = [right for right in rights if right != "purge"
                                           and (key.startswith("local.") or right != "delete")]
        return render_template("security/roles.html", names=names, duplicate=duplicate,
                               f=dict(labels(), delete=t("recording_delete"), purge=t("recording_purge")),
                               actions=LOCAL_ACTIONS, future=grant({}, "new" if duplicate else role,
                                                                  "local", 0, control=True),
                               **review)

    @app.post("/settings/roles")
    @app.admin_required
    def admin_role_save():
        role = request.form["role"]
        operation = request.form["operation"]
        if ((role == "admin" and operation != "save") or operation not in ("save", "reset", "delete", "copy")
                or (operation == "reset" and role != "user")
                or (operation in ("delete", "copy") and role in (*BUILTINS, "new"))):
            abort(400)
        fed = state["federation"]
        with state["archive_lifecycle_lock"], state["camera_access_lock"], fed.lock:
            actor = app.current_user(refresh=True)
            if not actor or actor["role"] != "admin":
                abort(403)
            names = role_names()
            review = _review(state, role, names)
            if review["revision"] != request.form.get("revision"):
                flash("role_stale", "danger")
                return redirect(url_for("admin_roles", role=role))
            name = "user" if role == "user" else request.form.get("name", "").strip()
            updates = {}
            policy = {} if operation == "copy" else dict(db.role_policy(role))
            if operation == "reset":
                policy.clear()
            elif operation != "delete":
                if role not in BUILTINS and any(name.casefold() == c[b].casefold()
                                          for c in CATALOGS.values() for b in BUILTINS):
                    flash("role_invalid", "danger")
                    return redirect(url_for("admin_roles", role=role))
                # Only change the visible part of a grant. A peer withholding a camera
                # or a function must never erase a stored restriction or create a grant.
                for site in review["sites"]:
                    for camera in site["cameras"]:
                        key = f"{site['id']}.{camera['id']}"
                        available = set(camera["grants"])
                        previous = review["selected"][key]
                        if request.form.get("grouped") == "1" and role != "admin":
                            values = read_row(request.form, key, previous, available, copy=operation == "copy")
                        else:
                            # Old forms post precise granular grants. Administrators only
                            # edit remote removal exceptions, never their own fixed rights.
                            values = set(request.form.getlist("camera-" + key)) & available
                            if operation != "copy":
                                values |= set(previous) - available
                        local = site["id"] == "local"
                        if not local:
                            if role == "admin":
                                values.add("archive")
                            methods = set(actions(values, local=True)) & {"delete", "purge"}
                            updates.setdefault(site["id"], {})[str(camera["id"])] = methods
                        if role == "admin":
                            continue
                        chosen = actions(values, local=local)
                        if set(chosen) == set(db.rights(role, camera["id"], site["id"], default=True)):
                            policy.pop(key, None)
                        else:
                            policy[key] = chosen
            try:
                target, members, losses = _save_with_pairings(fed, role, name, policy, updates, operation)
            except (ValueError, sqlite3.IntegrityError):
                flash("role_invalid", "danger")
                return redirect(url_for("admin_roles", role=role))
            # Federation peers have their own live authorization check.
            for (site, cid), removed in losses.items():
                if site == "local":
                    for uid in members:
                        if removed.intersection(("live", "talk")):
                            state["revoke_webrtc"](uid, cid)
                        if "export" in removed:
                            state["exports"].invalidate(cid, user_id=uid)
        flash("account_saved", "success")
        return redirect(url_for("admin_roles", role="user" if operation == "delete" else target))
