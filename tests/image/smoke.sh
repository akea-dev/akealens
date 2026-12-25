#!/usr/bin/env bash
# Run from repository root. Optional argument is the pre-upgrade source directory.
set -euo pipefail
image=${IMAGE:-akealens:smoke}
volume=$(docker volume create)
cid=
cleanup() {
    if [[ -n "$cid" ]]; then docker rm -f "$cid" >/dev/null; fi
    docker volume rm "$volume" >/dev/null
}
trap cleanup EXIT
opts=(--init --network none --cap-drop ALL --security-opt no-new-privileges
      --tmpfs /tmp:size=32m,mode=1777 --tmpfs /run/akealens-live:size=64m,mode=1777
      --tmpfs /run/akealens-go2rtc:size=4m,mode=1777
      --tmpfs /run/akealens-recording:mode=0700
      -v "$volume:/data" -v "$PWD/tests/image:/smoke:ro"
      -e SECRET_KEY=temporary-smoke-secret
      -e ENCRYPTION_KEY=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=
      -e ADMIN_USERNAME=bootstrap -e ADMIN_PASSWORD=bootstrap-only-password)
docker image inspect "$image" --format '{{.Architecture}} {{.Size}} {{json .Config.Cmd}} {{json .Config.Entrypoint}}'
docker history --no-trunc "$image"
# Script input through stdin keeps /app on the Python import path.
if [[ $# -gt 0 ]]; then
    docker run --rm -i "${opts[@]}" -v "$(realpath "$1"):/app:ro" "$image" python - seed < tests/image/fixture.py
fi
cid=$(docker run -d "${opts[@]}" "$image")
ready() {
    for ((i=0;i<45;i++)); do
        if docker exec "$cid" python -c "from urllib.request import urlopen; [urlopen(u,timeout=2).close() for u in ('http://127.0.0.1:8080/healthz','http://127.0.0.1:1984/api/streams')]" 2>/dev/null; then return; fi
        sleep 1
    done
    docker logs "$cid"
    return 1
}
verify() {
    ready
    if [[ $# -gt 0 ]]; then
        docker exec -i "$cid" python - verify < tests/image/fixture.py
        docker exec "$cid" python /smoke/login.py fixture fixture-only-password
    else
        docker exec "$cid" python /smoke/login.py bootstrap bootstrap-only-password
    fi
}
verify "$@"
docker exec "$cid" sh -eu -c '
    for p in python /opt/akealens-camera/bin/python; do
        "$p" -m pip check
        "$p" -c "from importlib.util import find_spec; from importlib.metadata import packages_distributions as d; assert find_spec(\"pytapo\") is None and \"pytapo\" not in d()"
        "$p" -m pip freeze
    done
    test -s /app/akealens/static/vendor/hls/hls.min.js
    test -s /app/akealens/static/vendor/hls/LICENSE
    touch /run/akealens-live/test
    ffmpeg -version
    ffprobe -version
    go2rtc -version
    sh /smoke/media.sh'
if [[ $# -eq 0 ]]; then
    docker exec -i "$cid" python - <<'PY'
from akealens.ping_history import echo
result = echo('127.0.0.1')
print('Unprivileged ICMP loopback (ms or unavailable):', result)
assert result is None or isinstance(result, float)
PY
    docker exec -i "$cid" python - < tests/image/capacity_smoke.py
fi
docker exec "$cid" python -c 'import platform,struct; f=open("/usr/local/bin/go2rtc","rb"); h=f.read(20); assert h[:4]==b"\x7fELF" and struct.unpack_from("<H",h,18)[0]=={"x86_64":62,"aarch64":183}[platform.machine()]'
docker stop -t 20 "$cid" >/dev/null
test "$(docker inspect --format '{{.State.ExitCode}}' "$cid")" = 0
docker start "$cid" >/dev/null
verify "$@"
if [[ $# -eq 0 ]]; then
    docker exec "$cid" python /smoke/login.py bootstrap bootstrap-only-password 2
    docker stop -t 20 "$cid" >/dev/null
    docker rm "$cid" >/dev/null
    cid=$(docker run -d "${opts[@]}" "$image")
    ready
    docker exec "$cid" python /smoke/login.py bootstrap bootstrap-only-password 3
    docker exec "$cid" test ! -e /data/application-v1.json
fi
