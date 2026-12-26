"""Exercise the running HTTP server and the bootstrap/existing administrator."""
import http.cookiejar
import os
import json
import time
import re
import sys
import urllib.parse
import urllib.request

client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
base = os.environ.get("TEST_LOGIN_ORIGIN", "http://127.0.0.1:8080")
login = client.open(base + "/login", timeout=5).read().decode()
token = re.search(r'name="csrf_token" value="([^"]+)"', login)[1]
form = urllib.parse.urlencode(dict(username=sys.argv[1], password=sys.argv[2], csrf_token=token))
client.open(base + "/login", data=form.encode(), timeout=5).close()
with client.open(base + "/settings", timeout=5) as response:
    assert response.url == base + "/settings" and response.status == 200

if sys.argv[1] == "fixture":
    for _ in range(40):
        with client.open(base + "/api/timeline/1?day=2026-12-05", timeout=5) as response:
            timeline = json.load(response)
        if timeline["events"]:
            break
        time.sleep(0.25)
    assert len(timeline["events"]) == 1, timeline
    archive = client.open(base + timeline["events"][0]["url"], timeout=5).read()
    pending = client.open(base + "/pending/1/20261205/093000_1796463000.mp4", timeout=5).read()
    assert archive and archive == pending

if len(sys.argv) > 3:
    with client.open(base + "/diagnostics/logs", timeout=5) as response:
        rows = json.load(response)["rows"]
    markers = [r for r in rows if r[5] == "Restart"]
    assert len(markers) == len({r[6] for r in markers}) == int(sys.argv[3]), len(markers)
