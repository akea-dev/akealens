# Install a reviewed GHCR release

**Availability** — v1.0.0-beta.8 is a candidate. Use these instructions only after the release page lists the image, digests and corresponding source and the image is publicly accessible. For a local build follow [LAN installation](INSTALLATION.md).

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

Put the first output in SECRET_KEY and the second in ENCRYPTION_KEY in akealens.env. Add AKEALENS_BIND_IP to .env using the Docker host's actual private IPv4 address. Set PUBLIC_URL, TZ, GO2RTC_LAN_IP and trusted proxy settings as described in the [LAN guide](INSTALLATION.md#2-prepare-the-storage-and-proxy-network). Prepare /srv/akealens, any external archive mounts and the external proxy network before starting. Keep TCP 8080 private. Preserve ONVIF 8081 and WebRTC 8555 TCP/UDP mappings. Set up [SMB](SMB.md) from the storage page. For [optional TURN](../TURN-SETUP.md), download prepare-turn.py from the same tag and follow the separate proxy and credential instructions.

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
