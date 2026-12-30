# Federation over a private network

[All guides](README.md) · [Network checklist](#network-checklist) · [Pair two installations](#pair-two-installations) · [Troubleshooting and recovery](#operations-and-recovery)

**View two locations in one browser while each keeps recording locally.** For example, sign in at home (**Site A**, the controller) and select a camera at your workshop (**Site B**, the camera site). When the private link goes down, the workshop recorder can still save video. Remote viewing depends on the link. For a phone away from home with just one recorder, see [remote browser access](../TURN-SETUP.md).

Run the same Akealens version at both sites. A requests the selected camera by site and camera number, so both sites can have a Camera 1. The browser only needs to reach A. For viewing, A needs no camera address, camera password or storage credentials from B. Each site keeps its own accounts, recordings and storage. Pairing does not back up the archive. Removing a pairing leaves recordings in place.

Open the [editable network diagram](diagrams/federation.drawio) in diagrams.net. Its three pages show the network paths, the live and talkback sequence, and a two-Raspberry-Pi test plan.

## Choose what to share

In **1.0.0**, B chooses the maximum access per camera. Check the built-in **User** role on A before pairing. By default its members receive all the rights that B shares. Restrict roles on A as needed.

| What the viewer needs | Allow on B and in the viewer's role on A |
| --- | --- |
| See and hear the camera | **Live video & audio** |
| Speak or move the camera | Live access plus **Talkback** or **PTZ** for each function required |
| Review recordings | **Archive**. Anyone who can play a recording can also save the video they receive. |
| Use the download and export controls | **Archive** and **Export**, with exports enabled at B |

Only B can administer its cameras or hide and delete recordings in 1.0.0. Manually disabling a source camera ends live access and controls while preserving authorized archive access. Recheck grants on both sides after upgrades. Revoking an active WebRTC session can cause other viewers to reconnect when the shared gateway restarts.

## Network checklist

Provide private routing, for example through a VPN managed by the operator. Check reachability from the controller container, including any Docker subnet overlaps. Synchronize the clocks on both hosts. Assign each installation its own local IANA time zone using `TZ`, for example `Europe/Paris` and `Asia/Tokyo`.

| Source | Destination | Required for |
| --- | --- | --- |
| Site A controller | Site B private IPv4, TCP 443 or configured HTTPS port | Discovery, authentication, signaling, PTZ, calendar, timeline, previews, MP4 playback, exports and receive-only HLS |
| Site A gateway | Site B private IPv4, UDP 8555 with return traffic | Direct WebRTC live audio/video and talkback |
| Browser | Site A only | Existing [LAN live streaming](LIVE-STREAMING.md) or [external access](../TURN-SETUP.md) |

There is no inter-site TURN server. Site B needs no public DNS record or inbound Internet port. Restrict the two private paths to the controller's VPN source. The address entered in Site A must match Site B’s advertised `GO2RTC_LAN_IP`. When the single-file template sets only `LAN_IP`, Akealens uses that value for both. The published UDP port must be reachable at the same address. Configure the VPN to route that address. HTTPS success alone cannot test the UDP path. Leave go2rtc administration and RTSP on loopback. Camera listeners and camera callback port 8081 stay local.

Use HTTPS for both admin interfaces and for the browser microphone. The receiving site must recognize the connection as HTTPS. A plain HTTP LAN installation needs an HTTPS endpoint, for example a [private Traefik router](TRAEFIK.md). Configure `TRUSTED_PROXY_IP` and `TRUSTED_PROXY_HOPS` for the actual proxy. Forward `POST /api/federation/v1` unchanged, including the Authorization header, original scheme and request length. Avoid browser login redirects, response buffering and body logging on that path. Do not expose backend port 8080.

## Pair two installations

1. Sign in as administrator in Site B and open **Settings → Federation**. Under **Share local cameras**, enter the name of this site and select the cameras and actions to share. Generate a pairing code. Send it and the displayed site ID securely to the Site A administrator. Each code is single-use, valid for five minutes. Generating a new code replaces the previous one.
2. In Site A open **Settings → Federation → Add remote site**. Enter Site A's own name, Site B's private IPv4 address, the HTTPS hostname used by its certificate or proxy and the code. The hostname is used for TLS and the HTTP Host header. The socket always connects to the supplied IP. Leaving the hostname blank requires an IP certificate or a verified pin. Only RFC 1918 addresses and ports 443 or 1024–65535 are accepted.
3. By default the controller checks the certificate chain and hostname using its system trust store. With a self-signed or private certificate, enter the SHA-256 fingerprint of the actual server leaf certificate under **Advanced settings**. Obtain it independently from the server administrator, for example using `openssl x509 -in server.crt -noout -fingerprint -sha256` on the server's certificate file. An explicit pin replaces chain and host validation with an exact certificate match. Akealens verifies it before sending sensitive data. A mismatched pin blocks the connection.
4. Select **Verify site**. Compare the site ID with the value displayed in Site B, check the name and endpoint, then confirm in the same signed-in browser. Both sites retain a protected pairing credential. The API uses signed requests with a timestamp, a fresh nonce and a short replay cache. It does not use browser cookies to authorize a peer.
5. Review the discovered cameras. Site A administrators and the default User role automatically receive the actions shared by Site B. Use **Security → Roles** on Site A to restrict User or grant selected rights to custom roles. Review who has the User role before sharing sensitive cameras.

Site B sets the maximum available rights. The same selection controls work when creating and editing a share. Select all cameras, a site, a camera or a single function. Expand **Advanced settings** on an existing connection to see the site ID and technical details. The controller keeps each role's choices by site and camera ID when a site is offline, a grant disappears or a site is paired again with the same identity. A rebuilt site with a different identity counts as a new site.

## Access and playback

**Check the pairing with a regular viewer account.** In **Live & Archive**, choose the Site B camera group. Check that only the intended cameras and controls appear. If you shared recordings, play a known clip and seek through it. If you shared talkback, confirm the sound with someone at B. A successful site refresh alone verifies none of these media paths.

- Live access includes incoming audio. PTZ and microphone access each require live access plus their own grant. The camera must support the requested control. Configure the [talkback password](LIVE-STREAMING.md#speak-through-the-camera) at Site B first. Microphone permission is requested at the browser's Site A origin.
- Archive access allows playback. Anyone with playback access can save the original video bytes. The separate export grant enables the download controls and lets Akealens assemble a new clip. Enable exports at Site B and grant both privileges. A job belongs to the initiating viewer session and pairing. Existing export limits, checks and temporary storage apply at Site B.
- Live media starts on demand. HLS is receive-only. The calendar and export selection use the recording site's local day. Site B reads local disk or [SMB](SMB.md) footage, with previews and HTTP range requests proxied through Site A.
- The receiving site rechecks its grant on each operation. The controller checks the signed-in user's session and permissions. Removing a grant blocks subsequent requests using a previously copied URL. In-flight streams recheck authorization. Revoking an active WebRTC session can restart the shared gateway and briefly interrupt other live viewers. Video already delivered to a browser cannot be recalled.
- Camera administration and recording deletion remain local. Federation does not run a second recorder or mirror the archive.

## Operations and recovery

Use **Refresh** to check HTTPS, API v1, authentication and camera discovery. The panel shows last successful contact in UTC, response time, software version, time zone, free local storage, camera states and recording segment health. It does not certify the audio path. Check live video, HLS fallback, microphone with an actual listener, archive seek and export separately.

**Live & Archive** loads local cameras immediately. It updates remote choices in the background when opened, when returning to a tab and normally every 30 seconds while visible. Cached grants expire after 75 seconds. A failed inventory refresh hides the affected cameras and retries back off to five minutes. Use **Refresh** under **Settings → Federation** to retry sooner. The controller supports up to 12 remote sites with up to 256 discovered cameras per site. API v1 rejects incompatible versions. A failed request never triggers a recording deletion or a scan of the other site's disk.

- **403** — Check HTTPS proxy trust, certificate pin, clock synchronization, the sharing administrator's active role and both sets of grants. Signed requests allow up to 60 seconds of clock skew.
- **409** — Check API compatibility, camera state and media availability.
- **429** — Wait before retrying. Each remote site limits simultaneous media and control requests to protect recording capacity.
- **503** — Check VPN routing, HTTPS identity and gateway availability. If only direct live media fails, inspect UDP 8555 and the advertised edge IP.
- **Rotate or remove** — Revoke the incoming grant in Site B and remove the outgoing site in Site A. Each action only changes its own installation and works offline. Pair again with a fresh code for a new credential, endpoint or leaf fingerprint. A normal certificate renewal with a trusted chain and unchanged hostname needs no new pin when pinning is disabled.
- **Restore** — Configuration backups omit federation trust. Revoke the old relationship at the surviving site before pairing again. After an interrupted pairing, remove any incomplete relationship at both ends before retrying.

The initial version uses an administrator-provided HTTPS endpoint. Automatic certificate provisioning, client certificate enrollment and VPN management are outside the application. Browser TURN credentials, camera authentication and site pairing credentials are separate.

## Validation

`tests/test_federation_sites.py` runs two isolated Flask installations over loopback TLS with a temporary certificate. Tests cover scoped discovery, identity confirmation, replay rejection, revocation, range playback, previews, indexing and FFmpeg exports. Chromium exercises live HLS, archive playback, download and revocation with synthetic video and a simulated PTZ controller. To exercise the packaged HLS.js player in a source checkout, point `HLS_JS` at a local copy of the bundled script. A real camera speaker, VPN impairments, NAS availability and long recording runs require separate field verification. See [Validation](VALIDATION.md).
