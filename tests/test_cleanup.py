"""UI integration checks; no real server, database, or camera needed."""
from unittest.mock import patch
from test_i18n import environment, i18n, base

cam=dict(recording={},id=1,name='Test Camera',host='192.168.1.10',port=554,onvif_port=2020,stream='stream1',enabled=True,status='online',online=True,last_motion='–',last_upload='–',pending_clips=0,last_error=None)
for lang in i18n.LANGUAGES:
    with patch.object(i18n,'language',return_value=lang):
        env=environment(lang)
        old=env.globals['url_for']
        env.globals['url_for']=lambda name,**kw:old(name,**kw)+('?tab='+kw['tab'] if 'tab' in kw else '')
        args=dict(camera=cam,cameras=[cam],can_add_camera=True,configured=True,settings={'daily_export_enabled':True})
        page=env.get_template('timeline.html').render(**args)
        assert 'id="nvr-settings"' not in page and 'id="nvr-video"' in page
        assert '/camera_view/1#talk' not in page and 'id="nvr-talk-settings"' not in page
        assert '/live_page/' not in page
        html=env.get_template('camera_view.html').render(**args)
        assert 'id="talk"' in html and 'id="network"' in html
        assert '/talk_settings_save/1' not in html and 'name="confirm"' in html
        assert 'name="tapo_mode"' in html and '/admin_credentials' in html
        assert html.count('data-camera-panel') == 5
        assert '/live_page/' not in html
        assert '/settings_page?tab=advanced' not in html and '/admin' in html
        assert '/cameras_index' in html and '/storage_page' in html and '/setup_checks' in html
        assert 'class="settings-tabs"' not in html
        env.globals['current_user']=lambda:dict(id=2,role='user',display_name='Regular user')
        html=env.get_template('timeline.html').render(**args)
        assert '/settings_page' not in html and '/admin' not in html
        assert 'id="nvr-talk-settings"' not in html and 'id="nvr-talk"' in html and '/profile' in html
        print(lang, 'central menu, camera settings, old live links removed, role-dependent drawer OK')
for name in ('templates/live.html','static/live.js','templates/camera_guide.html','templates/talk_settings.html'):
    assert not (base/name).exists(), name
