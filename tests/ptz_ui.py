"""Exercise real SVG hit targets in the existing browser fixture."""
import os
from pathlib import Path


def check_controls(page, mobile):
    find = page.locator
    assert not find('#nvr-position,#nvr-fine,#nvr-probe').count()
    assert find('#nvr-ptz-settings').is_visible()
    find('#nvr-ptz-settings').click()
    find('#ptz-options').wait_for()
    assert find('#ptz-timezone').text_content() == 'Europe/Paris'
    assert find('#ptz-refresh').is_hidden()
    page.keyboard.press('Escape')
    find('#ptz-editor').wait_for(state='hidden')
    assert find('#nvr-ptz-pad').is_visible()
    assert find('#nvr-dial [data-direction]').count() == 8
    for fine in (False, True):
        for direction in ('left', 'up', 'down', 'right'):
            sector = find(f'[data-direction={direction}]' + ('[data-fine]' if fine else ':not([data-fine])'))
            page.evaluate('window.ptzCommands=[]')
            sector.tap() if mobile else sector.click()
            moves = page.evaluate('ptzCommands.filter(c=>c.action==="move")')
            assert len(moves) == 1 and moves[0]['direction'] == direction and int(moves[0]['fine']) == fine
    find('#nvr-pad-toggle').click()
    assert not find('#nvr-dial').is_visible() and find('#nvr-ptz-edges').is_visible()
    find('#nvr-pad-toggle').click()
    find('#nvr-set-home').click()
    assert find('#nvr-save-note').evaluate("e=>e.textContent.includes(akealensT('ptz_fixed'))")
    page.keyboard.press('Escape')
    assert find('#nvr-ptz-pad').is_visible() and not page.evaluate('!!window.fixedHome')
    find('#nvr-set-home').click()
    find('#nvr-save-confirm').click()
    assert page.evaluate("ptzCommands.some(c=>c.action==='set_home'&&c.mode==='camera'&&c.revision==='1')")
    find('#nvr-set-preset').click()
    find('#nvr-preset-name').fill('Garden')
    find('#nvr-save-confirm').click()
    find('#nvr-views .ptz-view').wait_for()
    assert find('#nvr-views .ptz-view').text_content() == 'Garden'
    find('#nvr-views .ptz-view').click()
    assert page.evaluate("ptzCommands.some(c=>c.action==='recall'&&c.preset==='gate')")

    # A single movement lease spans the entire press. Neither the normal
    # release nor a late begin response may send an additional movement.
    outer = find('[data-direction=up]:not([data-fine])')
    page.evaluate('window.ptzCommands=[]')
    outer.hover()
    page.mouse.down()
    assert find('.ptz-sector.is-pressed').count() == 1
    page.wait_for_function("ptzCommands.filter(c=>c.action==='keep').length>=2", timeout=2500)
    page.mouse.up()
    assert not find('.is-pressed').count()
    messages = page.evaluate('ptzCommands.filter(c=>c.action!=="state")')
    assert [c['action'] for c in messages] == ['begin'] + ['keep'] * (len(messages)-2) + ['stop']
    assert len({c['token'] for c in messages}) == 1 and 'cancel' not in messages[-1]

    page.evaluate('window.ptzCommands=[];window.delayBegin=true')
    outer.hover()
    page.mouse.down()
    page.wait_for_function('!!window.resolveBegin')
    page.mouse.up()
    page.evaluate('window.delayBegin=false;resolveBegin()')
    page.wait_for_timeout(380)
    assert page.evaluate('ptzCommands.map(c=>c.action)') == ['begin','stop']

    page.evaluate('window.ptzCommands=[];window.denyKeep=true')
    fine = find('[data-direction=right][data-fine]')
    fine.focus()
    page.keyboard.down('Space')
    page.wait_for_function("ptzCommands.some(c=>c.action==='stop'&&c.cancel==='1')", timeout=2500)
    page.keyboard.up('Space')
    assert not find('.is-pressed').count()
    assert page.evaluate("ptzCommands[0].fine==='1' && ptzCommands.filter(c=>c.action==='begin').length===1")
    page.evaluate('window.denyKeep=false')
    if mobile:
        # Chromium dispatches genuine touch cancellation and pointer capture.
        touch = page.context.new_cdp_session(page)
        fine.scroll_into_view_if_needed()
        box = fine.bounding_box()
        touch.send('Input.dispatchTouchEvent', dict(type='touchStart', touchPoints=[{
            'x': box['x'] + box['width']/2, 'y': box['y'] + box['height']/2}]))
        page.wait_for_function("ptzCommands.at(-1).action==='begin' || ptzCommands.at(-1).action==='keep'")
        touch.send('Input.dispatchTouchEvent', dict(type='touchCancel', touchPoints=[]))
        page.wait_for_function("ptzCommands.at(-1).cancel==='1' && !document.querySelector('.is-pressed')")

    if directory := os.environ.get('PTZ_CAPTURE_DIR'):
        capture(page, Path(directory))

    # Losing movement and recall grants mid-hold must drop both the lease
    # and previously displayed thumbnails. Management remains available.
    page.evaluate("""() => {
      window.ptzCommands=[];
      const camera = document.querySelector('#nvr-camera').selectedOptions[0];
      window.currentRights=camera.dataset.grants;
      window.changeRights=grants=>{
        camera.dataset.grants=grants;
        document.querySelector('#timeline-app').dispatchEvent(new Event('ptz-rights'));
      };
    }""")
    outer.hover()
    page.mouse.down()
    page.wait_for_function("ptzCommands.some(c=>c.action==='begin')")
    page.evaluate("changeRights('live ptz_manage')")
    page.mouse.up()
    assert page.evaluate("ptzCommands.some(c=>c.action==='stop' && c.cancel==='1')")
    assert find('#nvr-dial').is_hidden() and find('#nvr-set-home').is_hidden()
    assert find('#nvr-set-preset').is_visible()
    find('#nvr-views .ptz-more').first.click()
    assert find('#nvr-rename').is_visible() and find('#nvr-remove').is_enabled()
    assert not find('#nvr-views img,#nvr-views button.ptz-view').count()
    page.keyboard.press('Escape')
    page.evaluate("changeRights('live ptz_recall')")
    find('#nvr-views button.ptz-view').first.wait_for()
    assert not find('#nvr-views .ptz-more').count()
    assert find('#nvr-set-preset').is_hidden()
    page.evaluate('changeRights(currentRights)')
    outer.wait_for()
    find('#nvr-ptz-settings').click()
    find('#ptz-options').wait_for()
    page.evaluate("changeRights('live ptz ptz_patrol ptz_recall')")
    assert find('#ptz-editor').is_hidden() and find('#nvr-ptz-settings').is_hidden()
    page.evaluate('changeRights(currentRights)')
    outer.wait_for()


