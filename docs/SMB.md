# Local storage and SMB

[All guides](README.md) · [Recording estimates](RECORDING.md#continuous-recording) · [Archive access](ARCHIVE.md) · [Configuration backups](BACKUPS.md)

For 1.0.0 use the [tagged storage guide](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/SMB.md). This page describes the 1.1.0 development interface. On a [Managed Site](FEDERATION.md#retention-confirmation), check retention changes on the controller. The NAS, free-space reserve and quota remain local.

## Start with local storage

Use persistent local storage even when you plan to send every clip to a NAS. New installations keep 30 days by age with a 2 GiB reserve and no total archive quota. Quota and space pressure can shorten retention. Before adding a share, [review each mode](#retention) and allow enough local space to keep recording during an outage.

Keep configuration snapshots separate from video. Restrict access to the backup destination because a configuration file can contain credentials.

The default is local. There is no NAS poller, mount, extra container, privilege or video conversion in this mode. The optional destination is shared by all cameras. Camera permissions still control playback through Akealens. Anyone with direct access to the share bypasses those permissions.

## Setup

1. Back up the entire persistent data directory, any separate local video volume and matching encryption key together. Use an isolated trial installation first. Configure snapshots or another backup on the NAS.
2. Create a private share and an account limited to that location. Allow listing, creation, reading, renaming and deletion. Create any optional subfolder beforehand. Prefer SMB 3 encryption. Use a trusted private LAN and protect the admin UI with HTTPS.
3. Open **Storage → Settings → Network storage · SMB** from the main menu and choose a mode. Enter a private IPv4 address or a hostname resolving only to RFC1918 IPv4, the share name, optional folder (use / between components), user or DOMAIN\\user and password. Direct TCP 445 only. No DFS, public addresses, SMB1, NTLMv1 or guest access.
   The client negotiates the highest common dialect (2.0.2, 2.1, 3.0, 3.0.2 or 3.1.1) once per connection. SMB 3 encryption is used whenever negotiated. Authenticated encryption provides integrity without a separate signature. Otherwise signing is mandatory, but video is visible on the network. Use only a trusted LAN. Enable Require encryption to reject unencrypted sessions before file access. Existing targets retain their encryption setting. New targets can require encryption. No retry with older dialects on errors. Connection details reflect the last test or capacity session, not a packet trace. Leave both credential fields blank to keep them on the same destination. The app stores an encrypted credential pair with its existing key.
4. Test the connection. This creates a unique temporary file, renames, reads and deletes it. Saving repeats the test. Use a dedicated directory and keep the same server and share identity over its lifetime.
5. Confirm the impact of enabling storage, changing destination or mode, shortening remote retention or enabling early transfer or removal. Recheck the destination and days after editing. Disabling pauses pending work and preserves saved credentials. An older form cannot replace a newer policy.
6. Check **Storage** and **Diagnostics → System Health**. Review pending bytes, failures, last success, space reported by the share when available, and local reserve. Archive includes local videos waiting for their due date. The local overview counts physical files on the local disk.

## Retention

**Storage** opens the usage and transfer overview. **Storage → Settings** groups local age, the shared quota and free-space reserve. Review the estimate before applying local changes. The estimate can be incomplete while media are being indexed or when free space is unavailable. Reset here restores exactly these three limits including their installation defaults. General and Advanced no longer edit or reset storage limits. Old bookmarks for those controls open the selected field in Storage. The SMB form has its own save action. Save local days before choosing Archive. Updating either form can make a previous review stale.

| Mode | Local recording | NAS |
| --- | --- | --- |
| Disabled | Existing local policy for new clips | Previous jobs and remote deletion paused. Existing remote clips remain readable on demand. |
| Primary | Persistent staging until verified | Transfer after publication |
| Backup | Local policy by age, optional earlier release | Copy after publication, independent expiry |
| Archive | Move on local age or optional overflow | Retain to the total NAS age |

Rules also apply to previously indexed clips. Age uses the recording folder's calendar date. A 30-day local and 90-day network policy expires the NAS copy after 90 days from recording. It does not add another 90 days at transfer. A shorter backup lifetime can leave only the local copy. For Archive set positive local days below network days in the retention settings. Local 0 means unlimited by age in Backup. Changing a policy can immediately make existing recordings eligible for transfer or deletion.

The low-space option appears only for Backup and Archive. In Backup, **Remove local copies early when local space runs low** lets Akealens release local space after reading back the NAS copy and checking its size and SHA-256 digest. An expired backup cannot justify early removal. In Archive, **Move older recordings to NAS early when local space runs low** also starts the verified transfer before the local age limit. Both modes keep the configured NAS expiry date.

Overflow uses the local free-space reserve (minimum 1 GiB) or shared quota measured at the local inventory check. It targets 120% of the reserve and usage below 90% of quota. Oldest eligible clips go first within each job queue. The quota is a soft target. With overflow off, Backup and Archive retain originals to local age even under pressure. No unconfirmed original is evicted for space while NAS is active. If the NAS is full or offline, free space or restore connectivity promptly. The existing recorder reserve guard can pause recording on a full local volume. Keep headroom on both the recorder data and local archive volumes. Size for outages using measured aggregate recording bytes per hour times the expected offline hours, plus exports and reserve. No fixed staging partition or RAM-only mode is provided.

## Recovery and limitations

- The recorder still uses its normal RAM buffer, pending files and local finalization. SQLite, timeline indexes, coverage, sidecars and small `.nas` receipts stay local. Losing the local catalog or key requires recovery from backup. The share alone is not an install restore. No automatic migration between targets. A destination with jobs cannot be reassigned. Disabling keeps existing tracked files and credentials and suspends remote cleanup, including outstanding permanent deletes. Re-enable the same destination to resume.
- Newly published and existing validated recordings are discovered through the existing timeline sweep. Discovery is gradual. Invalid or unindexed media stays local. A local journal stores one row per tracked file. One worker writes a private .part, reads it back to verify size and SHA-256, then renames it without replacing any final object. After interruption, retries reconcile the same object. The transfer adds network reads and encryption CPU. There is no video re-encoding. No NAS scan is needed.
- Playback prefers local files. Remote ranges use at most two concurrent readers including exports. Offline or busy reads can return 503. Cached timeline and integrity information describes prior validation, not a live check of remote availability. Uncached thumbnail generation is local only. Time-range export stages remote originals locally and checks the digest. Provide space for both inputs and output. Manual permanent deletion and camera removal enqueue remote removal, which may complete later. Logical deletion still follows the existing permissions.
- Network operations run in short-lived child processes with credentials supplied over a pipe. Transfers and reads have a 15-minute wall-clock limit per operation. Slow clients may need to reconnect. Keep clips reasonably small. Failed jobs use increasing retry intervals up to 30 minutes. Fix permissions or capacity and save the configuration to retry sooner. Restore the same share after an outage. Do not edit remote files or receipts manually.
- A busy timeline index can delay expiry. Leave the original destination enabled for the retry. After an interruption, check the failed-job count and create a fresh [configuration backup](BACKUPS.md) once the queue drains.
- When a backup expires while its local original is still required, Akealens checks the local file identity and reads the file once to compare its SHA-256 digest with the verified upload. A restored receipt alone cannot prove that the local recording survived. If the original is missing or changed, or a receipt conflicts, the job fails and the NAS copy stays in place. Restore the original medium and retry while the local retention period still applies. Recordings already moved to the NAS follow their NAS expiry date.
- RC1 could lose an expired clip’s receipt before retiring its job. With no remaining local files, Akealens checks the job identity and verifies that the exact object and partial upload are both absent from the accessible SMB day directory. This check cannot delete remote files. An already expired backup has a separate database record of successful remote deletion.
- If an object still exists, the directory is unavailable or the local evidence conflicts, the job stays pending and a configuration backup can still fail. Check the original share and permissions first. If the problem persists, preserve the stopped data, keys and NAS snapshot. Restore a matching known-good set on an isolated installation, check the affected recordings and reconcile newer media before resuming. Do not clear the job or invent a replacement receipt.
- Before downgrading, restore a consistent pre-upgrade backup into separate storage. Versions predating SMB support cannot read remote receipts. Preserve newer recordings separately.

## Checks

Run `python -m unittest discover -s tests` with the [test dependencies](../CONTRIBUTING.md#run-tests). On Linux, run `bash tests/image/nas_matrix.sh` for all five dialects, highest common negotiation and SMB1 rejection, or `bash tests/image/nas_smoke.sh` for the mixed server with Docker, FFmpeg and the application Python environment. It creates a temporary internal Docker network without host ports or data mounts. It exercises actual signed or encrypted Samba I/O, duplicate publication, playback, staging and deletion.

Before unattended use, test the target appliance with a non-production share. Check a recording during disconnect and recovery, full disk and wrong credentials, reboot midway through transfer, simultaneous playback and export, and oldest-first pressure relief. Measure recorder continuity, queue drain, CPU, RAM and write load over a full day on the intended Pi. Container CI and synthetic recordings do not measure these properties.

## Recovery checks in 1.1

A connection refusal pauses transfers for 30 seconds. Each failed upload also has a bounded exponential retry. Authentication and configuration errors remain separate. Pending remote deletions belong to the original installation. Resume SMB there to finish cleanup.

Configuration backups exclude videos. Restore the original media, modification times and sidecars separately. For an imported backup copy with a new inode, Akealens checks the complete local SHA-256 digest against the journal and reconciles the full SMB object before rebinding the receipt. Leave local media in place on failure. Allow the normal index scan to validate it before switching to Primary.
