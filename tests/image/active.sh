#!/usr/bin/env bash
# Fresh private volume, no camera, network or host archive.
set -euo pipefail
volume=$(docker volume create)
cid=
cleanup() {
    if [[ -n "$cid" ]]; then docker rm -f "$cid" >/dev/null; fi
    docker volume rm "$volume" >/dev/null
}
trap cleanup EXIT
cid=$(docker run -d --init --network none --cap-drop ALL --security-opt no-new-privileges \
    --tmpfs /run/akealens-go2rtc:size=4m,mode=1777 --tmpfs /run/akealens-recording:mode=0700 \
    -v "$volume:/data" -v "$PWD/tests/image:/smoke:ro" -e DATA_DIR=/data/active-smoke \
    -e SECRET_KEY=test-only -e ENCRYPTION_KEY=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA= \
    -e ALLOW_PRIVATE_HOSTS=1 -e BUFFER_SEGMENT_SECONDS=2 -e MOTION_PRE_SECONDS=2 \
    "${IMAGE:-akealens:smoke}" python /smoke/active.py)
wait_for() {
    for ((i=0;i<60;i++)); do
        if docker exec "$cid" "$@" >/dev/null 2>&1; then return; fi
        sleep 1
    done
    docker logs --tail 30 "$cid"
    return 1
}
wait_for test -f /data/active-smoke/motion-ready
start=$SECONDS
docker stop -t 60 "$cid" >/dev/null
test "$(docker inspect --format '{{.State.ExitCode}}' "$cid")" = 0
echo "Active SIGTERM completed in $((SECONDS-start)) seconds"
docker start "$cid" >/dev/null
wait_for python /smoke/active.py verify
docker exec "$cid" python /smoke/active.py verify
