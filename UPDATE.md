# Updating Akealens

[All guides](docs/README.md) · [Configuration backups](docs/BACKUPS.md) · [Rollback](#rollback)

**Stable is [1.0.0](https://github.com/akea-dev/akealens/releases/tag/v1.0.0).** Use the [published image procedure](#updating-a-published-image) for a normal release upgrade. For a reviewed source build, follow [the stopped snapshot procedure](#before-changing-the-running-service). In either case keep the old image, the data it last used and its matching keys. Test the restore on a separate copy before changing a working recorder.

## Testing the 1.1.0 development branch

1.1.0 has no published image for this work. Keep a separate test installation. Record the Git commit, since two builds can still display the same version and build number. A shared schema number does not guarantee that an older program can safely open newer journals, permissions or settings.

| After upgrading an isolated copy | Check |
| --- | --- |
| Accounts and sharing | Verify older [role restrictions](docs/INSTALLATION.md#camera-permissions-and-default-credentials) before granting Archive or both PTZ levels. Existing shares keep their scope. [Managed Site](docs/FEDERATION.md) requires a deliberate handover. |
| Camera and recording settings | Verify local and Tapo credentials, disabled cameras, Home, schedules, audio and individual recording exceptions. Activation defaults for new cameras do not replace existing PTZ choices. |
| Storage and memory | Check [retention and SMB](docs/SMB.md), [automatic buffer allocation](#recording-buffer-in-this-update) and publication of pending work. Rerun the [capacity benchmark](docs/CAPACITY.md) if needed. |
| Monitoring and automation | Check Recording Integrity, personal live diagnostics under **My profile**, [Home Assistant commands](docs/API.md#recording-mode-compatibility) and playback at both ends of each site connection. |

See the [versioned upgrade and rollback trials](docs/measurements/1.1.0-milestone-evidence.md#published-predecessor-matrix) for known test coverage. Rehearse these checks on the exact build you intend to run.

## Before upgrading from RC1 to 1.0.0

Use [1.0.0 Stable](https://github.com/akea-dev/akealens/releases/tag/v1.0.0), build `26Q4.1`, and the versioned image `ghcr.io/akea-dev/akealens:v1.0.0`. RC1 (`26Q4.1-rc.1`) remains the supported baseline. Both use schema 27. There is no database migration or bulk media conversion for this update. Preserve pending work and allow it to drain. An upgrade cannot recreate previously lost footage.

1.0.0 imports [configuration backups](docs/BACKUPS.md#compatible-configuration-backups) from Beta 15 (schema 25) through schema 27. Older backup files require a separate recovery attempt in Beta 15. Check roles, camera assignments and credentials before creating a replacement backup.

Preserve a stopped snapshot with all keys before first start. The [configuration backup](docs/BACKUPS.md) excludes videos, deployment files and proxy certificates. Store it separately and test recovery. An in-place update keeps existing identities. A configuration restore invalidates prior sessions and integration grants.

- For historical upgrades, schema 26 maps each existing local archive entitlement to the right to hide footage. Permanent deletion stays with administrators until granted explicitly. Verify custom exclusions and site limits in **Security → Roles**.
- RC1 already applied schema 27, which converts saved defaults into named, encrypted profiles. Individual credentials and inheritance remain independent for local access and talkback. Check **Security → Credentials** and the status of every camera. Previously stopped cameras stay stopped. Manually disabled cameras require explicit reactivation.
- Verify the audio path, a newly published clip, archive playback and a restricted account. Repeat the capacity test if you rely on an earlier estimate. Advanced diagnostics retains each administrator's choice under **Diagnostics → Diagnostic settings**.
- Upgrade both ends of a [Federation connection](docs/FEDERATION.md), check inventory and grants, and install the matching [Home Assistant component](docs/HOME-ASSISTANT.md).

## Independent restore check

Use this checklist before changing the live service. Keep a protected, untouched stopped snapshot. Restore a second copy on an isolated host, including the entire data mount with SQLite sidecars, saved overrides, camera namespaces, pending clips, installation key or original external keys, and any separate archive. Restore the matching environment, time zone, Compose files and proxy configuration. Keep the copy disconnected from production cameras and SMB shares. Use an isolated copy of the SMB archive with matching encryption requirements for remote playback tests.

1. Verify the restored database with SQLite `PRAGMA quick_check`. Start the matching previous image against the working copy. Check sign-in, restricted access with a second account, settings and playback of an older clip.
2. Stop it and repeat with a copy of the same snapshot and the candidate. Verify schema 27, credentials, restrictions and older playback. On a dedicated test camera check a newly published clip with sound. For [continuous recording](docs/RECORDING.md#continuous-recording), also check quiet video and a motion marker. Keep archive paths unchanged inside the container. Verify deleted recordings remain inaccessible from a regular test account after reindexing. Review ambiguous replacements as an administrator before restoring access. A replacement of the same length, or one with a pre-Beta 12 deletion marker, can stay restricted until explicitly restored.
3. Stop the candidate. Preserve newly recorded media separately. Rehearse rollback with the previous image, its keys and another fresh copy of the pre-upgrade snapshot. Repeat login, permissions and playback checks. Never start an older image against a newer database as a rollback test.

## Updating a published image

Use the existing deployment directory and check the [release notes](https://github.com/akea-dev/akealens/releases) for the target version. Never replace an existing HTTPS setup with the LAN template. Keep both original environment keys, timezone, camera data and proxy settings. For a [local build migrating to GHCR](docs/IMAGES.md#updates-and-local-build-migration), preserve the service and project names.

1. Save the current Compose file, overrides, any environment files and the running image ID in a protected backup location. Keep a local copy of the old image. Confirm the actual host path mounted at `/data` and any external archive paths.
2. Run `docker compose stop --timeout 60 akealens`. Back up the **entire stopped data directory**, including SQLite sidecars, recordings, pending files and `installation.key` if present. Include separate archive mounts. Verify that the backup can be restored before continuing.
3. For the LAN or Traefik template, change the `image` line in `compose.yaml` to the published version. For `compose.ghcr.yaml`, set `AKEALENS_TAG` in the existing `.env`. For this update use `v1.0.0`.
4. Run the following commands and verify login, camera status, an older recording and a new event.

```sh
docker compose config --quiet && docker compose pull && docker compose up -d
docker compose ps
```

1.0.0 requires schema 27. Never regenerate keys to recover credentials. To roll back, stop the new service and save any newer footage separately. Restore the previous Compose files, keys, complete stopped data snapshot and matching image together. Beta 8 requires external keys and cannot read the generated key file directly.

## Updating the local image

Keep the existing Compose build context, service, ports, proxy, keys and storage. Migrations run atomically. Keep camera namespaces and archive mounts unchanged.

The rebuildable recording index retains existing duration entries and adds stream signatures lazily. Background indexing and the first export of older recordings may perform extra validation. A rebuilt index never changes the original media. The manual maintenance procedure also preserves files outside the scope of a configuration backup.

## Supported installations

Ongoing compatibility starts at 1.0.0 RC1, including accounts, archives, permissions, profiles and pending work. Use the [stopped snapshot procedure](#before-changing-the-running-service) before updating. If startup reports an unsupported or unversioned database, verify the data mount and the version that created it. Keep the original database and archive together. Never change the schema number by hand. Internal pre-import schemas have no direct upgrade path here.

## Settings and storage

Keep your own Compose configuration and keys. When adopting the new example set AKEALENS_BIND_IP in the Compose project .env and configure GO2RTC_LAN_IP separately as described in [Installation](docs/INSTALLATION.md). No host IP is bundled.

New installations keep 30 days and reserve 2 GiB. An installation can already have unlimited retention and a 1 GiB reserve. Check saved overrides before resetting settings. A pending retention initialization recorded in schema 20 is still honored. Explicit saved settings and environment overrides are retained. An older clip interval that only works with the old implicit 10-second segment keeps that segment. Existing SMB destinations continue to require encryption until explicitly changed.

With no saved or environment preference, HLS uses HD and RAM buffering starts enabled. 1.0.0 uses the configured RAM allowance. Development builds use automatic allocation. Recording Integrity and recorder diagnostics are opt-in. Check Diagnostics after upgrading if you relied on previously implicit monitoring. Basic health and camera ping monitoring remain available.

## Camera monitoring on upgrade

Check the old sample entry in `akealens.env` before updating. Remove `PING_HISTORY=0` if it came from the old default and you want automatic monitoring. Leave it in place for an intentional opt-out. With no override, monitoring starts enabled. Saved changes in **Diagnostics → Diagnostic settings → Camera ping monitoring** take precedence and apply live. Resetting Diagnostic settings restores all settings on that page to their defaults, including switching Recording Integrity off.

See [recorder diagnostics](docs/RECORDER-DIAGNOSTICS.md) for incident retention, extended measurements and optional RTP timing. The image update itself keeps the previous recording clock unless explicitly configured.

## Browser migration

The server computes one content hash at application startup for bundled static files, templates, translations and application modules. Recreate the image normally and serve its HTML and assets together. The browser can privately cache files under `/static/<hash>/` for a year. Old static URLs remain available with `no-store`. Retired hashed URLs return 404. No service worker or cache deletion is involved.

Pass through the application cache headers. Do not cache HTML, redirects, API responses, access mode, TURN credentials or signalling at a shared proxy. Preserve the entire hashed path. Remove any old proxy rules that override these headers and invalidate previously cached HTML on upgrade. Do the same after rollback.

The first versioned page loads a new set of URLs even if old JavaScript remains cached. Old code already running in a tab cannot detect its first upgrade. If an old page remains open or a proxy served stale HTML, save edits and reload the page once. Future tabs check the build on page show, on returning to a visible tab and every five minutes while visible, at most once per 30 seconds. The update link lets you choose when to navigate. Save edits first. Navigation ends browser playback and talkback. Server recording continues independently.

## Controlled stop and recovery

Before recreating the service, add `stop_grace_period: 60s` under `services.akealens` in your active Compose file, as in [compose.yaml](compose.yaml). Check the effective configuration including overrides. Give external update scripts and service managers at least 60 seconds too. The old container keeps its previous defaults until recreation. The explicit stop timeout below gives it extra time, but only the updated application can drain active recordings for 30 seconds within a shared 55-second budget.

Keep the data and archive mounts, ownership, credentials and camera paths unchanged. Allow any pending archives to finish recovery on their original storage before moving a mount. On restart, check **Diagnostics → System Health** and **Recording Integrity** for new frames, segments, subscription recovery, interrupted periods and pending work. Retain the stopped snapshot for rollback, including journals and media. A hard kill can lose volatile footage.

## Recording buffer in this update

For 1.1.0 development builds the recorder and capacity tests share [automatic RAM buffering](docs/RECORDING.md#recording-buffer-and-recovery). Existing tmpfs limits, including 512 MiB, can stay in place. No Compose edit is required. Older `RAM_BUFFER_MIB` and saved size values are ignored. Saving settings or creating or staging a backup drops the retired size. An explicit RAM-off setting and unrelated preferences remain in effect. Earlier capacity results are stale. Run Quick or Full again. Before rollback keep the pre-upgrade settings with the stopped snapshot if the earlier version needs the old size.

Wait for an active motion event to finish before a planned update when possible. Completed protected segments are synced to the data mount. Container recreation clears volatile pre-roll. Existing camera settings and recordings require no migration for the buffer or capacity test.

## Before changing the running service

Use a shell with access to Docker and the data files. Start in the **active deployment’s Compose directory**. Set `SOURCE` to the reviewed checkout containing the new Dockerfile and `BACKUP_ROOT` to an existing, protected backup filesystem outside the deployment and all data mounts. Keep this shell open. Adapt the config filenames for custom Compose files, overrides, .env, external secrets and key files. Include every external archive mount (including a custom STORAGE_LOCAL_ROOT) in the space check and snapshot.

```bash
set -eu
: "${SOURCE:?set SOURCE to the reviewed checkout}" "${BACKUP_ROOT:?set BACKUP_ROOT first}"
umask 077
id=$(docker compose ps -q akealens)
test -n "$id"
docker inspect -f '{{range .Mounts}}{{println .Source "->" .Destination}}{{end}}' "$id"
data=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Source}}{{end}}{{end}}' "$id")
test -n "$data" && test -f "$data/tapo.db"
stamp=$(date -u +%Y%m%dT%H%M%SZ)
backup=$(mktemp -d "$BACKUP_ROOT/akealens-$stamp-XXXXXX")
rollback="akealens:rollback-$stamp"
docker tag "$(docker inspect -f '{{.Image}}' "$id")" "$rollback"
printf '%s\n' "$rollback" > "$backup/rollback-tag"
du -sh "$data"
df -h "$data" "$backup" "$(docker info -f '{{.DockerRootDir}}')"
cp -a compose.yaml akealens.env "$backup/"
for file in .env compose.override.yaml turn-private; do
    if [ -e "$file" ]; then cp -a "$file" "$backup/"; fi
done
```

Confirm sufficient space for the full stopped data snapshot, a standalone database copy, the build and subsequent recordings. If the review checkout and deployment are separate, build from the checkout and continue running Compose from the deployment. Build while the original instance still records.

```bash
docker build -t akealens:local -f "$SOURCE/Dockerfile" "$SOURCE/source"
docker compose config --quiet
docker compose stop --timeout 60 akealens
cp -a "$data" "$backup/data"
python3 - "$backup/data/tapo.db" "$backup/tapo-consistent.db" <<'PY'
import sqlite3, sys
from pathlib import Path
with sqlite3.connect(Path(sys.argv[1]).resolve().as_uri() + '?mode=ro', uri=True) as src:
    with sqlite3.connect(sys.argv[2]) as dst:
        src.backup(dst)
        assert dst.execute("PRAGMA quick_check").fetchall() == [("ok",)]
PY
```

Finish copying separately mounted archives while stopped. Once all copies are complete, start the new container:

```bash
docker compose up -d --no-build --force-recreate --no-deps akealens
docker compose ps
docker compose logs --tail 50 akealens
```

The stopped copy includes SQLite sidecars, settings, archive, buffer, pending clips and quarantine. Verify login, archive and pending entries before enabling normal use. Complete the [camera acceptance checks](docs/VALIDATION.md).

## Rollback

**Never open the 1.0.0 recording tree with RC1.** Despite the shared database schema, RC1 can reject a motion journal with a collision slot, quarantine it and discard buffered video. Leave the entire newer tree intact, including pending files, hidden archive markers and journals. Use a separate working copy of the stopped RC1 snapshot and its own keys and archives. Keep access restricted while reconciling newer footage and deletions.

Stop the candidate. Retain its image under a fresh tag and copy the **complete post-upgrade** data, external archives and configuration to a new protected location before changing anything. Preserve recordings made since the snapshot. Retain both snapshots and image tags.

```bash
docker compose stop --timeout 60 akealens
docker tag akealens:local "akealens:after-$stamp"
post=$(mktemp -d "$BACKUP_ROOT/akealens-after-$stamp-XXXXXX")
cp -a "$data" "$post/data"
docker tag "$(cat "$backup/rollback-tag")" akealens:local
```

For a rollback to RC1, use the matching stopped pre-upgrade snapshot even when the schema number is unchanged. Releases before Beta 12 cannot interpret the new recording policy, active recording journals and deletion identities reliably. Copy the snapshot into a **new** working directory. Point the production Compose mounts at those working copies, restore matching environment files and keys, and recreate the single service with the tagged old image. Keep the original post-upgrade tree intact. Reconcile newer recordings separately before retiring either copy. Check pending camera deletions before rollback.

**Privacy on rollback:** verify previously deleted clips with a regular account after reindexing, including direct media access, previews and exports. An older snapshot can predate a deletion. Earlier images can lose deletion state on file-level restores. Keep access restricted until the archive is reconciled. Shared-host configuration also needs the matching version, proxy files and secrets. Close WAN forwards before reverting the application or proxies.

Database migrations run at startup. Existing timeline indexes are reused. No manual reindexing is required. Recording Integrity keeps an explicit database choice and otherwise starts disabled. Check **Diagnostics → Diagnostic settings** before relying on verification after an update.

## Managed TURN upgrades

If you want to adopt the current allocation limits on a managed TURN installation, first save the active configuration. Use the updated `prepare-turn.py` and matching `source/` in the active deployment directory. Run `python3 prepare-turn.py --upgrade-limits` there. The script finds `turn-private/` relative to its own file, so running a separate checkout's script would target that checkout. Skip this step for deliberately chosen old limits. If the file changed, recreate the TURN container during maintenance. See [TURN maintenance](TURN-SETUP.md#updating-the-allocation-limit) for custom settings and rollback.
