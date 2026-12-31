"""Render the actual templates in all supported languages without a camera or Flask server."""
import unittest
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from string import Formatter
import jinja2
from markupsafe import escape
base = Path(__file__).resolve().parents[1] / 'source' / 'akealens'
sys.path.insert(0,str(base.parent))
from akealens import i18n, __version__, __build__
from akealens.runtime_settings import FIELDS


def environment(lang):
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(base/'templates')),autoescape=True)
    user = dict(id=1,display_name='Original Camera Owner',username='owner',role='admin',origin='local',active=True)
    from akealens.runtime_settings import BY_KEY, FACTORY
    from akealens.cameras import RECORDING_KEYS
    from akealens.permission_groups import row_state, summary
    env.globals.update(permission_row=row_state, permission_summary=summary)
    env.globals['recording_form'] = lambda camera: ([BY_KEY[k] for k in RECORDING_KEYS], FACTORY, False, FACTORY['motion_events'])
    env.globals.update(release_version=__version__,release_build=__build__,url_for=lambda name,**kw:'/'+name+('/'+str(kw['camera_id']) if 'camera_id' in kw else ''),
        csrf_token=lambda:'test',current_user=lambda:user,preferences=lambda:{},get_flashed_messages=lambda **kw:[],
        ui_language=lambda:lang,ui_languages=i18n.LANGUAGE_OPTIONS,ui_locale=i18n.browser_locale,ui_messages=i18n.ui_messages,t=i18n.t,pending_title=i18n.pending_title,pending_group=i18n.pending_group,
        request=SimpleNamespace(full_path='/?view=list',form={},args={}),
        management_cameras=lambda:[], camera_account_username=lambda camera:'',
        credential_mode=lambda camera,kind:'individual' if kind=='local' else 'none',
        credential_profiles=lambda kind:[], camera_audio_state=lambda cid:{},
        permissions_context=lambda:([],[],set(),{}), users_losing_last_camera=lambda _:[])
    env.globals["remember_available"]=lambda:True
    env.filters.update(session_date=str, audit_date=str)
    return env


