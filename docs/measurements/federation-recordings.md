# Federated recording changes

These checks exercise the source archive through the authenticated Federation API. They use only generated footage and disposable identities. No real camera is required.

## Local regression checks

From an isolated Linux checkout with the [test dependencies](../../CONTRIBUTING.md), run

```sh
PYTHONPATH=tests:source python -m unittest test_federation_recordings test_federation_sites test_file_view test_recording_deletion test_nas test_backup
```

The cases in `test_federation_recordings.py` pair two separate Flask apps over pinned loopback TLS. The fixtures intercept only the connection to a reserved test endpoint. They exercise

* all source and receiver combinations for both methods with an administrator and a regular viewer
* role creation, duplication, explicit removal, reset, stale forms, transactional rollback and pairing changes
* loss of the controller session or role during the TLS handshake, loss of source grants between the pending-file check and the database write, direct signed calls, copied URLs and replayed tokens
* pending files, episode boundaries, changed paths, fingerprints and sidecars, ambiguous NAS ownership, protection of hidden footage, source-only recovery and mixed-site file operations
* old inventory responses, a timeout before receipt, lost and inconsistent replies, status reconciliation, duplicate confirmation and replacement media at the original path.

An additional isolated two-process check below exercises the full HTTP login, pairing, role, archive and file routes. Both processes create an independent database, camera, account, secrets and archive in a new temporary directory. Camera IDs deliberately collide. The source serves only the signed Federation route on its peer-facing TLS port. Each operator signs in on a separate loopback HTTP server. The recorder is absent and both synthetic cameras are disabled. This check measures neither capture capacity nor a live network share.

## Two-host check

On each lab host use a private, disposable development container for the same tested commit. Mount the matching `tests/federation_lab.py` read-only at `/lab/federation_lab.py`. Give each process its own empty private directory at `/private` and temporary storage. Leave all existing data volumes and host account files disconnected. Use a dedicated private network, restrict TCP 28443 on the source to the controller and use the same port inside and outside the container. Never publish the test image or expose this test to the Internet.

On the source run

```sh
PYTHONPATH=/app python -u /lab/federation_lab.py source /private/pair.json --port 28443
```

When the source reports readiness, securely copy only the one-time manifest to the controller's empty private directory with mode 0600. The manifest contains a short-lived pairing code and the test certificate fingerprint. Keep it out of logs, issues and command arguments. Within four minutes, on the controller run

```sh
PYTHONPATH=/app python -u /lab/federation_lab.py controller /private/pair.json --source-ip "$SOURCE_PRIVATE_IPV4"
```

Require successful exits on **both** hosts. Destroy the disposable containers and their private test directories afterwards, including the manifests. A failed run must use fresh identities and empty directories before trying again.

The source generates three 3-second H.264/AAC recordings and the controller generates one. Each clip is 320 × 240 at 20 frames per second with a synthetic audio tone. The controller verifies that administrator access starts without either deletion method, enables both in the role editor, decodes both tracks, hides a clip and checks the old media link. It confirms permanent deletion of a different clip and repeats the confirmations. The source restores the first clip and the controller compares its bytes. A mixed selection removes the local clip and the third source clip. Finally the source removes both deletion methods while retaining playback. Source-side checks cover visible index rows, surviving footage, sidecar cleanup and deletion markers.

## Authority and outcome boundaries

The source owns the archive lock, checks the pairing, camera, granting account and authorized method at commit and uses the local recording lifecycle. The controller checks the initiating login and effective access again immediately before transmitting the command on the authenticated TLS connection. A revocation cannot recall an already authorized command in transit. Neither site requires a reverse network connection.

Both instances remember single-use approvals in bounded memory for up to ten minutes. The controller always requests status on a duplicate command. Replacing or restarting either process invalidates outstanding approvals. Expired, evicted and unconfirmed results require checking the source archive before considering a new operation. A missing confirmation never proves removal. The file view stops processing a selection on an uncertain result. Local restoration after hiding is subject to the source's normal retention rules.
