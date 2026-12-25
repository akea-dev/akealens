"""Verify brand, locale parity, legacy archive conventions and Compose migration."""
from pathlib import Path
from unittest.mock import patch
from test_i18n import environment, i18n, base
from akealens import __version__, __build__

root = base.parents[1]
for lang in i18n.LANGUAGES:
    with patch.object(i18n, 'language', return_value=lang):
        page = environment(lang).get_template('login.html').render(release_version=__version__)
        assert '<meta name="application-name" content="Akealens">' in page
        assert 'apple-touch-icon' in page and 'Akealens' in page
        assert 'Tapo Surveillance' not in page
        assert f"<span>Version <strong>{__version__}</strong> · Build {__build__}</span></div></footer>" in page
assert (base/'static/apple-touch-icon.png').read_bytes().startswith(b'\x89PNG')
assert 'akealensT' in (base/'static/i18n.js').read_text()
assert 'from akealens.__main__ import main' in (base.parent/'tapo_web/__main__.py').read_text()
assert 'tapo.db' in (base/'app.py').read_text()
assert 'tapo://' in (base/'gateway.py').read_text()
assert 'playlist_prefix=\'Tapo\'' in (base/'timeline.py').read_text()
assert 'Akealens-Kamera-' in (base/'daily_export.py').read_text()
assert 'akealens/static/vendor/hls' in (base.parent/'fetch_hls.py').read_text()
compose = (root/'compose.yaml').read_text()
for literal in ('name: akealens', '  akealens:', 'image: akealens:local', 'container_name: akealens',
                '"akealens", "run"', 'akealens.env', '/run/akealens-live:', '/run/akealens-go2rtc:',
                'healthcheck:', '/healthz', '- tapo-web'):
    assert literal in compose, literal
assert '/run/akealens-live' in (base/'live.py').read_text()
assert '/run/akealens-go2rtc' in (base/'gateway.py').read_text()
assert not (root/'prepare-akealens-compose.py').exists()
assert 'prepare-akealens-compose.py' not in (root/'README.md').read_text()
assert 'dockerfile: ../Dockerfile' in compose
print('Akealens identity, all registered languages, legacy archive compatibility, active Compose checks OK')