def render_all():
    cam = dict(recording={},id=1,name='Tapo Original 123',host='192.168.1.10',port=554,onvif_port=2020,stream='stream1',enabled=True,status='online',running=True,owner_name='Owner',online=True,last_motion='–',last_upload='–',pending_clips=0,last_error=None,count=1,used='1 MB')
    settings=SimpleNamespace(hls_profile='HD',max_export_hours=24,daily_export_enabled=True,local_keep_days=0,local_quota_gb=0,disk_min_free_gb=1)
    user=dict(id=1,display_name='Owner',username='owner',role='admin',origin='local',active=True)
    video=dict(title='Tapo 2026-12-05 event 09-30-00',kind='file',ref='/media/1/Tapo%202026-12-05.mp4',thumbnail=None,watchable=True,pending=False,published='2026-12-05',url=None,source='Lokal',size='1 MB')
    common=dict(network_storage=lambda: dict(mode='local', days=90),credential_states={'local': (False, []), 'tapo': (False, [])}, credential_sources=[], prefs={},settings=settings,cameras=[cam],camera=cam,can_add_camera=True,users=[user],quotas={1:None},shown={'Public URL':'https://example.invalid'},result=SimpleNamespace(ok=True,tcp=True,rtsp=True,onvif=True,detail='RTSP and ONVIF capability reachable; event delivery is not tested.'),configured=True,disk_used='1 MB',disk_total='10 GB',disk_percent=1,disk_free='9 GB',usage='1 MB',count=1,oldest='2026-12-05',today_bytes='1 MB',duration_label='1 min',indexed_count=1,keep=30,quota=0,keep_override=30,quota_override=None,is_admin=True,path='/data/videos',files={'playlists':[dict(id='2026-12-05',title='Tapo 2026-12-05',url=None,videos=[video])]},pending=[],local_warnings=[],entries=[],permission_counts={1:1},permission_cameras=[cam],
        health=dict(checks={},cameras={},events=[],sensors={},issues=0),
        turn_external=dict(state='optional'))
    for lang in i18n.LANGUAGES:
        with patch.object(i18n,'language',return_value=lang):
            env=environment(lang)
            for file in sorted((base/'templates').glob('*.html')):
                if file.name in ("network.html", "file_browser.html", "settings_nav.html", "setting_help.html", "camera_info.html", "manage_widgets.html",
                                  "camera_picker.html", "camera_evidence.html", "diagnostic_widgets.html", "health_snapshot.html",
                                  "tools.html","recorder_panel.html","recording_integrity.html", "system_performance.html"): continue
                context = dict(common)
                if file.name == 'managed_retention.html':
                    context.update(peer={'site': 'a', 'name': 'Remote'}, report=dict(previous=30, days=10,
                                   preview=dict(free=10000, used=500, due=dict(total=0),
                                                risk=dict(total=1, count=1, oldest='2024-01-01', newest='2024-01-01'))))
                if file.name == 'federation.html':
                    from akealens.federation_labels import _MESSAGES
                    context.update(f=_MESSAGES[lang], rows=[cam], actions=('live','archive','talk','export','ptz'),
                                   fed=SimpleNamespace(local_name='Office', config={'site':'local'}),
                                   config={'in':{},'out':{}})
                if file.name == 'home_assistant.html':
                    context.update(rows=[cam], grants={'1':['media']}, settings_tab='integrations',
                                   scopes=('control','media','ptz'))
                if file.name=='setup_checks.html':
                    context.update(tab='tools', defaults={f.key:f.default for f in FIELDS}, modes=('Minimum','Normal','Debug'), capacities=(1000,5000), options={f.key:f.default for f in FIELDS}, incidents=SimpleNamespace(mode=(0,()),errors=0,enabled=True),
                                   now=1, reports=[], ping_enabled=True, integrity_enabled=True,
                                   credential_sources=[cam])
                if file.name=='settings_review.html':
                    context.update(changes={'disk_min_free_gb':'impact_space'},
                                   current={'disk_min_free_gb':2},proposed={'disk_min_free_gb':50},
                                   storage=['disk_min_free_gb'],warnings=[],payload={},archives=[(1,cam['name'])],
                                   preview=dict(incomplete=True, used=None, free=None, pause=True))
                html=env.get_template(file.name).render(**context)
                if file.name=='setup_checks.html':
                    html += env.get_template(file.name).render(**dict(context,tab='recorder'))
                    html += env.get_template(file.name).render(**dict(context,tab='logs'))
                    for recording,recorder in ((False,False),(True,False),(False,True)):
                        disabled = env.get_template(file.name).render(**dict(context,integrity_enabled=recording,
                            incidents=SimpleNamespace(mode=(0,()),errors=0,enabled=recorder)))
                        assert disabled.count('class="settings-check settings-label"') == 4
                        html += disabled
                    for key in ('diag_tools','rec_snapshot','log_title','setting_integrity_enabled','help_integrity_enabled','integrity_unmonitored'):
                        assert str(escape(i18n.t(key))) in html,(lang,key)
                if file.name=='settings_review.html':
                    assert str(escape(i18n.t('impact_delete'))) in html
                if file.name=='settings.html':
                    for group in ('normal','advanced'):
                        vals={f.key:f.default for f in FIELDS}
                        settings_html=env.get_template(file.name).render(**common,group=group,fields=[f for f in FIELDS if f.group==group],values=vals,defaults=vals,load_error=False,restart_pending=True,infrastructure=[('DATA_DIR','/data')])
                        import re
                        expected = list(dict.fromkeys(f.category for f in FIELDS if f.group==group))
                        assert "settings-infra" not in settings_html and "DATA_DIR" not in settings_html
                        assert re.findall(r'data-settings-category="([^"]+)"', settings_html)==expected, (lang,group)
                        for category in expected:
                            assert str(escape(i18n.t(category))) in settings_html
                        assert settings_html.count('class="settings-form"')==1
                        for f in FIELDS:
                            if f.group==group:
                                assert str(escape(i18n.t('setting_'+f.key))) in settings_html and str(escape(i18n.t('help_'+f.key))) in settings_html
                                if f.kind in ('int','float'):
                                    assert f'{f.low}–{f.high}' in settings_html
                        assert 'name="confirm"' not in settings_html.split('class="settings-form">',1)[1].split('</form>',1)[0]
                assert f'<html lang="{lang}"' in html,(lang,file.name)
                assert f'value="{lang}" selected' in html,(lang,file.name)
                assert '/set_language' in html
                import re
                catalog = re.search(r'<script type="application/json" id="ui-messages">(.*?)</script>', html, re.S)
                expected = i18n.CATALOGS[lang]
                if file.name == 'login.html':
                    expected = {key: expected[key] for key in i18n.LOGIN_KEYS}
                    assert len(catalog.group(1)) < 2048
                assert json.loads(catalog.group(1)) == expected
                assert f'data-ui-locale="{i18n.LANGUAGE_INFO[lang][1]}"' in html
                assert i18n.t('Language') in html
                if file.name=='dashboard.html':
                    assert video['title'] in html and video['ref'] in html
                if file.name=='timeline.html':
                    assert i18n.t('Sprechen') in html and cam['name'] in html
                    assert html.count('id="nvr-live"') == 1
                    assert 'id="nvr-live-edge"' not in html and 'id="nvr-live-audio"' not in html
                    assert html.index('id="nvr-quality"') < html.index('id="nvr-live"') < html.index('id="nvr-live-stop"')
                if file.name=='camera_view.html':
                    info_html=env.get_template(file.name).render(**common,auth_mode='camera',
                        data={'info':{'model':'C200','hardware':'5.0','firmware':'1.4.6'},
                              'motion':{'enabled':True,'sensitivity':50},'person':None})
                    assert 'C200' in info_html and 'motion-sensitivity' in info_html
                    assert 'person-sensitivity' not in info_html
                    assert str(escape(i18n.t('camera_info_unavailable'))) in info_html
                if file.name=='camera_form.html':assert str(escape(i18n.t('camera_account_help'))) in html
            print(f'{lang}: all templates rendered; original titles and paths unchanged')
    fields=lambda s:{n for _,n,_,_ in Formatter().parse(s) if n is not None}
    reference=i18n.CATALOGS['en']
    for lang,catalog in i18n.CATALOGS.items():
        assert set(catalog)==set(reference), lang
        for key, text in catalog.items():
            assert text and fields(text)==fields(reference[key]), (lang,key)
    assert not (base/'translations.json').exists()
    assert set(p.stem for p in (base/'locales').glob('*.json')) == set(i18n.LANGUAGES)
    # Simulate a missing French translation; both server and browser must fall back to English.
    with patch.object(i18n,'language',return_value='fr'), patch.dict(i18n.CATALOGS,fr={}):
        assert i18n.t('Language') == reference['Language']
        assert i18n.ui_messages() == reference
    print(f'{len(reference)} keys across {len(i18n.LANGUAGES)} locale files; browser/server parity and English fallback OK')

class TranslationTests(unittest.TestCase):
    def test_render_all(self):
        render_all()


if __name__=='__main__':
    unittest.main()
