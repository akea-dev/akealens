"""Run with TZ=UTC python tests/measure_native_seek.py from a Linux checkout.

Use the timeline on two isolated sites. Each pair of files differs only in
whether the browser can read the fragment indexes. Count at the front server
without intercepting browser traffic. Latencies are observations, not CI gates.
"""
from datetime import datetime, timezone
import json
import os
import subprocess
import threading
import time

from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from test_federation_sites import FederationTest, Quiet
from akealens_motion import join
from mp4_coverage import Reader
from timeline_metadata import write_metadata


START = int(datetime(2024, 10, 1, 10, tzinfo=timezone.utc).timestamp())
LENGTH = 300


def prepare(root):
    segment, movie = root / 'source.mov', root / 'archive.mov'
    subprocess.run([
        'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=1280x720:r=25:d=6',
        '-f', 'lavfi', '-i', 'sine=r=8000:d=6', '-c:v', 'libx264', '-threads', '1',
        '-preset', 'ultrafast', '-b:v', '1200k', '-g', '50', '-bf', '0', '-c:a', 'pcm_alaw',
        '-movflags', '+frag_keyframe+empty_moov+default_base_moof', str(segment)
    ], check=True, timeout=30)
    join([segment] * (LENGTH // 6), movie)
    with movie.open('rb') as src:
        indexes = [b.start for b in Reader(src).boxes(0, movie.stat().st_size) if b.tag == b'sidx']
    assert len(indexes) == 2
    return movie, indexes


def install(site, movie):
    for node in ('base', 'edge'):
        folder = site.tmp / node / 'videos/0/camera-1' / ('Tapo ' + site.day)
        folder.mkdir(parents=True, exist_ok=True)
        for i in (0, 1):
            stamp = START + i * LENGTH
            path = folder / datetime.fromtimestamp(stamp, timezone.utc).strftime('Tapo %Y-%m-%d event %H-%M-%S.mov')
            os.link(movie, path)
            write_metadata(path, dict(
                version=1, start=stamp, motion=stamp, requested_end=stamp+LENGTH, clock='receive',
                segments=[[stamp+j, 6] for j in range(0, LENGTH, 6)], continuous=True,
                detections=[], episode_version=1, episode_id='a'*32, episode_start=START, part=i, final=bool(i)))
    for prefix in ('', site.prefix):
        url = prefix + '/api/timeline/1?day=' + site.day
        for _ in range(60):
            if len(site.client.get(url).json['events']) == 2:
                break
            time.sleep(.2)
        else:
            raise AssertionError('timeline did not find both clips')


def crossing(site, browser, origin, peer):
    with browser.new_context(timezone_id='UTC') as context:
        name = site.base.config['SESSION_COOKIE_NAME']
        context.add_cookies([dict(name=name, value=site.client.get_cookie(name).value, url=origin)])
        page = context.new_page()
        page.goto(origin)
        if peer:
            page.locator('#nvr-camera').select_option(site.remote.config['site'] + '.1')
            page.wait_for_function('document.querySelector("#timeline-app").dataset.mode === "archive"')
        page.evaluate("""day => {
            const v = document.querySelector('#nvr-video');
            window.frames = [];
            function frame(ms, m) {
                frames.push([ms, v.currentSrc.includes('10-05-00.mov'), m.mediaTime]);
                v.requestVideoFrameCallback(frame);
            }
            v.addEventListener('loadedmetadata', () => {
                frames.length = 0;
                v.requestVideoFrameCallback(frame);
            }, {once:true});
            window.started = performance.now();
            const date = document.querySelector('#nvr-date');
            date.value = day;
            date.dispatchEvent(new Event('change', {bubbles:true}));
        }""", site.day)

        def wait(second, target):
            frame = page.wait_for_function("""([second, target]) =>
                frames.find(([ms, part, t]) => ms >= started && part === second &&
                    t >= target-.08 && t < target+2)""", arg=[second, target])
            return frame.evaluate('row => Math.round(row[0]-started)')

        def seek(second, target):
            page.wait_for_timeout(500)
            page.evaluate("""pos => {
                window.started = performance.now();
                const slider = document.querySelector('#nvr-seek');
                slider.value = pos;
                for (const event of ['input','change']) slider.dispatchEvent(new Event(event, {bubbles:true}));
            }""", 36000 + LENGTH * second + target)
            return wait(second, target)

        first = wait(False, 0)
        page.locator('.nvr-zoom[data-hours="24"]').evaluate('el => el.click()')
        forward = seek(True, 1)
        back = seek(False, LENGTH-3)
        page.evaluate('window.started = performance.now()')
        wait(True, 0)
        gap = page.evaluate("""() => {
            const a = frames.findLast(row => !row[1]);
            return Math.round(frames.find(row => row[1] && row[0] > a[0])[0] - a[0]);
        }""")
        return dict(first_ms=first, forward_ms=forward, back_ms=back, gap_ms=gap)


def main():
    site = FederationTest()
    try:
        site.setUp()
        for node in (site.fed, site.remote):
            node.db.set_camera_status(1, enabled=0, status='offline')
        site.pair(grants=('archive',))
        movie, indexes = prepare(site.tmp)
        install(site, movie)
        requests = []

        def meter(env, start):
            if '/media/' in env['PATH_INFO']:
                requests.append(env.get('HTTP_RANGE'))
            return site.base(env, start)

        server = make_server('127.0.0.1', 0, meter, threaded=True, request_handler=Quiet)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        site.addCleanup(server.server_close)
        site.addCleanup(server.shutdown)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=['--autoplay-policy=no-user-gesture-required'])
            for readable in (True, False):
                if not readable:
                    with movie.open('r+b') as stream:
                        for pos in indexes:
                            stream.seek(pos+4)
                            stream.write(b'free')
                for peer in (False, True):
                    requests.clear()
                    stats = crossing(site, browser, f'http://127.0.0.1:{server.server_port}', peer)
                    print(json.dumps(dict(peer=peer, indexed=readable, gets=len(requests), **stats)), flush=True)
            browser.close()
    finally:
        site.doCleanups()


if __name__ == '__main__':
    main()
