#!/usr/bin/env bash
# Exercise the single-file installation without exposing host ports or using real data.
set -euo pipefail
work=$(mktemp -d)
project="akealens-lan-${RANDOM}-$$"
compose=(docker compose -p "$project" -f "$work/compose.yaml")
docker compose -f compose.lan.yaml config --quiet
sed -e "s|image: ghcr.io/akea-dev/akealens:.*|image: ${IMAGE:-akealens:smoke}|" \
    -e "s|/srv/akealens:|test_data:|" \
    -e 's|/etc/localtime:|/usr/share/zoneinfo/Europe/Zurich:|' \
    -e "s|CHANGE_ME|fixture-local-password|" \
    -e '/^    ports:/,/^    # Checks/d' compose.lan.yaml > "$work/compose.yaml"
echo "volumes: {test_data: {}}" >> "$work/compose.yaml"
cleanup() {
    "${compose[@]}" down --volumes --timeout 30
    rm "$work/compose.yaml"
    rmdir "$work"
}
trap cleanup EXIT
check() {
    "${compose[@]}" up --pull never -d --wait --wait-timeout 90
    "${compose[@]}" exec -T akealens python - admin fixture-local-password < tests/image/login.py
    "${compose[@]}" exec -T akealens python -c '
from pathlib import Path
from datetime import datetime
import os
from akealens.startup import configure_timezone
from akealens.archive_time import archive_zone
configure_timezone(os.environ)
from zoneinfo import ZoneInfo
assert archive_zone() == "Europe/Zurich", archive_zone()
for month in (1, 7):
    day = datetime(2026, month, 1)
    assert ZoneInfo(archive_zone()).utcoffset(day) == ZoneInfo("Europe/Zurich").utcoffset(day), archive_zone()
p = Path("/data/installation.key")
assert p.stat().st_mode & 0o777 == 0o600
assert [datetime(2026, m, 1).astimezone().utcoffset().total_seconds() for m in (1,7)] == [3600,7200]'
}
check
before=$("${compose[@]}" exec -T akealens sha256sum /data/installation.key)
sed -i '/ADMIN_USERNAME:/d; /ADMIN_PASSWORD:/d' "$work/compose.yaml"
check
[[ "$before" == "$("${compose[@]}" exec -T akealens sha256sum /data/installation.key)" ]]
