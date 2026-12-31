"""Render real settings pages and check contextual help without Flask or cameras."""
import re
import os
from unittest.mock import patch
from playwright.sync_api import sync_playwright
from test_i18n import environment, i18n, base
from akealens.runtime_settings import FIELDS
camera = dict(recording={},id=1,name='Example',host='192.168.1.50',port=554,onvif_port=2020,stream='stream1',enabled=True,status='online',last_error=None)
user = dict(id=2,display_name='Example user',username='viewer',role='user',origin='local',active=True)
infra = ['DATA_DIR','STORAGE_LOCAL_ROOT','PUBLIC_URL','TZ','PORT','ONVIF_WEBHOOK_PORT','TRUSTED_PROXY_HOPS','ALLOW_PRIVATE_HOSTS']
values = {field.key:field.default for field in FIELDS}
common = dict(settings={}, credential_states={'local': (False, []), 'tapo': (False, [])},
              credential_sources=[], selected=user, permission_cameras=[camera], permission_counts={2:1}, excluded=set(), camera=camera,cameras=[camera],users=[user],prefs={},configured=True,result=None,local_warnings=[])
with sync_playwright() as playwright:
    browser=playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),args=['--no-sandbox','--disable-dev-shm-usage'])
    page=browser.new_page(viewport={'width':320,'height':650},has_touch=True,is_mobile=True)
    page.set_default_timeout(4000)
    errors=[]
    page.on('pageerror',lambda error:errors.append(str(error)))
    for lang in ((os.environ['TEST_LANG'],) if 'TEST_LANG' in os.environ else i18n.LANGUAGES):
        with patch.object(i18n,'language',return_value=lang):
            env=environment(lang)
            pages=[]
            for group in ('normal','advanced','remote'):
                fields=[f for f in FIELDS if f.group==group]
                pages.append(('settings.html',dict(group=group,fields=fields,values=values,defaults=values,load_error=False,restart_pending=False,infrastructure=[(k,'example') for k in infra]),set(f.key for f in fields)|{'settings_reset'}|({'turn_proxy'} if any(f.category=='settings_category_remote' for f in fields) else set())))
            pages += [('camera_form.html',{}, {'camera_name','camera_host','camera_user','camera_password','camera_stream','credential_local','credential_tapo','talk_password'}),('camera_view.html',{}, {'camera_name','camera_host','camera_user','camera_password','camera_stream','credential_local','credential_tapo','talk_password','camera_delete','camera_test','camera_deactivate','camera_audio','motion_events','motion_pre_seconds','motion_post_seconds'}),('admin.html',{}, {'username','display_name','role','new_password','repeat_password','active','delete_account'}),('profile.html',{}, {'language','appearance','preferred_camera','preferred_quality','preferred_zoom','play_audio','active_sessions','current_password','new_password','repeat_password'})]
            for name,kwargs,keys in pages:
                if name == 'camera_form.html':
                    keys.update(('ptz_inverted', 'credential_first_local', 'credential_first_tapo'))
                elif name == 'camera_view.html':
                    keys.update(('ptz_inverted', 'camera_talkback', 'camera_api'))
                if name=='profile.html':env.globals['current_user']=lambda:user
                html=env.get_template(name).render(**common,**kwargs)
                html=re.sub(r'<script\b[^>]*>.*?</script>|<link\b[^>]*>','',html,flags=re.S)
                page.set_content(html)
                page.add_style_tag(content=(base/'static/app.css').read_text())
                page.add_script_tag(content=(base/'static/setting-help.js').read_text())
                if name=='admin.html':
                    page.add_script_tag(content=(base/'static/manage.js').read_text())
                page.evaluate("window.submitted=0;document.addEventListener('submit', e=>{e.preventDefault();window.submitted++})")
                page.evaluate("document.querySelectorAll('main details').forEach(e=>e.open=true)")
                def form_values():return page.evaluate("Array.from(document.querySelectorAll('main input,main select')).map(e=>[e.name,e.value,e.checked])")
                before=form_values()
                if name=='settings.html':
                    form=page.locator('form.settings-form')
                    assert form.count()==1
                    expected=list(dict.fromkeys(f.category for f in FIELDS if f.group==kwargs['group']))
                    assert not form.locator('.settings-infra').count()
                    cards=form.locator('[data-settings-category]')
                    assert cards.evaluate_all('es=>es.map(e=>e.dataset.settingsCategory)')==expected
                    for f in FIELDS:
                        controls=form.locator(f'[name="{f.key}"]')
                        if f.group!=kwargs['group']:
                            assert controls.count()==0
                            continue
                        assert controls.count()==1
                        if f.kind=='events':
                            assert controls.locator('option').evaluate_all('options => options.map(e => e.value)') == ['IsMotion','IsPeople','Continuous']
                        assert controls.evaluate_all('es=>es.every(e=>e.form===e.closest("form.settings-form") && e.closest("[data-settings-category]").dataset.settingsCategory==='+repr(f.category)+')')
                    assert form.locator('button[name="action"][value="save"]').count()==1
                    assert form.locator('button[name="action"][value="reset"]').count()==1
                triggers=page.locator('.setting-help-trigger')
                actual=set(triggers.evaluate_all('es=>es.map(e=>e.dataset.helpKey)'))
                assert actual==keys,(name,actual,keys)
                for key in sorted(keys):
                    trigger=page.locator(f'[data-help-key="{key}"]').first
                    assert trigger.get_attribute('type')=='button'
                    core=trigger.get_attribute('data-help-text')
                    extra=trigger.get_attribute('data-help-extra')
                    expected='\n\n'.join(filter(None, (core, extra)))
                    translated=i18n.CATALOGS[lang].get('help_'+key)
                    if translated:
                        assert translated in expected,(lang, name, key)
                        # Chinese conveys the same information in fewer characters.
                        assert len(translated) > (20 if lang == 'zh-CN' else 45)
                    assert core and core.strip() and not core.startswith('help_'), (lang, name, key)
                    enclosing = trigger.evaluate('e=>e.closest(".manage-dialog")?.id || null')
                    if enclosing:
                        page.locator(f'[data-manage-open="{enclosing}"]').click()
                    trigger.tap()
                    assert page.locator('#setting-help-dialog').evaluate('e=>e.open'),(lang,name,key)
                    assert page.locator('#setting-help-text').text_content()==expected
                    box=page.locator('#setting-help-dialog').bounding_box()
                    assert box['x']>=0 and box['x']+box['width']<=320.5,(lang,name,key,box)
                    page.locator('.setting-help-close').click()
                    page.wait_for_function("!document.querySelector('#setting-help-dialog').open")
                    if enclosing:
                        page.locator('#'+enclosing+' [data-manage-close]').click()
                first=triggers.first
                enclosing=first.evaluate('e=>e.closest(".manage-dialog")?.id || null')
                if enclosing:
                    page.locator(f'[data-manage-open="{enclosing}"]').click()
                first.click();page.keyboard.press('Escape')
                page.wait_for_function("!document.querySelector('#setting-help-dialog').open")
                page.wait_for_function("document.activeElement.classList.contains('setting-help-trigger')")
                assert first.evaluate('e=>document.activeElement===e')
                page.evaluate("document.documentElement.dataset.theme='dark'")
                first.click();page.locator('.setting-help-done').click()
                if enclosing:
                    page.locator('#'+enclosing+' [data-manage-close]').click()
                for width in (320,375,1280):
                    page.set_viewport_size({'width':width,'height':650})
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'),(lang,name,width,page.evaluate('document.documentElement.scrollWidth'))
                page.set_viewport_size({'width':320,'height':650})
                assert form_values()==before and page.evaluate('window.submitted')==0
                print(lang,name,len(keys),'help topics OK',flush=True)
    assert not errors,errors
    browser.close()
