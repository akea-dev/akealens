"""Presentation groups for roles and shares. Storage and the wire stay granular."""

from werkzeug.exceptions import BadRequest

from .roles import LOCAL_ACTIONS, PTZ_ACTIONS, actions

ARCHIVE = frozenset(("archive", "export"))
PTZ_LEVELS = {
    "off": frozenset(),
    "control": frozenset(("ptz", "ptz_recall", "ptz_patrol")),
    "management": frozenset(("ptz", *PTZ_ACTIONS)),
}
_PTZ = PTZ_LEVELS["management"]
CHECKBOXES = ("live", "talk", "archive", "delete", "purge")


def ptz_level(rights):
    """Only *exact* sets have a level. Partial grants must never round up."""
    granted = _PTZ.intersection(rights)
    return next((name for name, group in PTZ_LEVELS.items() if granted == group), None)


def ptz_labels(rights):
    level = ptz_level(rights)
    if level == "off":
        return []
    if level:
        return ["rights_ptz_" + level]
    return ["rights_ptz_move" if key == "ptz" else key
            for key in ("ptz", *PTZ_ACTIONS) if key in rights]


def summary(rights):
    """Keep every older restriction visible without advertising a separate export grant."""
    keys = [key for key in ("live", "talk") if key in rights]
    keys.extend(ptz_labels(rights))
    if "archive" in rights:
        keys.append("archive" if "export" in rights else "rights_playback")
    keys.extend(key for key in ("delete", "purge") if key in rights)
    return keys


def row_state(before, available):
    """Distinguish the saved role from the effective intersection with a peer."""
    visible = set(before).intersection(available)
    level = ptz_level(before)
    limited = bool((_PTZ.intersection(before)) - set(available))
    return dict(
        level="keep" if limited or level is None else level,
        choices=[name for name, group in PTZ_LEVELS.items()
                 if not group or "live" in available and group.issubset(available)],
        saved=ptz_labels(before),
        effective=ptz_labels(visible),
        limited=limited,
        playback="archive" in visible and "export" not in visible,
    )


def read_row(form, key, before, available=LOCAL_ACTIONS, *, copy=False):
    """Accept an explicit grouped form, retaining hidden rights on an unrelated edit.

    An old peer may cap an otherwise complete role. Do not collapse stored management
    to the current cap or infer export from a playback-only share on reconnection.
    """
    before, available = set(before), set(available)
    values = set(form.getlist("camera-" + key)).intersection(CHECKBOXES, available)
    if not copy:
        values.update(before - available)
    levels = form.getlist("ptz-" + key)
    if len(levels) > 1:
        raise BadRequest()
    level = levels[0] if levels else "keep"
    if level == "keep":
        values.update(_PTZ.intersection(before, available))
    elif level in PTZ_LEVELS and PTZ_LEVELS[level].issubset(available):
        values.difference_update(_PTZ)
        values.update(PTZ_LEVELS[level])
    else:
        raise BadRequest()

    if "archive" in values and "export" in available:
        # A checked legacy box is still playback only. The conversion notice
        # identifies the affected camera and role before an explicit opt-in.
        if "archive" not in before or "export" in before or form.get("convert-" + key) == "1":
            values.add("export")
    return set(actions(values, local=True))
