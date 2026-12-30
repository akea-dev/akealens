"""Present a signed recording preview in the editor's language."""
from .camera_recording import POLICIES
from .i18n import CATALOGS, t


def warning(preview, language=None):
    # A managed editor can request its own locale. Preserve the original
    # review/warning response for controllers that predate this hint.
    catalog = CATALOGS.get(language) if isinstance(language, str) else None

    def label(key):
        return catalog.get(key, CATALOGS['en'].get(key, key)) if catalog else t(key)

    def describe(key, value, default):
        actual = default if value is None else value
        if key == 'motion_events':
            text = label(POLICIES[actual])
        elif key == 'native_audio':
            text = 'MOV / G.711' if actual else 'MP4 / AAC'
        else:
            text = f'{actual} s'
        return f"{label('camera_system_default')} ({text})" if value is None else text

    summary = [preview.name]
    if preview.quality:
        old, new = preview.quality
        summary.append(f"{label('Video quality')} · {old} → {new}")
    for key, old, new, default in preview.changes:
        summary.append(f"{label('setting_' + key)} · {describe(key, old, default)} → {describe(key, new, default)}")
    summary.append(label('impact_camera' if preview.quality else 'camera_audio_change'))
    return '\n'.join(summary)
