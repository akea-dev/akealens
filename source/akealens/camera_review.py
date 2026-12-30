"""Present signed camera previews in the editor's language."""
from .camera_recording import POLICIES
from .i18n import CATALOGS, t


def _labels(language):
    # A managed editor can request its own locale. Preserve the original
    # review/warning response for controllers that predate this hint.
    catalog = CATALOGS.get(language) if isinstance(language, str) else None

    if not catalog:
        return t

    def label(key, **values):
        text = catalog.get(key, CATALOGS['en'].get(key, key))
        return text.format(**values) if values else text

    return label


def connection_warning(preview, language=None):
    label = _labels(language)
    warnings = [label('impact_camera')] if preview.disruptive else []
    if preview.detach_profile is not None:
        warnings.append(label('camera_detach', name=preview.name, profile=preview.detach_profile))
    return '\n'.join(warnings)


def warning(preview, language=None):
    label = _labels(language)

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
