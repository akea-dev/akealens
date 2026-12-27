"""Presentation-only translations. No locale-dependent storage, filenames or worker state."""
import json
from pathlib import Path

# One registry for accepted codes, native labels and browser date formats.
LANGUAGE_INFO = {
    # Native Latin labels alphabetically, then Cyrillic, Thai and Han.
    'de': ('Deutsch', 'de-CH'),
    'en': ('English', 'en-GB'),
    'es': ('Español', 'es-ES'),
    'fr': ('Français', 'fr-FR'),
    'it': ('Italiano', 'it-IT'),
    'ru': ('Русский', 'ru-RU'),
    'th': ('ไทย', 'th-TH-u-ca-gregory-nu-latn'),
    'zh-CN': ('简体中文', 'zh-CN'),
}
LANGUAGES = tuple(LANGUAGE_INFO)
LANGUAGE_OPTIONS = tuple((code, info[0]) for code, info in LANGUAGE_INFO.items())
COOKIE = 'tapo_ui_language'  # Keep existing browser preferences compatible.
LOCALE_DIR = Path(__file__).with_name('locales')


def load_catalogs():
    """Load UTF-8 catalogs once. English is the fallback for missing keys."""
    catalogs = {}
    for code in LANGUAGES:
        with (LOCALE_DIR / f'{code}.json').open(encoding='utf-8') as file:
            catalog = json.load(file)
        if not isinstance(catalog, dict) or not all(isinstance(v, str) for v in catalog.values()):
            raise ValueError(f'Invalid locale catalog: {code}')
        catalogs[code] = catalog
    return catalogs


CATALOGS = load_catalogs()


def browser_locale():
    return LANGUAGE_INFO[language()][1]


# Only shared shell scripts run before sign-in. Keep their fallback strings
# inline so a failed or cached asset cannot block login.
LOGIN_KEYS = ('Video', 'Aktuell · ', 'Aktualisierung fehlgeschlagen – ', 'Seite ggf. neu laden',
              'settings_invalid', 'Fullscreen unavailable')


def ui_messages(login=False):
    """Expose only the active catalog, with English filling missing entries.

    The template serializes this as inert JSON before the player scripts run.
    No async fetch or duplicate generated translation bundle is necessary.
    """
    if login:
        return {key: t(key) for key in LOGIN_KEYS}
    return {**CATALOGS['en'], **CATALOGS[language()]}


def request_preferences(uid):
    """Keep the preference snapshot local to this request and account."""
    from flask import current_app, request
    cache = request.environ.setdefault('akealens.preferences', {})
    if uid not in cache:
        cache[uid] = current_app.extensions['akealens']['db'].preferences(uid)
    return cache[uid]


def save_preferences(uid, **values):
    from flask import current_app, request
    current_app.extensions['akealens']['db'].save_preferences(uid, **values)
    request.environ.get('akealens.preferences', {}).pop(uid, None)


def language():
    from flask import has_request_context, request, current_app
    if has_request_context() and hasattr(current_app, "current_user"):
        user = current_app.current_user()
        if user:
            saved = request_preferences(user["id"]).get("language")
            if saved in LANGUAGES: return saved
    choice = request.cookies.get(COOKIE) if has_request_context() else None
    return choice if choice in LANGUAGES else 'de'


def t(key, **values):
    if key is None:
        return ''
    text = CATALOGS[language()].get(key, CATALOGS['en'].get(key, key))
    return text.format(**values) if values else text


def host_detail(message):
    if message.startswith('cannot resolve '):
        return t('resolve_host', host=message[len('cannot resolve '):])
    if message.endswith(' resolves to a non-public address, which is not allowed'):
        return t('nonpublic_host', host=message.split(' resolves to ',1)[0])
    if message.endswith(' has no address'):
        return t('host_no_address', host=message[:-len(' has no address')])
    return t(message)


def pending_title(title):
    prefix = 'Motion at '
    return t('motion_at', time=title[len(prefix):]) if title.startswith(prefix) else title


def pending_group(title):
    suffix = 'Ausstehende lokale Speicherung'
    return title[:-len(suffix)] + t(suffix) if title.endswith(suffix) else title
