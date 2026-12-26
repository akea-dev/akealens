# Install Akealens with Docker Compose

[Beta 8](https://github.com/akea-dev/akealens/releases/tag/v1.0.0-beta.8) is available for Linux AMD64 and ARM64. Follow [New installation without Git](#new-installation-without-git) for that release or [Updates](#updates-and-local-build-migration) to keep existing data.

## Single-file LAN setup (Beta 9 development)

**For new installations only.** Check the [release list](https://github.com/akea-dev/akealens/releases) first. Once Beta 9 is published, download [compose.lan.yaml](../compose.lan.yaml) from that tag as `compose.yaml` in an empty private directory and skip the build below. Until then, test a local build from the repository root. Use a fresh data directory on a separate test host for development builds. Never point two services at one database.

```sh
umask 077
docker build -t akealens:beta9-dev -f Dockerfile source
mkdir akealens-lan && cd akealens-lan || exit 1
sed 's|image: ghcr.io/akea-dev/akealens:v1.0.0-beta.9|image: akealens:beta9-dev|' ../compose.lan.yaml > compose.yaml
```

1. Set `x-lan-ip` to the host's private IPv4 address reachable by browsers and cameras. It supplies the port bindings, WebRTC address and ONVIF callback. Override `GO2RTC_LAN_IP` or `ONVIF_WEBHOOK_BASE_URL` only if the addresses differ.
2. Replace `CHANGE_ME` with a long unique password. Use `$$` for a literal dollar sign in Compose. The initial username defaults to `admin`. Keep the file private. Optionally change the host storage path (default `/srv/akealens`). Use a local filesystem for the database and keys.
3. Run `docker compose up -d`. Sign in at `http://<host-ip>:8080`. Remove both ADMIN entries after the first login and run `docker compose up -d` again to recreate the container without those credentials. Existing accounts are never overwritten. If you omit both entries, use `docker compose exec akealens python -m akealens create-admin` instead.

**Network boundary.** This template sends passwords, sessions and video over unencrypted HTTP. Use it only on a trusted LAN. Never forward these ports to the internet. Microphone access normally requires HTTPS. For HTTPS use the [proxy setup](INSTALLATION.md) and remove the direct HTTP port mapping. Set `PUBLIC_URL` to the HTTPS origin and `TRUSTED_PROXY_IP` to the reserved address of the proxy. One hop is assumed unless you explicitly set `TRUSTED_PROXY_HOPS`. An absent proxy IP or `0` ignores forwarding headers. Wildcards and subnets are rejected. Shared-host TURN still requires an HTTPS URL.

**Keys and timezone.** On a fresh installation Akealens creates `/data/installation.key` with owner-only permissions. Protect it and include it in stopped backups. Existing installations must retain their original SECRET_KEY and ENCRYPTION_KEY together. Without a key file or both external keys, an existing database cannot start. The read-only Linux host mount supplies the timezone. Set `TZ` explicitly if the detected zone is wrong or unavailable (UTC fallback). Remove the mount if the host lacks /etc/localtime.

## New installation without Git

On a 64-bit Linux Docker host with Compose v2, Python 3, curl and an HTTPS reverse proxy, use an empty directory. These commands are for a fresh installation only.

```sh
umask 077
mkdir akealens && cd akealens || exit 1
release=v1.0.0-beta.8
base="https://raw.githubusercontent.com/akea-dev/akealens/$release"
curl -fsSL "$base/compose.ghcr.yaml" -o compose.yaml
curl -fsSL "$base/akealens.env.example" -o akealens.env
printf 'AKEALENS_TAG=%s\n' "$release" > .env
python3 -c 'import secrets; print(secrets.token_hex(32))'
python3 -c 'import secrets,base64; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())'
```

Put the first output in SECRET_KEY and the second in ENCRYPTION_KEY in akealens.env. Add AKEALENS_BIND_IP to .env using the Docker host's actual private IPv4 address. Set PUBLIC_URL, TZ, GO2RTC_LAN_IP, TRUSTED_PROXY_HOPS=1 for a single proxy and TRUSTED_PROXY_IP as described in the [LAN guide](INSTALLATION.md#2-prepare-the-storage-and-proxy-network). Prepare /srv/akealens, any external archive mounts and the external proxy network before starting. Keep TCP 8080 private. Preserve ONVIF 8081 and WebRTC 8555 TCP/UDP mappings. Set up [SMB](SMB.md) from the storage page. For [optional TURN](../TURN-SETUP.md), download prepare-turn.py from the same tag and follow the separate proxy and credential instructions.

```sh
docker compose config --quiet
docker compose pull
docker compose up -d
docker compose ps
docker compose exec akealens python -m akealens create-admin
```

Skip create-admin for an existing account or a successful unattended bootstrap. Test login, live view, event playback and storage write access.

## Updates and local-build migration

Before every change, [back up the stopped installation](../UPDATE.md#before-changing-the-running-service), including the complete data directory, archives, keys, .env, akealens.env, Compose files, overrides and prior image ID. Record the exact prior version and keep a usable copy. Confirm the previous snapshot is recoverable. Never run two instances against one data directory.

For an existing local build, work in its deployment directory. Keep the Compose project, service and container names. Replace only the service image with `ghcr.io/akea-dev/akealens:${AKEALENS_TAG:-v1.0.0-beta.8}`, remove the service's build block and pull_policy: never. Compare with [compose.ghcr.yaml](../compose.ghcr.yaml). Preserve any custom ports, environment, authentication, proxy networks, tmpfs, storage paths and TURN override. Keep the same /data bind mount for tapo.db, camera IDs, credentials and queued media. Do not regenerate keys or bootstrap users.

For subsequent updates edit AKEALENS_TAG in .env. Pin a published version such as v1.0.0-beta.8 for controlled upgrades. Use beta for the most recently promoted beta or latest only after a stable release exists. Check release notes and database compatibility before pulling.

```sh
docker compose config --quiet
docker compose pull
docker compose up -d
docker compose ps
```

To roll back, stop the new service, preserve new recordings separately and restore the original Compose files, matching image, keys and stopped snapshot together. Beta.7 uses schema 20 and cannot open schema 21. Never edit the schema number or delete volumes to force a downgrade. Follow [rollback](../UPDATE.md) and verify old and new footage before retiring any backup.