def capture(page, directory):
    """Private synthetic screenshots, with no access to cameras or recordings."""
    original = page.viewport_size
    theme = page.evaluate('document.documentElement.dataset.theme')
    page.evaluate("""() => {
      const canvas = document.createElement('canvas');
      canvas.width=960;canvas.height=540;
      const ctx=canvas.getContext('2d');
      const pattern=offset=>{
        const gradient=ctx.createLinearGradient(0,0,0,540);
        gradient.addColorStop(0,'#719bb5');gradient.addColorStop(.6,'#d4ded0');
        gradient.addColorStop(.605,'#829679');gradient.addColorStop(1,'#4d7059');
        ctx.fillStyle=gradient;ctx.fillRect(0,0,960,540);
        for(let i=0;i<8;i++){
          let x=(i*167+offset)%1040-40, y=260+Math.sin(i*3)*50;
          ctx.fillStyle='#546659';ctx.fillRect(x-6,y,12,148);
          ctx.fillStyle=i%2?'#335851':'#40665a';
          ctx.beginPath();ctx.ellipse(x,y,57,101,0,0,7);ctx.fill();
        }
        return canvas.toDataURL('image/jpeg').split(',')[1];
      };
      window.ptzPresets=Object.fromEntries(['Garden','Terrace','Entrance'].map((name,i)=>[String(i),{
        name,preview:pattern(100*i),uses:[]}]));
      document.querySelector('video').poster='data:image/jpeg;base64,'+pattern(0);
    }""")
    page.locator('#nvr-ptz-toggle').click()
    page.locator('#nvr-ptz-toggle').click()
    page.locator('#nvr-views img').first.wait_for()
    for size, width, height in [('desktop',1440,900),('phone',390,844),('landscape',844,390)]:
        page.set_viewport_size(dict(width=width,height=height))
        for mode in ('light','dark'):
            page.evaluate("theme=>{document.documentElement.dataset.theme=theme;scrollTo(0,0)}", mode)
            page.mouse.move(1, 1)
            page.wait_for_timeout(120)
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            page.screenshot(path=directory/f'{size}-{mode}-idle.png')
            sector = page.locator('[data-direction=up]:not([data-fine])')
            sector.hover()
            page.mouse.down()
            page.screenshot(path=directory/f'{size}-{mode}-pressed.png')
            page.evaluate("window.dispatchEvent(new Event('blur'))")
            page.mouse.up()
    page.set_viewport_size(original)
    page.evaluate("theme=>{document.documentElement.dataset.theme=theme;document.querySelector('video').removeAttribute('poster')}",theme)
