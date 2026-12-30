# Backup and restore

[1.1.0 development guides](README.md) · [Independent restore rehearsal](../UPDATE.md#independent-restore-check) · [Rollback after an upgrade](../UPDATE.md#rollback)

**The backup you download contains configuration and credentials. It excludes video.** To recover a lost recorder, protect both the configuration and the media. A file saved only on the recorder can disappear with it.

- [Save the settings now](#download-a-backup) or [schedule a copy to a network share](#schedule-backups-on-smb).
- [Restore a configuration](#restore-on-a-replacement-or-existing-host) on an isolated copy first.
- For a software rollback, use a [complete stopped snapshot](../UPDATE.md#before-changing-the-running-service) from before the change.

| What you need to recover | What to protect |
| --- | --- |
| Configuration, accounts and keys | Download a configuration backup or schedule one on SMB. Test it in isolation. |
| Local recordings and work still being processed | Keep a full stopped copy of the data volume and any separate archive mount. |
| Remote media | Protect the actual NAS objects separately. Retain the matching local catalog and receipts. |
| Complete deployment | Also keep the matching image, Compose files, environment, proxy, certificates, secrets and storage settings. |

Use **Settings → Backup & Restore** as a local administrator. You can download a configuration snapshot while Akealens records. Restoration stops recording and requires two application restarts. Plan a maintenance window and keep a separate copy of the recordings.

> **Protect the backup like the installation itself.** It includes user accounts, password hashes, camera and network storage credentials, and the keys needed to use them. Prefer HTTPS with a trusted certificate for the web interface, including on a VPN. Anyone who can read an unencrypted backup may gain access to cameras, recordings and network storage. Protect both the destination and the data mount.

Snapshots include role policies, encrypted credential profiles, their assignments, manual camera state and personal diagnostics preferences. Verify those on an isolated restore. Check restricted archives with a regular account and ensure disabled cameras stay idle. For rollback, keep a stopped copy with its matching image and keys. Older releases such as Beta 15 cannot open a schema 27 database.

## Compatible configuration backups

1.0.0 and the current 1.1.0 development tree accept configuration backups with database schemas **25 through 27**. Beta 15 (schema 25) is the earliest supported source. Matching schema numbers alone do not establish that a development backup can be used to downgrade. Keep the original 1.0.0 snapshot and use it for rollback. Verify the schema in the restore preview. A stopped copy of the data mount is a separate recovery method and cannot be uploaded as a configuration backup.

For older backups, prefer a fresh 1.0.0 setup. Retain the original backup, keys, deployment files and independent media snapshots. If you need to recover older settings, try the [Beta 15 restore procedure](https://github.com/akea-dev/akealens/blob/v1.0.0-beta.15/docs/BACKUPS.md) on an isolated copy with no route to production cameras, sites or storage. Recovery of older versions is not guaranteed. Only proceed after verifying the accounts, camera assignments, access restrictions and credentials. Create a new configuration backup in Beta 15 and rehearse its restore into a separate 1.0.0 installation. Never edit the schema number or modify the original backup.

## Download a backup

Your administrator password authorizes the download. A separate backup password protects the saved file. Keep both available outside this installation.

1. Confirm your identity with your current administrator password for each download. Five failed attempts within a minute temporarily block downloads for your account. Scheduled backups and restore do not use this confirmation.
2. To encrypt the file, enter a separate backup password twice. We recommend **at least 12 characters**. A matching nonempty password is accepted even when weak. Spaces count. Use the visibility toggle to check what you entered. Keep the exact password in a separate password manager.
3. To make an unencrypted backup, leave both encryption fields empty and confirm the warning. You can go back without creating the file. A mismatch, one empty field or an encryption failure stops the operation.
4. Download the timestamped `akealens-backup-YYYY-MM-DD_HH-MM-SS.akeabackup` file. Check that the browser saved it, copy it off the Pi and test it on an isolated installation.

The manual password is used for this download only. A forgotten backup password cannot be recovered from the file. Changing a scheduled password affects future backups only. Keep the old password until the last backup made with it has expired.

## Schedule backups on SMB

Scheduling starts disabled. Use an SMB account limited to a dedicated backup folder. Create the folder on the share before testing. The account needs permission to write, read, rename and remove files. [SMB requirements](SMB.md) apply. The server makes outbound SMB connections. No extra public port is required.

1. Enter the server, share, folder, username and SMB password. To reuse a configured video storage connection, choose that option and enter a different, nonempty folder. This copies its connection settings. Later changes to the video storage credentials require updating the backup settings as well.
2. Keep SMB transport encryption enabled where supported. It protects traffic to the share. The optional backup password separately protects the file on disk. Use different passwords for the file and for SMB.
3. **Test connection** writes, renames, reads and removes a temporary test file. Select daily or weekly runs, the weekday for weekly runs, and local time in the displayed site time zone. Defaults are daily at 03:00 and **14 successful backups**, adjustable from 1 to 365.
4. Enter and confirm a backup password or explicitly confirm an unencrypted schedule. Save and enable the schedule. **Run backup now** tests the complete process without waiting for the next scheduled run. Check the last success, next run, encryption state and any failure on the backup page. Failures are also visible in System Health.

On an encrypted schedule, blank backup password fields retain the saved password. To remove encryption explicitly choose **Disable encryption** and confirm the warning. With an unchanged destination, blank SMB credentials keep the saved login. Pause the schedule to stop new runs.

A single worker checks for a due local time about every 30 seconds. After downtime it catches up the most recent missed slot. Repeated local hours share one slot. The worker keeps one pending file in `/data/.backup-outgoing` and retries failed uploads with delays from one minute up to 30 minutes. Restarting can reuse the pending filename and bytes. Creating another backup or changing the schedule during a job can return a busy message.

The worker verifies the uploaded bytes before publishing the final `akealens-auto-….akeabackup` name. Only after success can it prune previously published automatic backups registered locally for this destination. It verifies the recorded checksum before removing a file. A different destination or restored installation starts a new retention list. Older files there can require manual cleanup. Manual downloads and other files are outside that list.

## Restore on a replacement or existing host

**Before you start**, make sure you know an administrator login from the time of the backup and can access any backup password. Keep the original recorder offline during a replacement. For a rehearsal, isolate the copy from real cameras, other sites and production shares throughout.

1. Keep the source backup unchanged. Use a trusted file. For an existing host, also keep a [stopped snapshot](../UPDATE.md#independent-restore-check) and preserve the current image and deployment files. For a replacement host, follow [installation](INSTALLATION.md) through the initial administrator login. Use the bootstrap credentials or `create-admin` and remove bootstrap variables as usual. No anonymous restore endpoint is available. You can restore before adding cameras.
2. Restore the deployment configuration separately, including time zone, mounts, proxy, certificates and any environment defaults. Use the same archive path **inside the container**. If the destination supplies `SECRET_KEY` and `ENCRYPTION_KEY`, both must match the backup. With generated installation keys the application installs the recovered keys itself. Leave free disk space for the upload, unpacked files, staging and the rollback copy above the storage reserve.
3. Choose **Restore backup**. Select the file and enter its original backup password only if prompted. **Validate backup** checks it before changing the installation. Review the date, version, schema and camera and account counts. Cancel if anything is unexpected. A preview expires after an hour.
4. Confirm **Restore and restart**. The recorder drains and the application restarts before replacing the database. If the recorder or an active SMB transfer cannot stop within the shutdown budget, the restore is canceled. A rollback snapshot is retained in a private `/data/.restore-rollback-…` directory before changes are applied. If startup fails or is interrupted before the review server is ready, Akealens uses its transaction marker to restore the previous state on startup. Keep that directory and any `.restore-transaction` marker intact. Inspect container logs if the previous installation returns.
5. Sign in with an administrator account **from the backup**. Restored sessions are invalid. Recording, automatic cleanup, SMB work and scheduled backups stay paused even after another restart. Check the administrator list and every account changed, removed or disabled since the snapshot. Restore can bring back an earlier password, active status or administrator role. Restrict access to the review server until you have corrected these accounts. Inspect cameras, permissions, mounts, quota, free-space reserve and retention. Adjust settings before resuming. Protect newer media with a separate copy. A restored retention policy can remove files once you confirm.
6. Confirm and resume recording. After restart, check camera status, new clips and older local and SMB playback. Verify restrictions with a regular account, including hidden clips. Re-pair federated sites and reauthorize Home Assistant. Review the backup destination and enable the schedule again. Re-enter the password for encrypted scheduling.

For a test restore, use a separate copy of the archive at the same path, including all hidden files, receipt files and timeline sidecars. Verify login, retention, credentials and playback before relying on the backup. Only remove old rollback directories after verification and after confirming no transaction references them. They contain the earlier installation's secrets and require the same protection as the data directory.

### How to check the result

- **Before resuming**, inspect the restored users, camera assignments, retention and disabled cameras. Check any change that could give an old account access or delete newer recordings.
- **After resuming on the intended host**, trigger a test recording. Play that clip and one from before the restore. Test an account with restricted access. Confirm the next scheduled backup completes and is readable.
- **If something is missing**, preserve the backup, rollback directory, media and installation keys. Check the mount paths and [SMB receipts and queue](SMB.md#recovery-and-limitations) before repeating the restore.

## Coverage and limitations

- The file includes an online SQLite snapshot of `tapo.db`, users and permissions, preferences, cameras, recording policies, storage configuration, saved application overrides, installation key material, and the disabled backup schedule with its SMB credentials. The manifest records relevant defaults. Destination environment defaults still apply where no override was saved. The scheduled backup password stays encrypted in the running installation's vault and is omitted from the exported schedule.
- Role permissions are checked before import. When restoring over an existing installation, matching non-administrator accounts keep the more restrictive camera rights from both snapshots. This can create a custom role. For a Beta 15 import, verify which accounts can hide recordings and ensure permanent deletion requires an explicit grant for non-administrators. Check default and individual credentials separately for local access and talkback. In 1.1.0 verify earlier playback-only or partial PTZ grants with a regular account. Review roles before reconnecting sites. A restored configuration does not restore trust in a manager or remote deletion permissions. Check [pairing recovery](FEDERATION.md#operations-and-recovery).
- Upgraded installations can still have the original per-user retention table (`user_settings`). The backup preserves it. The export omits four retired tables from earlier development versions (`storage_configs`, `storage_sources`, `youtube_links` and `quota`) that can contain obsolete credentials. This cleanup applies only to the exported copy. The live database and local rollback copy retain their original data.
- For SMB recordings, the database preserves object references and the backup carries remote receipts and available timeline metadata. A fresh host needs the corresponding objects on the same share, folder and namespace. Existing catalog entries on a populated destination take precedence. Missing receipts can be recreated after review. Incompatible paths, conflicting camera assignments and pending camera deletions can block restoration. Verify the archive independently, especially if it is newer than the backup.
- No videos, pending or quarantined media, buffers, exports, rebuildable indexes, separate diagnostic databases, Docker images, Compose files or reverse proxy files are included. The application backup cannot recover lost video or recreate remote objects. Use a complete stopped snapshot for deployment rollback, pending clips and a point-in-time copy of the full installation.
- The version 1 file starts with `AKEABK1` and a one-byte encryption indicator. The payload is a DEFLATE-compressed ZIP with a versioned manifest and SHA-256 file checksums. Encrypted files use Argon2id (32 MiB, three iterations, one lane, random 16-byte salt) and AES-256-GCM (random 12-byte nonce, authenticated header, 16-byte tag). Unencrypted checksums can detect corruption but cannot authenticate the sender or protect against deliberate modification.
- The file limit is 512 MiB with less than 2 GiB unpacked. Browser uploads use small chunks. Temporary snapshots and validation files can contain plaintext even for an encrypted download. Restrict access to the persistent data directory and its backups.
