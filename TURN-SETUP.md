# Optional remote access

[All guides](docs/README.md) · [HTTPS with Traefik](docs/TRAEFIK.md) · [Live paths](docs/LIVE-STREAMING.md) · [Troubleshooting](#troubleshooting)

**Watching at home?** You can skip this setup. Use the [local network guide](docs/QUICKSTART.md) for viewing and recording. For a microphone on the LAN, use [HTTPS](docs/TRAEFIK.md) and [WebRTC](docs/LIVE-STREAMING.md#speak-through-the-camera).

This guide covers a **browser outside your private network**. For recorder-to-recorder links use [Federation](docs/FEDERATION.md#network-checklist). For a Home Assistant card use the [local media route](docs/HOME-ASSISTANT.md#live-video-and-audio).

1. [Choose names and proxy topology](#choose-hostnames-and-proxy-topology), [reserve the proxy address](#reserve-the-proxy-ip-required-for-both-topologies) and [prepare certificates](#prepare-client-certificates).
2. [Generate configuration](#generate-turn-and-proxy-configuration) from the version you run and check [DNS and firewall rules](#dns-and-router-rules). For optional TURN over TLS see [TCP 443 with a second name](#tcp-443-with-a-second-name).
3. [Verify access and recovery](#validation-checklist). For an existing setup, review [changes and rollback](#change-or-roll-back-an-existing-installation) before replacing files.

Start with a working [LAN installation](docs/INSTALLATION.md). The external route in this guide requires a client certificate at the HTTPS reverse proxy and an Akealens login. Keep the LAN listener private.

| Browser activity | Network path |
| --- | --- |
| Sign in, browse recordings or view HLS remotely | HTTPS through the certificate-protected proxy. HLS is receive-only and can have higher latency. |
| Watch WebRTC live video or use talkback remotely | HTTPS plus TURN. The relay carries media when the browser is away from the private network. Akealens issues short-lived credentials after the proxy and application checks. |
| Watch WebRTC over the LAN | Direct TCP/UDP 8555 on the private network. Keep this port closed to the public Internet. |

## Changing networks on a shared hostname

The authenticated access-mode check and timeline response identify the current proxy path. The player refreshes access and requests fresh temporary credentials before relay negotiation. Network hints only prompt a check. A confirmed change replaces the live peer in the same tab, retaining the camera, quality and audio choice. Talkback must be started again. Explicit HLS stays selected. A fallback probe retains HLS until a live WebRTC video track arrives. Repeated transport losses within 15 seconds use fallback. The existing 486 cooldown applies to relay recovery.

For diagnosis compare the build in the page update element with `/api/frontend-build`. The administrator browser console shows connection stages, access path, HTTP or ICE state and selected transport when available. Never share raw SDP, credentials, headers or candidate addresses. A successful private window cannot establish why another tab failed. Peer closure is best effort. A lost network can leave TURN state until expiry.

For acceptance use one normal Android Chrome tab on the same URL. Switch home Wi-Fi → mobile data → external Wi-Fi → home Wi-Fi. Repeat while suspended and in a fresh tab. Verify certificate enforcement, direct versus relay playback, HLS during UDP loss, later recovery, retained camera and audio choices, microphone off and bounded allocations. Repeat on iOS/Safari. Compare with an unchanged build before testing an upgrade.

## Choose hostnames and proxy topology

| Topology | LAN HTTPS | WAN HTTPS | TURN |
| --- | --- | --- | --- |
| Default, separate HTTPS names | `camera.example.com` | `camera-remote.example.com` | `turn.example.com` |
| Shared HTTPS, two isolated Traefik processes | `camera.example.com` | `camera.example.com` | Distinct name or `camera.example.com` |
| Shared HTTPS, one Traefik with dedicated entrypoints | `camera.example.com` | `camera.example.com` | Distinct name or `camera.example.com` |

For a shared hostname, set `PUBLIC_URL=https://camera.example.com`. Configure split DNS so private clients resolve that name to the LAN listener, while public DNS resolves it to the router's public IPv4. Both listeners need a trusted server certificate covering the name. With two names, `PUBLIC_URL` stays the LAN URL. Shared-host mode keeps the same HTTPS session cookie when the network changes. The player checks the access mode again to switch between direct and relay media.

Use a reachable public IPv4 and control of the router/firewall. CGNAT or DS-Lite can make inbound forwarding unavailable. Keep WAN DNS records (and any CNAME targets) DNS-only if used by TURN. An HTTP CDN or HTTPS proxy does not carry TURN, and TURN authenticates temporary credentials independently of the HTTPS client certificate. The default listener accepts IPv4 UDP. A separate TURN hostname also supports optional TLS over TCP. Omit public AAAA for a hostname shared with TURN unless both protocols have independently verified IPv6 paths. In all modes, test IPv6 firewall isolation and make sure hairpin NAT cannot reach the LAN listener by the external path.

## Reserve the proxy IP (required for both topologies)

Akealens trusts forwarded scheme/Host from the one configured immediate peer. Keep Traefik's insecure forwarded-header and PROXY protocol trust disabled. If another trusted proxy is in front of Traefik, name its addresses explicitly and verify that it preserves the ingress policy. Use a free reserved address in your Docker proxy network, ideally outside the dynamic pool. The [LAN installation](docs/INSTALLATION.md#2-prepare-the-storage-and-proxy-network) shows how to create a new unused network. Inspect existing networks before choosing an address:

```sh
docker network inspect proxy --format '{{json .IPAM.Config}}'
docker network inspect proxy --format '{{range .Containers}}{{println .Name .IPv4Address}}{{end}}'
```

Merge the address into Traefik's existing Compose configuration. This example uses the network from the installation guide.

```yaml
services:
  traefik:
    networks:
      proxy:
        ipv4_address: 172.30.80.10
networks:
  proxy:
    external: true
    name: proxy
```

Set `TRUSTED_PROXY_IP=172.30.80.10` and `TRUSTED_PROXY_HOPS=1` in `akealens.env` if the service loads that file. With the [single-file Traefik template](compose.traefik.yaml), set `TRUSTED_PROXY_IP: "172.30.80.10"` and add `TRUSTED_PROXY_HOPS: "1"` in the service’s `environment` section. Use your reserved proxy address in place of the example. Recreate the proxy and app after changing these settings. Inspect the actual IP after recreation before opening WAN access. If the current pool has no safe free static address, plan a separate network or coordinated network migration. Removing an in-use shared Docker network would disrupt the services attached to it.

## Prepare client certificates

The HTTPS server certificate is for the website and is installed in Traefik.
The following private CA is **only** for authenticating client devices.
Keep the CA private key offline, encrypted and backed up securely; never copy
it into a container. Use a different certificate for each device.

Run these shell commands in a new private directory (Linux/macOS with OpenSSL,
or Windows via WSL). Enter strong passwords when prompted. Do not place
passwords on the command line or reuse login passwords.

```bash
umask 077
mkdir akealens-client-ca
cd akealens-client-ca
openssl genpkey -algorithm RSA -aes-256-cbc -pkeyopt rsa_keygen_bits:3072 -out client-ca.key
openssl req -x509 -new -sha256 -days 3650 -key client-ca.key \
  -out client-ca.crt -subj '/CN=Akealens example client CA' \
  -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
  -addext 'keyUsage=critical,keyCertSign,cRLSign'

# Repeat this part with a unique device name for each device.
openssl genpkey -algorithm RSA -aes-256-cbc -pkeyopt rsa_keygen_bits:2048 -out phone.key
openssl req -new -key phone.key -out phone.csr -subj '/CN=example-phone'
cat > client.ext <<'EXT'
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=clientAuth
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid,issuer
EXT
openssl x509 -req -in phone.csr -CA client-ca.crt -CAkey client-ca.key \
  -CAcreateserial -out phone.crt -days 365 -sha256 -extfile client.ext
openssl verify -purpose sslclient -CAfile client-ca.crt phone.crt
openssl pkcs12 -export -inkey phone.key -in phone.crt -certfile client-ca.crt -out phone.p12
```

Expected verification output: `phone.crt: OK`. Transfer the password-protected
`phone.p12` securely to that device, not through a public link; convey its
export password separately. Delete unneeded copies after installation.
Transfer only **client-ca.crt** (public CA certificate) to the reverse proxy
and mount it read-only e.g. at `/etc/traefik/certs/akealens-client-ca.crt`.

Install the client identity on each device:

- **Windows:** double-click the device's .p12, choose Current User, enter the
  export password, place it in Personal certificates. Edge/Chrome use the
  Windows identity store; Firefox may need importing under Settings → Privacy
  & Security → Certificates → Your Certificates.
- **Android:** copy the .p12 securely, then Settings → Security & privacy →
  More security settings → Encryption & credentials → Install a certificate →
  VPN & app user certificate (names vary by Android/brand). Select it in a
  browser that supports client certificates. Some browsers/managed devices
  do not support or permit this workflow.
- **iOS/iPadOS:** open the .p12, then Settings → Profile Downloaded (or General
  → VPN & Device Management), install the identity profile, enter its password.
  Open the URL in Safari and select the identity if prompted. Profile
  installation or certificate selection can vary by OS and device policy.

There is no need to globally trust this client CA as a **web server** CA; use
a normally trusted HTTPS server certificate on Traefik. Renew the client
certificates before their expiration, using unique serials and new keys; remove
old identities from devices. The generated Traefik CA verification does not
implement per-certificate revocation/CRL checking. If a device is lost, disable
its app account/sessions, close WAN access if needed, and remove trust in
the issuing CA (rotate/reissue other device certificates, or use separate
trusted client CAs per device to remove just that CA). Do not assume removing
the local profile revokes a stolen copy. Shorter expiry limits exposure.

## Generate TURN and proxy configuration

Use a Linux host with Docker Compose v2, Python 3 and iproute2 (`ip` and `ss`). The generator expects the `akealens` service on the Compose network named `proxy` and an HTTPS `PUBLIC_URL`. For the HTTP-only LAN template, first configure [HTTPS with Traefik](docs/TRAEFIK.md) and verify the installation locally.

Run `prepare-turn.py` beside the active `compose.yaml`. For image-only installations, copy `prepare-turn.py`, `source/akealens/__init__.py` and `source/akealens/turn.py` from the matching release, preserving these relative paths. The script reads the deployment relative to its own location and imports the local TURN module. Set `TRUSTED_PROXY_HOPS=1` explicitly in the service environment, even when the application would infer one hop.

Choose a host LAN IPv4 address with free UDP 443, plus a free private /29 for the media bridge. Check overlaps with LAN, Docker and VPN routes. For separate HTTPS names:

```bash
python3 prepare-turn.py \
  --external-host camera-remote.example.com \
  --turn-host turn.example.com \
  --bind-ip 192.168.1.100 \
  --subnet 172.30.85.0/29 \
  --client-ca /etc/traefik/certs/akealens-client-ca.crt
```

For shared HTTPS and a separate TURN name, change `--external-host` to the host in `PUBLIC_URL`, add `--shared-host`, and keep `--turn-host turn.example.com`. For one DNS name across both HTTPS and TURN, replace that last option with `--turn-use-https-host`. TURN always uses a bare DNS name. Add `--single-traefik` to opt in to a single Traefik instance in shared-host mode. Its WAN TCP port defaults to 8443. Use `--wan-tcp-port` if a different dedicated port is needed. Add `--cert-resolver NAME` to use an existing Traefik ACME resolver. DNS-01 permits obtaining the server certificate before opening WAN access.

The generator refuses to overwrite an existing override or private directory. It checks for UDP listeners and Docker UDP publications on port 443. The files it writes are a Compose override, coturn config, independent authorization secrets and private proxy fragments. Protect `turn-private/` and avoid printing generated files, environment dumps or auth headers. Review configuration with `docker compose config --quiet`. The generator does not modify the proxy, firewall or any running service.

### Separate HTTPS names

Keep the existing LAN router on `websecure`. Add a dedicated WAN entrypoint, `websecure-external`, on TCP 8443 inside Traefik and publish it on the host. Use the file provider to load `turn-private/traefik-remote.yaml`, with the public client CA and a server certificate available to Traefik. The WAN router sets `RequireAndVerifyClientCert` and strict SNI, and overwrites the remote authorization header. All other routers must be bound to their intended private entrypoints. Keep default/catch-all routers and the dashboard off WAN.

### Shared HTTPS, two isolated Traefik processes

Mount `traefik-local.yaml` in the LAN proxy and `traefik-remote.yaml` in a separate WAN Traefik process. Keep their TLS stores, file-provider directories and certificate state separate. Only the WAN process listens on TCP 8443; it has a WAN-only mTLS default. If running them as containers in the same Compose project, use `network_mode: "service:traefik"` on the WAN service so both connect to Akealens from the same reserved trusted IP. Publish both TCP ports on the LAN service that owns the namespace. Remove any old WAN listener from the LAN process. The WAN proxy needs the file provider and client CA mount, and can run without the Docker socket or dashboard. When recreating the namespace owner, recreate both proxies together.

### Shared HTTPS, one Traefik instance

Traefik **3.8.3** was tested with this configuration. Merge `traefik-static-fragment.yaml` into your static configuration and load only `traefik-shared.yaml` through the file provider. Keep `core.strictTLSOptions: true`. Use distinct LAN and WAN TCP entrypoints and explicitly bind every existing HTTP/TCP router to its intended entrypoints. If Traefik is in bridge mode, bind the generated listeners to addresses available inside its container and publish the two host TCP ports explicitly. If running Traefik natively or in a compatible host network, the generated host address bindings can be used directly. WAN TCP traffic goes to the dedicated entrypoint only. For bridge mode, the static fragment can use `:443/tcp` and `:8443/tcp` inside the Traefik container. Merge the bindings into the proxy service's existing Compose port list:

```yaml
ports:
  - "192.168.1.100:443:443/tcp"
  - "192.168.1.100:8443:8443/tcp"
```

The generated LAN router uses its own strict SNI option with ordinary TLS. The WAN router and its lower-priority guard independently reference the same strict SNI and client CA verification option. The guard serves no application traffic. Strict TLS option resolution disables conflicting same-host routers on the affected entrypoint, including when the primary router loses its TLS option reference. A broken option definition fails closed. The generator leaves the global TLS default alone so other LAN routers can keep their own policy. Keep both shared-mode middlewares. The LAN one overwrites the local marker and strips the WAN marker. The WAN one overwrites the remote marker and strips the local marker. Missing, ambiguous or unexpected markers are rejected by Akealens.

Run the [isolated proxy test](docs/VALIDATION.md#automated-tests) and the deployment checklist below. Use two separate processes if the single-process installation cannot demonstrate TLS isolation. Do not depend on an HTTP `ClientIP` matcher to enforce mTLS.

### Start with WAN forwarding closed

Use the same Akealens image you already tested on the LAN. If you build from source, run the commented build command before starting. A Compose recreation can interrupt recording. Plan a maintenance window and check playback afterwards.

```sh
docker compose config --quiet
docker compose pull turn
# Only for a source checkout with a build section in compose.yaml
# docker compose build akealens
docker compose up -d --no-build
docker compose ps
docker compose exec turn netstat -lntu
```

Check for coturn UDP 3478 on the private relay IP and the absence of coturn TCP/TLS/DTLS/CLI listeners. Keep WAN forwarding closed while checking the local setup.

1. Verify both HTTPS entrypoints.
2. Under **Settings → Integrations → Remote Access & TURN**, select **Enable TURN for remote access** and save.
3. Open **Diagnostics → System Health → Remote Access & TURN** and select **Run local TURN test**. This tests the local path. [Check the external path](#validation-checklist) separately once the forwarding rules are in place.

## DNS and router rules

Configure public A records (or DNS-only aliases) for WAN HTTPS and TURN. In shared-host mode internal DNS returns the LAN address and needs no separate TURN entry when both endpoints use the same public DNS name.

| Internet ingress | Router destination | Service |
| --- | --- | --- |
| TCP 443 | Docker/proxy host TCP 8443 (or chosen WAN port) | HTTPS with mTLS |
| UDP 443 | Docker host UDP 443 → coturn UDP 3478 | IPv4 TURN |

Keep LAN TCP 443 accessible only to trusted private clients. Reserve UDP 443 for coturn on the public address. Disable HTTP/3/QUIC there, including any UDP publication created by Traefik or another proxy. `ss -lun` and Docker's published port inspection cover different binding mechanisms. Check both, as well as the router's UDP forwarding. Do not forward the backend, ONVIF webhook, direct go2rtc port, TURN relay port range, management interfaces or camera ports. Verify the host/Docker forwarding chains as well as the router firewall. Disable automatic port forwarding and block inbound IPv6 to private listeners.

## Validation checklist

**Before WAN forwarding:** exercise both entrypoints from a trusted machine. Point curl at the WAN listener while keeping the external hostname for SNI and HTTP Host. Use your normal server trust store or approved server CA. The example uses a shared HTTPS name and local test credentials. For separate names, replace both occurrences of `camera.example.com` in each command with the WAN hostname.

```sh
curl --connect-to camera.example.com:443:192.168.1.100:8443 https://camera.example.com/login
curl --connect-to camera.example.com:443:192.168.1.100:8443 \
  --cert phone.crt --key phone.key https://camera.example.com/login
```

- LAN HTTPS without client identity should reach login. After login, the access mode should be local, direct WebRTC should work and the TURN credential endpoint should refuse LAN requests.
- WAN without a certificate or with a client certificate from an untrusted CA must be refused. With a valid client certificate, unauthenticated requests must still require app login. Wrong or absent SNI, mismatched SNI/Host, plaintext and access to unintended routers must never reach Akealens on the WAN listener.
- In shared-host mode verify that both client-supplied authorization headers and duplicate headers cannot select a different mode. Use disposable dummy values. Check the exact trusted proxy IP and ensure raw backend access lacks authorized ingress. For single Traefik, verify the guard, missing/conflicting options and unrelated routers in an isolated test before rollout.
- Restore all deliberate test settings and repeat the expected results after recreating the proxy and application.

**Over mobile data with Wi-Fi off:** check both DNS and firewall paths from outside the LAN. Repeat valid/missing/untrusted certificate tests, login, and check the selected browser candidate is a UDP relay. Test HD/SD video, camera audio and microphone talkback where supported. Verify playback and reconnection when switching between LAN and mobile data. Temporarily block the UDP path in a controlled test to check HTTPS/HLS fallback, then restore UDP and verify WebRTC recovery. Verify the LAN listener and backend are unreachable on both IPv4 and IPv6 from outside. Use Chromium's `chrome://webrtc-internals`, Firefox's `about:webrtc` or browser media statistics to check the selected pair and incoming media packets. Avoid sharing raw SDP or unredacted stats.

### Interpreting Diagnostics

Open **Diagnostics → System Health → Remote Access & TURN** to see saved local tests and manually verified browser media.

The first rows describe current configuration and runtime. The explicit local tests verify the private UDP/STUN listener, authenticated allocation and release, and the allowed peer plus denial of another address. Completed results and timestamps survive restart. Interrupted or outdated results require a retest. These probes never establish public reachability, mTLS or browser media. Report the real external test separately using **Mark as tested**. Select only the media functions actually verified and record a failure or reset the result as needed. A saved manual pass includes when and by whom it was recorded.

Relevant Akealens settings changes invalidate the saved tests. Changes to DNS, NAT, firewall, proxy configuration, client certificates or other infrastructure outside Akealens may be invisible to it. Reset and rerun the checks after those changes. See [validation and hardware acceptance](docs/VALIDATION.md) for the distinction between automated fixtures and physical tests.

## Change or roll back an existing installation

Close the WAN forwards and inbound IPv6 first. Save the working Compose override, ENV, TURN configuration and proxy configuration in a protected directory. Keep the existing TURN secret, ingress tokens, client CA and valid certificates. Apply changes during a maintenance window and recreate the affected services before repeating the checklist.

- **Resolve HTTPS and TURN through one DNS name:** keep the shared HTTPS route and certificates. Change `AKEALENS_TURN_HOST` in the override and `realm` in `turnserver.conf` to the same bare public hostname. Check the A record and UDP routing. Recreate Akealens and TURN so browsers receive ICE credentials for that hostname. Retest before retiring the old TURN DNS record. The secret and WAN mTLS setup can be reused.
- **Move separate HTTPS names to split DNS:** update `PUBLIC_URL` and `AKEALENS_REMOTE_HOST` to the shared host. If there is no local marker, create an independent 32-byte hex token in `turn-private/local-token` (mode 0444 inside the protected mode-0700 directory), mount it read-only at `/run/akealens-turn/local-token` and set `AKEALENS_LOCAL_TOKEN_FILE` to that path. Install distinct WAN/LAN routers and marker middleware with a valid server certificate for the shared name.
- **Move split DNS to one Traefik:** reuse both tokens and the reserved IP. Build equivalent static and dynamic fragments in a disposable staging checkout or adapt the existing configuration against the generator. Copy the original markers into the protected dynamic configuration. Remove the old LAN and WAN Akealens routers when loading the shared file. Keep unrelated routers on their private entrypoints. Remove the old namespace-sharing WAN service only after verifying the new configuration with WAN closed.
- **Upgrade a pre-#19 relay configuration:** retain the pinned coturn image, narrow `NET_BIND_SERVICE` capability, `cap_drop: [ALL]`, UID/GID 65534 and read-only container. Remove obsolete `no-stun`, `no-dtls` and `no-cli` directives from these old configs. Keep UDP-only transport and the original peer ACL. Confirm actual sockets after recreation.
- **Roll back or disable:** with WAN forwarding closed, restore saved proxy/override settings and recreate their services. To disable remote access, also disable issuance in Settings, stop TURN, disable its WAN proxy entrypoint and move the TURN override out of Compose's automatic lookup (merge any unrelated overrides separately). Recreate Akealens with its original LAN config. Existing allocations can outlive issuance being disabled, so block WAN and stop coturn when disconnecting access. Keep the data volume intact.

## Troubleshooting

| Observation | Check |
| --- | --- |
| WAN HTTPS returns 403 after a proxy restart | Actual proxy network IP, forwarded HTTPS scheme, Host and private marker middleware |
| HTTPS works but TURN does not | DNS-only public A record, UDP 443 NAT, HTTP/3 conflicts, actual coturn sockets, enabled issuance, private peer and client network |
| TURN container restarts with permission errors | Check the protected file mounts and pinned coturn capability configuration. The executable needs the narrow capability from the generated override. |
| ICE allocates but no media flows | TURN relay candidates, anonymous STUN Binding support, go2rtc private peer address and UDP 8555, restricted peer permissions and browser stats |
| A device cannot authenticate | Verify its client identity import/expiry, server certificate trust and proxy CA path. Keep WAN closed if an invalid identity gets through. |

Coturn answers anonymous STUN Binding for browser ICE, while authenticated TURN allocations use expiring credentials. Anonymous Binding can still be abused for reflection. Keep a single public UDP listener, avoid publishing relay ports, monitor UDP usage and apply upstream anti-spoofing and appropriate rate controls where available. Relay permissions allow only the private Akealens IP. Coturn enforces peer IP, and Akealens limits signalling to the private go2rtc endpoint. Existing deployments should retain these restrictions. See `prepare-turn.py` for pinned versions, relay range, quotas and private network settings.

The generator inherits Akealens’s recording tmpfs from the base Compose file. New installs use the Docker/Linux default size, and existing explicit limits are preserved. See [Update](UPDATE.md) for the optional migration.

## Updating the allocation limit

Managed coturn defaults are user-quota=0, total-quota=64, max-bps=0 and bps-capacity=0. The global ceiling counts allocations across devices and interfaces, including talkback. Actual stream capacity depends on relay ports, bandwidth and hardware. Authentication and the 600 s maximum allocation lifetime remain in force.

To adopt these limits, run `python3 prepare-turn.py --upgrade-limits` in the active project directory with the updated script. It backs up the complete configuration in `turn-private/turnserver.conf.before-207` before replacing a recognized old configuration atomically. Protect this backup because it contains the TURN secret. A custom combination is left intact. Skip this step for intentional settings identical to old defaults. After an update recreate only the TURN service with the existing Compose override during scheduled maintenance. Roll back by restoring the backup with the original permissions and recreating TURN. Verify UDP, permissions and media after maintenance.

## Recovery on unstable connections

The player tries remote WebRTC once with a twelve-second startup budget, then requests HLS. While HLS plays, recovery probes have 32 seconds total and allow up to 27 seconds for ICE gathering. [Live diagnostics](docs/LIVE-STREAMING.md) explain the deadlines and the direct emergency path. The non-trickle endpoint needs a complete validated relay-only offer. A relay candidate alone does not establish signalling success or video. Failed probes leave HLS active. Retries start at 30 seconds and double up to five minutes with up to 15% jitter. A reported 486 waits at least ten minutes. Some browsers including Safari may expose no TURN response code. A timeout or empty candidate list alone does not establish quota exhaustion.

An administrator can hover the remote status for gathering state, elapsed milliseconds, relay count and available error code. No candidate addresses or SDP are included. A deliberate permission denial for a prohibited test peer is expected. Only an external test establishes WAN reachability. A server-side offer already in progress can outlive a cancelled browser request until go2rtc finishes or times out.

An earlier interface shows the retry message after a simulated quota response.

![Simulated quota response while loading HLS](docs/screenshots/relay-retry.png)

## TCP 443 with a second name

Leave the default setup unchanged for UDP only. For new installs add
`--turn-host turn.example.com --turn-tls` instead of `--turn-use-https-host`.
The TURN name must differ from the external HTTPS name even if both A records
point to the same IPv4 address. Keep the existing UDP forwarding and HTTPS
client certificate checks. No ALPN routing is needed.

1. Before starting coturn, install a trusted full chain for the TURN name and its
   unencrypted private key as `turn-private/tls/fullchain.pem` and `privkey.pem`.
   Restrict the directory and files to the operator and container UID 65534.
   Mount only this directory read-only at `/etc/coturn/tls`. A Traefik HTTPS
   resolver alone does not supply coturn's certificate. Renew both files before
   expiry and restart only coturn during a maintenance window. This interrupts relays.
2. The generated WAN TCP router matches only the exact TURN SNI on
   `websecure-external` with TLS passthrough to the private relay IP on 5349.
   Verify the proxy can reach it. A separate Docker bridge normally cannot.
   Use a private route restricted to this listener or attach the WAN proxy
   to the media bridge with appropriate firewall isolation. Never publish the
   relay range or 5349 to WAN. HTTPS and HLS stay on the mTLS router.
3. For existing separate-name installs, keep all secrets, markers and quotas.
   Without rerunning the generator, mount the directory above in the turn
   service, replace only `no-tls` by the three lines below and merge the TCP
   fragment below into the WAN dynamic file using your actual relay address.
   Keep `no-tcp` and `no-tcp-relay`. Recreate the turn service to apply mounts.

```ini
tls-listening-port=5349
cert=/etc/coturn/tls/fullchain.pem
pkey=/etc/coturn/tls/privkey.pem
```

```yaml
tcp:
  routers:
    akealens-turn:
      rule: "HostSNI(`turn.example.com`)"
      entryPoints: [websecure-external]
      service: akealens-turn
      tls: {passthrough: true}
  services:
    akealens-turn:
      loadBalancer:
        servers: [{address: "172.30.85.3:5349"}]
```

Under **Settings → Integrations → Remote Access & TURN**, enable TURN and **Offer TURN over TLS/TCP 443**.
This controls new browser offers only. Existing connections and listeners
stay up. To roll back, clear the checkbox, remove the TURN TCP router and
restore the UDP-only listener configuration and mounts.

Test externally with UDP allowed, UDP blocked, TLS unreachable and both
blocked. Check actual video and talkback, then open Diagnostics in the same
admin tab for recent paths and setup times. The local probe checks UDP only.
ICE can allocate both transports and consume multiple allocations per peer. Test concurrent clients before changing limits.
Unknown SNI or a missing HTTPS client certificate must never grant app access.
