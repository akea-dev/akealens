#!/usr/bin/env bash
# Run the shipped template and documented route on a disposable external network.
set -euo pipefail
umask 077
work=$(mktemp -d)
project="akealens-https-$$-$RANDOM"
image=${IMAGE:-akealens:smoke}
compose() { docker compose -p "$project" -f "$work/compose.yaml" "$@"; }
docker network create --internal --subnet 172.29.251.0/29 "$project" >/dev/null
cleanup() {
    compose down -v --timeout 20 >/dev/null 2>&1 || true
    docker network rm "$project" >/dev/null
    rm -f "$work"/{compose.yaml,server.key,server.crt,route.yaml}
    rmdir "$work"
}
trap cleanup EXIT
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=camera.example.com' \
  -addext 'subjectAltName=DNS:camera.example.com' -keyout "$work/server.key" -out "$work/server.crt" 2>/dev/null
python3 - "$work" "$project" "$image" <<'PY'
from pathlib import Path
import ipaddress, json, subprocess, sys
work = Path(sys.argv[1])
network, image = sys.argv[2:]
subnet = json.loads(subprocess.check_output(["docker","network","inspect",network]))[0]["IPAM"]["Config"][0]["Subnet"]
peer = str(ipaddress.ip_network(subnet)[3])
raw = subprocess.check_output(["docker","compose","-f","compose.traefik.yaml","config","--format","json"])
spec = json.loads(raw)
app = spec["services"]["akealens"]
assert spec["networks"]["proxy"]["external"] and spec["networks"]["proxy"]["name"] == "traefik"
assert "proxy" in app["networks"]
assert {(p["target"],p["protocol"]) for p in app.pop("ports")} == {(8081,"tcp"),(8555,"tcp"),(8555,"udp")}
assert app["environment"]["PUBLIC_URL"] == "https://camera.example.com"
assert "TRUSTED_PROXY_HOPS" not in app["environment"]
assert app["labels"]["traefik.enable"] == "false"
spec["networks"]["proxy"]["name"] = network
spec["volumes"] = {"data": {}}
app["image"] = image
app["environment"].update(TRUSTED_PROXY_IP=peer, ADMIN_PASSWORD="test-only-password")
app["volumes"] = ["data:/data"]
route = Path("docs/TRAEFIK.md").read_text().split("```yaml\n",1)[1].split("```",1)[0]
(work/"route.yaml").write_text(route + """
tls:
  certificates:
    - certFile: /server.crt
      keyFile: /server.key
""")
spec["services"]["gateway"] = {
    "image":"traefik:v3.7.22",
    "command":["--entrypoints.websecure.address=:443","--providers.file.filename=/route.yaml"],
    "volumes":[f"{work}/{f}:/{f}:ro" for f in ("server.crt","server.key","route.yaml")],
    "networks":{"proxy":{"ipv4_address":peer,"aliases":["camera.example.com"]}}}
(work/"compose.yaml").write_text(json.dumps(spec))
PY
docker image inspect traefik:v3.7.22 >/dev/null 2>&1 || docker pull traefik:v3.7.22
compose up -d --wait --wait-timeout 90 --pull never
docker run --rm --network "$project" -v "$work/server.crt:/server.crt:ro" \
    -e SSL_CERT_FILE=/server.crt -e TEST_LOGIN_ORIGIN=https://camera.example.com \
    -i "$image" python - admin test-only-password < tests/image/login.py
echo "Traefik TLS login and authenticated settings verified"
