"""Local report benchmark. Run with PYTHONPATH=source in the test environment."""
import json
from pathlib import Path
import sqlite3
from statistics import median
import tempfile
import threading
import time

from akealens.app import create_app
from akealens.config import Settings
from akealens.crypto import Vault
from akealens.db import Database
from session_fixture import authenticate_fixture


def seed(db, uid, vault, epoch, windows):
    for label in ('C210', 'C200'):
        cid = db.add_camera(uid, label, '192.168.1.2', 554, 2020, 'stream1',
                            vault.encrypt('fixture'), vault.encrypt('fixture'))
        for i in range(windows):
            at = 1800000000 - i * 720 - 400
            gap = i % 6 == 0
            evidence = json.dumps(dict(covered=[[at, at+285 if gap else at+300]],
                                       gaps=[[at+285, at+300]] if gap else [],
                                       recordings=[['2026-12-01','fixture.mp4']]))
            w = db._conn.execute("""INSERT INTO detection_windows(camera,start,end,active,last_at,
                segment,status,availability,epoch,episode,evidence)
                VALUES(?,?,?,'[]',?,10,?,'present',?,?,?)""",
                (cid, at, at+300, at+240, 'partial' if gap else 'covered', epoch, i, evidence)).lastrowid
            db._conn.executemany("""INSERT INTO detection_events(camera,received,topic,event_type,state,
                kind,policy,window,epoch,derived,point) VALUES(?,?,'','IsMotion',1,'motion','{}',?,?,1,1)""",
                [(cid, at+n*48, w, epoch) for n in range(6)])
        db._conn.commit()


def stats(samples):
    return tuple(round(v*1000, 2) for v in (median(samples), sorted(samples)[int(.95*len(samples))]))


def prepare(root, windows=3600):
    key = Vault.generate_key()
    db = Database(root/'fixture.db')
    db.migrate()
    uid = db.add_user('local', 'admin', 'Admin', 'admin')
    app = create_app(Settings(data_dir=root, secret_key='fixture', encryption_key=key), db)
    app.testing = True
    client = app.test_client()
    with client.session_transaction() as session:
        authenticate_fixture(db, session, uid)
    monitor = app.extensions['akealens']['integrity']
    monitor.clock = lambda: 1800000000 - 30 * 86400
    monitor.set_enabled(True)
    monitor.start()
    assert monitor.enabled and monitor.ready and monitor.epoch
    seed(db, uid, Vault(key), monitor.epoch, windows)
    monitor.clock = lambda: 1800000000
    for table, count in [('detection_windows', windows*2), ('detection_events', windows*12)]:
        assert db._one(f'SELECT count(*) AS n FROM {table} WHERE epoch=?', (monitor.epoch,))['n'] == count
    return client, db, monitor


def overview(client, days, camera):
    response = client.get(f'/diagnostics?tab=recording&days={days}&camera={camera}')
    assert response.status_code == 200 and b'id="incident-' in response.data
    return response


def run(root):
    from playwright.sync_api import sync_playwright
    client, db, monitor = prepare(root)
    timings = []

    def meter(fn):
        def query(*args, **kw):
            start = time.perf_counter()
            with db._lock:
                acquired = time.perf_counter()
                result = fn(*args, **kw)
            timings.append((time.perf_counter()-acquired, acquired-start))
            return result
        return query

    db._one, db._all = meter(db._one), meter(db._all)
    writes, failures = [], []
    stop = threading.Event()

    def writer():
        while not stop.wait(.05):
            start = time.perf_counter()
            try:
                with monitor.transaction() as conn:
                    conn.execute("UPDATE detection_windows SET checked=? WHERE id=1", (time.time(),))
                db._run("UPDATE cameras SET last_motion=? WHERE id=1", (time.time(),))
                writes.append(time.perf_counter()-start)
            except sqlite3.Error as err:
                failures.append(str(err))

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.route('**/*', lambda route: route.abort())
        script = Path('source/akealens/static/app.js').read_text()
        local = script[script.index('window.akealensLocalTimes ='):].split("document.addEventListener")[0]
        for days, camera, busy in [(1,0,False),(7,0,False),(30,0,False),(1,1,False),(1,0,True)]:
            page.set_content(overview(client, days, camera).text)
            assert page.locator('#incidents').is_visible()
            for name, value in [('camera', camera), ('days', days)]:
                assert page.locator(f'select[name="{name}"]').input_value() == str(value)
            if busy:
                thread = threading.Thread(target=writer, daemon=True)
                thread.start()
            runs = []
            for n in range(12):
                timings.clear()
                start = time.perf_counter()
                response = client.get(f'/diagnostics?tab=recording&days={days}&camera={camera}')
                server = time.perf_counter()-start
                assert response.status_code == 200 and b'id="incident-' in response.data
                page.set_content(response.text, wait_until='domcontentloaded')
                page.evaluate('()=>{' + local + 'window.akealensLocalTimes()}')
                page.wait_for_selector('#incidents', state='visible')
                if n:
                    runs.append((time.perf_counter()-start, server, sum(x for x,_ in timings),
                                 sum(y for _,y in timings), max(x for x,_ in timings)))
            print(days, camera, busy, [stats(col) for col in zip(*runs)],len(response.data), flush=True)
        stop.set()
        thread.join()
        print('writes',len(writes),stats(writes),'failed',len(failures),failures[:1])
        assert not failures and writes
        browser.close()
    db.close()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder))
