#!/usr/bin/env bash
set -euo pipefail
image=${IMAGE:-akealens:smoke}
out=${REPORT_DIR:-"$PWD/evidence"}
mkdir -p "$out"
cmp LICENSE source/licenses/LICENSE
python3 tests/image/notices.py
run() { docker run --rm --network none --read-only --cap-drop ALL "$image" "$@"; }
docker run --rm -i --network none --read-only --cap-drop ALL "$image" python - --image < tests/image/notices.py
run cat licenses/THIRD_PARTY_NOTICES.md | cmp source/licenses/THIRD_PARTY_NOTICES.md -
docker image inspect "$image" --format '{{.Architecture}} {{.Id}} {{.Size}}' > "$out/image.txt"
run bash -ec '
 for f in benchmark-fixture.mp4 benchmark-fixture-2k.mp4; do
   ffprobe -v error -show_entries stream=codec_name "$f"
 done
 for f in licenses/LICENSE licenses/THIRD_PARTY_NOTICES.md licenses/go2rtc-MIT.txt akealens/static/licenses.txt akealens/static/vendor/{hls,material-icons}/LICENSE; do test -s "$f"; done
 test -z "$(find /app \( -name .git -o -name tests -o -name .env -o -name "*.key" -o -name "*.db" -o -name "*.pem" -o -name __pycache__ \) -print)"
 python -c "import importlib.util; assert not importlib.util.find_spec(\"playwright\")"
 sha256sum /usr/local/bin/go2rtc /usr/bin/ffmpeg /usr/bin/ffprobe akealens/static/vendor/hls/hls.min.js
' > "$out/assets.txt"
run python -c 'from pathlib import Path
import sysconfig
assert (Path(sysconfig.get_path("stdlib")) / "LICENSE.txt").stat().st_size > 0'
run bash -ec '
for license in GPL-2 GPL-3 LGPL-2.1 LGPL-3 Apache-2.0 MPL-2.0; do test -s "/usr/share/common-licenses/$license"; done'
run python -c 'import pyexpat, sqlite3; print(pyexpat.EXPAT_VERSION, sqlite3.sqlite_version)' > "$out/parsers.txt"
run python -V > "$out/python-version.txt"
run cat /app/licenses/go/build.txt > "$out/go.txt"
grep -q 'github.com/AlexxIT/go2rtc' "$out/go.txt"
run bash -euo pipefail -c '
packages() { "$1/bin/python" -c "import sysconfig; print(sysconfig.get_path(\"purelib\"))"; }
find /app/licenses "$(packages /usr/local)" "$(packages /opt/akealens-camera)" -type f \( -iname "*license*" -o -iname "copying*" -o -iname "notice*" -o -path "*/licenses/*" \) -print0 | sort -z | xargs -0 sha256sum' > "$out/notices.sha256"
run dpkg-query -W '-f=${binary:Package}\t${Version}\t${source:Package}\t${source:Version}\n' > "$out/debian.tsv"
run bash -ec 'ffmpeg -L; ffmpeg -buildconf; ldd /usr/bin/ffmpeg; ldd /usr/bin/ffprobe; go2rtc -version' > "$out/media.txt" 2>&1
grep -q -- --enable-libx264 "$out/media.txt"
if grep -q -- --enable-nonfree "$out/media.txt"; then exit 1; fi
run bash -ec 'for file in /usr/share/doc/*/copyright; do echo "=== $file"; cat "$file"; done' > "$out/copyright.txt"
for env in /usr/local /opt/akealens-camera; do
  run "$env/bin/python" -m pip inspect > "$out/${env##*/}.json"
  run "$env/bin/python" -m pip check
  # A pip vendor manifest can list setuptools even when only pkg_resources ships.
  run "$env/bin/python" -c '
import importlib.util, pathlib, pip
vendor = pathlib.Path(pip.__file__).parent / "_vendor"
print("setuptools importable", importlib.util.find_spec("setuptools") is not None)
print("pip vendor entries", [s for s in (vendor / "vendor.txt").read_text().splitlines() if "setuptools" in s])
print("package_index files", list(vendor.parent.parent.rglob("package_index.py")))
' > "$out/${env##*/}-packaging.txt"
done
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
docker save -o "$tmp/image.tar" "$image"
docker run --rm --network none -v "$tmp:/scan:ro" -e SYFT_CHECK_FOR_APP_UPDATE=false \
  anchore/syft@sha256:1be4f32a53fdf0e20751603b88a26853044648089a017cc5cad7f5778a9fda03 \
  docker-archive:/scan/image.tar -o spdx-json > "$out/sbom.spdx.json"
docker run --rm -v "$tmp:/scan:ro" aquasec/trivy@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36 \
  image --input /scan/image.tar --scanners vuln,license,secret --license-full --format json --quiet > "$out/trivy.json"
python3 tests/image/inventory.py "$out"
python3 tests/image/sources.py "$out" > "$out/source-review.tsv"
curl --fail --silent --show-error --location --retry 3 --max-time 45 \
  https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json -o "$tmp/kev.json" || \
  curl -fsSL --retry 2 --max-time 45 https://raw.githubusercontent.com/cisagov/kev-data/develop/known_exploited_vulnerabilities.json -o "$tmp/kev.json"
python3 tests/image/gate.py "$out" "$tmp/kev.json" > "$out/summary.txt" || { cat "$out/summary.txt"; exit 1; }
cat "$out/summary.txt"
