# Install Akealens with Docker Compose

For a first installation at home, start with [Your first Akealens recording](QUICKSTART.md).

For [Akealens 1.0.0 Beta 10](https://github.com/akea-dev/akealens/releases/tag/v1.0.0-beta.10), the templates below use the public Docker image `ghcr.io/akea-dev/akealens:v1.0.0-beta.10` by default. Docker Compose selects the image for your Linux host (AMD64 or ARM64). No registry login or local build is required.

- [Direct LAN access](#single-file-lan-setup-beta-10) with one Compose file.
- [HTTPS through an existing Traefik network](TRAEFIK.md) with the file-provider route.
- [External proxy with separate environment files](#new-installation-without-git) for the original deployment layout.
- [Update an existing deployment](#updates-and-local-build-migration) without replacing keys or data.

## Single-file LAN setup (Beta 10)

Use this template for a **new installation on a trusted LAN**. The browser connects over HTTP. Anyone able to intercept that traffic could read passwords and video. Do not forward these ports to the internet. Use the [HTTPS setup](INSTALLATION.md#new-lan-installation) for remote access or browser microphone support.

### Get the file

Use 64-bit Linux, Docker Engine and Compose v2. The command below downloads the Beta 10 template. For Beta 8, use its [tagged proxy instructions](https://github.com/akea-dev/akealens/blob/v1.0.0-beta.8/docs/IMAGES.md#new-installation-without-git).

```sh
umask 077
mkdir akealens && cd akealens || exit 1
curl -fsSL https://raw.githubusercontent.com/akea-dev/akealens/v1.0.0-beta.10/compose.lan.yaml -o compose.yaml
```

<details>
<summary>Testing Beta 10 before publication</summary>

Instead of the download above, run these commands from a Beta 10 checkout on a separate test host with a fresh data directory.

```sh
umask 077
docker build -t akealens:beta10-dev -f Dockerfile source
mkdir akealens-lan && cd akealens-lan || exit 1
sed 's|image: ghcr.io/akea-dev/akealens:v1.0.0-beta.10|image: akealens:beta10-dev|' ../compose.lan.yaml > compose.yaml
```

</details>

### Edit two values in compose.yaml

| Setting | What to enter |
| --- | --- |
| `x-lan-ip` | The Docker host's private IPv4 address reachable by browsers and cameras. Enter it once at the top of the file. Keep the YAML anchor `&lan-ip`. |
| `ADMIN_PASSWORD` | Replace `CHANGE_ME` with a long, unique password of at least eight characters. Use `$$` for a literal dollar sign in Compose. |

The [template](../compose.lan.yaml) binds TCP 8080 for the web interface, TCP 8081 for camera callbacks and TCP/UDP 8555 for WebRTC. Check available space at `/srv/akealens`. Keep the file private and do not share the rendered configuration.

### Start and sign in

```sh
docker compose config --quiet && docker compose up -d
docker compose ps
```

Open `http://<host-ip>:8080` and sign in as `admin`. After the first successful login remove both ADMIN entries and run `docker compose up -d` again to clear them from the container environment. Existing accounts are preserved. If you prefer to omit both entries from the start, create the first account interactively with `docker compose exec akealens python -m akealens create-admin`.

Choose **Cameras > Add camera** and enter the local Tapo camera account. Select **Continue**, then **Test connection** on the camera page to enable recording. Trigger motion, wait for post-roll and verify playback in **Live & Archive**.

### Optional settings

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

On a 64-bit Linux Docker host with Compose v2, Python 3, curl and an HTTPS reverse proxy, use an empty directory. These commands are for a fresh installation only.

```sh
umask 077
mkdir akealens && cd akealens || exit 1
release=v1.0.0-beta.10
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

Before every change, [back up the stopped installation](../UPDATE.md#updating-a-published-image), including the complete data directory, archives, keys, .env, akealens.env, Compose files, overrides and prior image ID. Record the exact prior version and keep a usable copy. Confirm the previous snapshot is recoverable. Never run two instances against one data directory.

For an existing local build, work in its deployment directory. Keep the Compose project, service and container names. Replace only the service image with `ghcr.io/akea-dev/akealens:${AKEALENS_TAG:-v1.0.0-beta.10}`, remove the service's build block and pull_policy: never. Compare with [compose.ghcr.yaml](../compose.ghcr.yaml). Preserve any custom ports, environment, authentication, proxy networks, tmpfs, storage paths and TURN override. Keep the same /data bind mount for tapo.db, camera IDs, credentials and queued media. Do not regenerate keys or bootstrap users.

For subsequent updates edit AKEALENS_TAG in .env for compose.ghcr.yaml or change the image tag directly in the LAN or Traefik template. Pin a published version such as v1.0.0-beta.10 for controlled upgrades. Use beta for the most recently promoted beta or latest only after a stable release exists. Check release notes and database compatibility before pulling.

```sh
docker compose config --quiet
docker compose pull
docker compose up -d
docker compose ps
```

To roll back, stop the new service, preserve new recordings separately and restore the original Compose files, matching image, keys and stopped snapshot together. Beta.7 uses schema 20 and cannot open schema 21. Never edit the schema number or delete volumes to force a downgrade. Follow [rollback](../UPDATE.md) and verify old and new footage before retiring any backup.
