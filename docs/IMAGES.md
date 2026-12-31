# Install Akealens with Docker Compose

[All guides](README.md) · [First recording](QUICKSTART.md) · [Check your camera](../COMPATIBILITY.md)

For [Akealens 1.1.0 RC1](https://github.com/akea-dev/akealens/releases/tag/v1.1.0-rc.1), the templates below use the public Docker image `ghcr.io/akea-dev/akealens:v1.1.0-rc.1` by default. Docker Compose selects the image for your Linux host (AMD64 or ARM64). No registry login or local build is required.

For **[1.0.0 Stable](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/INSTALLATION.md)** follow the [tagged Compose guide](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/IMAGES.md). Keep the RC on a [separate host](INSTALLATION.md#try-110-in-isolation).

- [Direct LAN access](#single-file-lan-setup) with one Compose file.
- [HTTPS through an existing Traefik network](TRAEFIK.md) with the file-provider route.
- [External proxy with separate environment files](#new-installation-without-git) for a deployment that supplies its own keys.
- [Update an existing deployment](#updates-and-local-build-migration) without replacing keys or data.

Choose **one** layout. All three examples use the same Compose project name, local storage path and camera ports. A new directory alone does not isolate a second recorder.

## Single-file LAN setup

Use this template for a **new installation on a trusted LAN**. The browser connects over HTTP. Anyone able to intercept that traffic could read passwords and video. Do not forward these ports to the internet. For microphone access, use [HTTPS](TRAEFIK.md). Plan [remote access](../TURN-SETUP.md) separately.

<a name="get-the-file"></a><a name="edit-two-values-in-composeyaml"></a><a name="start-and-sign-in"></a>Follow [the single-file walkthrough](QUICKSTART.md) to download `compose.lan.yaml`, set the host address and initial password, sign in and play a real event.

The [template](../compose.lan.yaml) binds TCP 8080 for the web interface, TCP 8081 for camera callbacks and TCP/UDP 8555 for WebRTC. Check available space at `/srv/akealens`. Keep the file private. Use `docker compose config --quiet` to validate without displaying secrets.

If you prefer interactive setup, remove the two `ADMIN_` entries **before** starting. After the service starts, create the first account with `docker compose exec akealens python -m akealens create-admin`. For unattended bootstrap use a unique password of at least eight characters. After the first successful login remove both entries and recreate the service with `docker compose up -d`.

### Optional settings

These options apply to the LAN and Traefik templates. Edit environment entries under `services.akealens.environment` unless indicated. Recreate the service after changing the Compose file. This briefly interrupts recording.

| Setting | Default and purpose |
| --- | --- |
| `ADMIN_USERNAME` | Defaults to `admin` during initial setup. Changing it later will not rename an existing account. |
| `TZ` | Uses the read-only host timezone file, falling back to UTC. Set a name such as `Europe/Zurich` if needed. If the host lacks `/etc/localtime`, remove that mount and set `TZ`. |
| `PUBLIC_URL` | Omit for direct HTTP. Set the HTTPS origin behind a reverse proxy. Setting this alone does not enable TLS. Shared-host TURN requires it. |
| `TRUSTED_PROXY_IP`, `TRUSTED_PROXY_HOPS` | Omit the IP or use `"0"` to ignore forwarded headers. A single reserved proxy IP enables one hop by default. Only override the hop count for a known proxy chain. Wildcards and subnets are rejected. |
| `GO2RTC_LAN_IP`, `ONVIF_WEBHOOK_BASE_URL` | Default to the LAN IP and `http://<host-ip>:8081`. Override only for different network routes. |
| `SECRET_KEY`, `ENCRYPTION_KEY` | Generated together on a fresh installation unless both are supplied. Keep existing external keys unchanged. |
| `volumes` | Change the host side of `/srv/akealens:/data` to use another persistent local directory. Keep the container path `/data`. |

For HTTPS, connect the container to the proxy network and remove the direct HTTP port binding. See the [proxy guide](INSTALLATION.md#2-prepare-the-storage-and-proxy-network). Always back up `/data/installation.key` with the database when using generated keys. If an existing database lacks its keys, restore them from backup before starting.

## New installation without Git

Use this layout for a separate HTTPS proxy and explicit application keys. The [LAN template](QUICKSTART.md) and [Traefik template](TRAEFIK.md) also work without Git and generate keys automatically.

On a 64-bit Linux Docker host with Compose v2, Python 3, curl and an HTTPS reverse proxy, use an empty directory. These commands are for a fresh installation only.

```sh
umask 077
mkdir akealens && cd akealens &&
release=v1.1.0-rc.1 &&
base="https://raw.githubusercontent.com/akea-dev/akealens/$release" &&
curl -fsSL "$base/compose.ghcr.yaml" -o compose.yaml &&
curl -fsSL "$base/akealens.env.example" -o akealens.env &&
printf 'AKEALENS_TAG=%s\n' "$release" > .env &&
python3 -c 'import secrets; print(secrets.token_hex(32))' &&
python3 -c 'import secrets,base64; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())'
```

Keep the two generated keys private. Stop if either download or key generation failed.

| File | Set before starting |
| --- | --- |
| `.env` | Keep `AKEALENS_TAG=v1.1.0-rc.1`. Add `AKEALENS_BIND_IP` with the Docker host's private IPv4 address for camera notifications and WebRTC. |
| `akealens.env` | Paste the first key into `SECRET_KEY` and the second into `ENCRYPTION_KEY`. Set `PUBLIC_URL` and `TZ`. Uncomment `GO2RTC_LAN_IP` and set the host address reachable by browsers. For one proxy set `TRUSTED_PROXY_HOPS=1` and `TRUSTED_PROXY_IP` to its reserved address on the Docker network. |
| `compose.yaml` | Check the data path and network. The defaults are `/srv/akealens` and the external network `proxy`. Keep TCP 8080 private. Preserve TCP 8081 and TCP/UDP 8555 on the LAN. |

[Prepare the storage and proxy network](INSTALLATION.md#2-prepare-the-storage-and-proxy-network), including any external archive mounts. Start the service and check its status.

```sh
docker compose config --quiet && docker compose pull && docker compose up -d
docker compose ps
```

Once the service reports `healthy`, create the first administrator.

```sh
docker compose exec akealens python -m akealens create-admin
```

Skip `create-admin` if a bootstrap account already exists. Sign in over HTTPS and [check a first event](QUICKSTART.md#5-add-your-camera-and-check-the-first-recording). Configure [SMB](SMB.md) and [optional TURN](../TURN-SETUP.md#generate-turn-and-proxy-configuration) separately. For TURN, use the generator and matching Python modules from the same release.

## Updates and local-build migration

Before every change, [back up the stopped installation](../UPDATE.md#updating-a-published-image), including the complete data directory, archives, keys, any `.env` and `akealens.env`, Compose files, overrides and prior image ID. Record the exact prior version and keep a usable copy. Confirm the previous snapshot is recoverable. Never run two instances against one data directory.

For an existing local build, work in its deployment directory. Keep the Compose project, service and container names. Replace only the service image with `ghcr.io/akea-dev/akealens:${AKEALENS_TAG:-v1.1.0-rc.1}`, remove the service's `build` block and `pull_policy: never`. Compare with [compose.ghcr.yaml](../compose.ghcr.yaml). Preserve any custom ports, environment, authentication, proxy networks, tmpfs, storage paths and TURN override. Keep the same `/data` bind mount for `tapo.db`, camera IDs, credentials and queued media. Do not regenerate keys or bootstrap users.

When you change an image, use the [published image procedure](../UPDATE.md#updating-a-published-image) for the placement of the version tag, start commands and verification. Pin `v1.1.0-rc.1` for this trial or `v1.0.0` for Stable for controlled upgrades. The moving tags `rc` and `beta` follow their respective pre-release channels. The `latest` channel follows stable releases.

For rollback, [restore the matching stopped snapshot and image together](../UPDATE.md#rollback). Never change the schema number by hand or delete volumes to force a downgrade.
