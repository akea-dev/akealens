# Federation over a private network

[All guides](README.md) · [Network checklist](#network-checklist) · [Pair two installations](#pair-two-installations) · [Troubleshooting and recovery](#operations-and-recovery)

**View two locations in one browser while each keeps recording locally.** For example, sign in at home (**Site A**, the controller) and select a camera at your workshop (**Site B**, the camera site). When the private link goes down, the workshop recorder can still save video. Remote viewing depends on the link. For a phone away from home with just one recorder, see [remote browser access](../TURN-SETUP.md).

Run the same Akealens version at both sites. A requests the selected camera by site and camera number, so both sites can have a Camera 1. The browser only needs to reach A. For viewing, A needs no camera address, camera password or storage credentials from B. Each site keeps its own accounts, recordings and storage. Pairing does not back up the archive. Removing a pairing leaves recordings in place.

Open the [editable network diagram](diagrams/federation.drawio) in diagrams.net. Its three pages show the network paths, the live and talkback sequence, and a two-Raspberry-Pi test plan.

## Choose a pairing mode

This guide covers **1.1.0 development builds**. For existing 1.0.0 installations, follow the [published pairing and permissions guide](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/FEDERATION.md). Older shares keep their individual limits. Updating the software never turns an existing share into a Managed Site.

| Mode chosen on B | Access from A | What stays on B |
| --- | --- | --- |
| Live View Only | Selected live feeds with sound. Optional talkback and PTZ. | Archive, camera administration and all defaults |
| Live View & Recordings | Same live options plus playback, downloads and available exports | Deletion, camera administration and all defaults |
| Managed Site | Administration of every current and future camera. Viewer access follows A's roles. Remote deletion needs explicit grants on A. | Recording, storage, site credentials, local access and recovery |

For the workshop example, choose **Live View Only** to check the gate, or **Live View & Recordings** to review last night’s visitors. Both let you keep administration at the workshop. Check the default **User** role on A before sharing. Members can receive the shared live and archive rights automatically. For Managed Site, first review [which defaults apply](#managed-recording-defaults) and [how to confirm shorter retention](#retention-confirmation). Each camera site can have one manager.

Each role operates within the source site's grants. Archive playback alone never authorizes hiding or deleting recordings. Manually disabling a source camera ends live access and controls while preserving authorized archive access. Recheck grants on both sides after upgrades. Revoking an active WebRTC session can cause other viewers to reconnect when the shared gateway restarts.

## Managed recording defaults

**Skip to [network setup](#network-checklist) if you only share video or recordings.**

After a confirmed Managed Site handover, the manager (A) supplies the defaults below. Live View Only and Live View & Recordings leave all defaults local. Two circular arrows beside a setting identify a centrally managed default. They can still appear during an outage. Check **Effective settings** to verify what B has actually applied. The symbol appears once per setting at A, regardless of the number of managed sites. At B, the manager's name appears above the relevant controls. Centrally owned fields remain read-only until B releases the handover.

| Source | Settings |
| --- | --- |
| A | Recording policy, pre-roll, post-roll, motion-state timeout, ONVIF state synchronisation, clip rotation interval, native audio preference, recorder diagnostics and local retention days |
| B | Credentials, storage destinations, NAS policy, quota, disk reserve, RAM buffer, segment length, live gateway, time zone, network, export limits, local diagnostics and recovery |

Open **Settings → Integrations → Federation** at A and expand **Effective settings** under B. The first value is B's last confirmed value. An arrow shows the requested change. Open a camera for its effective values and any explicit exceptions. Global continuous recording suspends individual event policies and timings while preserving them for later use. An explicit audio preference still applies.

If A increases pre-roll from 5 to 10 seconds, an inheriting camera uses 10 seconds for future events. A camera with an explicit 15-second value keeps it. Allow time to accumulate the longer buffer. The warm-up estimate describes the requested interval and cannot guarantee that a camera delivered every frame. An active event keeps its original motion policy through post-roll. Existing recorder rules govern rotation and any worker restart needed for a changed audio format. Synchronisation itself never opens a camera connection.

B checks each request against its active manager, local constraints and the latest accepted revision for this pairing. It can reject an incompatible rotation interval while accepting unrelated changes. Adjust the interval to a multiple of B's segment length covering at least five segments. A retries after settings changes, inventory refresh and periodically while the service runs. An outage, delayed response or restart leaves B operating with its last saved configuration. Releasing the handover also keeps those values in place. Current per-camera exceptions remain intact.

For a rejected clip length, **Effective settings** shows B's segment length and an example that fits both sites. Check any additional managed sites before changing the shared value. A retention rejection or a review of shorter retention shows B's free-space reserve, archive quota and, when applicable, NAS archive days. These limits remain editable only at B. Older versions may return only the rejection reason.

### Retention confirmation

Review each managed site separately. A shorter retention period, including switching from unlimited retention to a positive limit, waits for **Review shorter retention** at A. Check B's current and proposed days, local disk use and estimated eligible recordings. Active NAS transfers can delay release of local space. Archive-mode NAS retention must exceed a positive local age. B rejects a retention extension when the local disk is at or below its reserve.

Confirm the removal warning explicitly on A. The review expires after five minutes. B rechecks the camera scope, cleanup estimate and local storage policy before accepting it. A changed estimate requires a fresh review. Approval updates the policy only. The normal retention process handles cleanup. Pending work and videos are never transferred as part of this exchange.

## Network checklist

Provide private routing, for example through a VPN managed by the operator. Check reachability from the controller container, including any Docker subnet overlaps. Synchronize the clocks on both hosts. Assign each installation its own local IANA time zone using `TZ`, for example `Europe/Paris` and `Asia/Tokyo`.

| Source | Destination | Required for |
| --- | --- | --- |
| Site A controller | Site B private IPv4, TCP 443 or configured HTTPS port | Discovery, authentication, signaling, PTZ, calendar, timeline, previews, MP4 playback, exports and receive-only HLS |
| Site A gateway | Site B private IPv4, UDP 8555 with return traffic | Direct WebRTC live audio/video and talkback |
| Browser | Site A only | Existing [LAN live streaming](LIVE-STREAMING.md) or [external access](../TURN-SETUP.md) |

For the full [PTZ controls](PTZ.md#grants), both sites need the new protocol features. On limited shares review the camera's PTZ checkboxes at both sites. On a Managed Site, review A's roles. Management includes Control. Clearing Control turns off both. A viewer with Management at one site and Control at the other gets Control. Red cells preserve earlier per-camera grants. Review them with **?** before selecting a new level or **×** for Off and saving.

There is no inter-site TURN server. Site B needs no public DNS record or inbound Internet port. Restrict the two private paths to the controller's VPN source. The address entered in Site A must match Site B’s advertised `GO2RTC_LAN_IP`. When the single-file template sets only `LAN_IP`, Akealens uses that value for both. The published UDP port must be reachable at the same address. Configure the VPN to route that address. HTTPS success alone cannot test the UDP path. Leave go2rtc administration and RTSP on loopback. Camera listeners and camera callback port 8081 stay local.

Use HTTPS for both admin interfaces and for the browser microphone. The receiving site must recognize the connection as HTTPS. A plain HTTP LAN installation needs an HTTPS endpoint, for example a [private Traefik router](TRAEFIK.md). Configure `TRUSTED_PROXY_IP` and `TRUSTED_PROXY_HOPS` for the actual proxy. Forward `POST /api/federation/v1` unchanged, including the Authorization header, original scheme and request length. Avoid browser login redirects, response buffering and body logging on that path. Do not expose backend port 8080.

## Pair two installations

On B, open **Cameras → Camera features → Check ONVIF PTZ without moving** if you want to share pan and tilt controls and the camera has no current PTZ check. Configure the [talkback password](LIVE-STREAMING.md#speak-through-the-camera) on B before offering the microphone.

Use the **?** next to a connection field to check the address, certificate or port requirements. The **?** next to **Camera permissions** explains which actions depend on other grants and how the two sites limit access. Opening help keeps the current entries and does not contact the remote site.

1. Sign in as administrator in Site B and open **Settings → Integrations → Federation**. Existing links to `/settings/federation` still work. Save a local site name once. Expand **Share local cameras**. Choose **Live View Only** or **Live View & Recordings** and select cameras. Talkback and PTZ start off. A successful PTZ check makes the PTZ choice available. These modes never delegate deletion or site administration. For central administration select **Managed Site** instead. It covers all existing and future cameras, even on a new installation with no cameras. Generate a pairing code. Send it and the displayed site ID securely to the Site A administrator. Each code is single-use, valid for five minutes. Generating a new code replaces the previous one.
2. In Site A open **Settings → Integrations → Federation**. Save Site A's own name. Expand **Add remote site**, enter Site B's private IPv4 address, the HTTPS hostname used by its certificate or proxy and the code. The hostname is used for TLS and the HTTP Host header. The socket always connects to the supplied IP. Leaving the hostname blank requires an IP certificate or a verified pin. Only RFC 1918 addresses and ports 443 or 1024–65535 are accepted.
3. By default the controller checks the certificate chain and hostname using its system trust store. With a self-signed or private certificate, enter the SHA-256 fingerprint of the actual server leaf certificate under **Advanced settings**. Obtain it independently from the server administrator, for example using `openssl x509 -in server.crt -noout -fingerprint -sha256` on the server's certificate file. An explicit pin replaces chain and host validation with an exact certificate match. Akealens verifies it before sending sensitive data. A mismatched pin blocks the connection.
4. Select **Verify site**. Compare the site ID with the value displayed in Site B, check the name, mode, scope and endpoint. For Managed Site, refresh the Federation page on B, verify the pending manager name and ID independently, then approve on B. Finally confirm on A in the same signed-in browser. Converting a share requires a fresh managed pairing and approval. To release a manager on B, confirm revocation with the local administrator password. Disconnecting A alone cannot release B during an outage. Both sites retain a protected pairing credential. The API uses signed requests with a timestamp, a fresh nonce and a short replay cache. It does not use browser cookies to authorize a peer.
5. Review the discovered cameras. Site A administrators receive all shared viewing and PTZ rights. For new cameras, the default User role receives shared Live, Talkback, PTZ Control and Archive rights within Site B's grants. Older camera defaults remain unchanged. Use **Security → Roles** on Site A to restrict User or assign selected rights to custom roles. Review who has the User role before sharing sensitive cameras. For [changes to recordings](#changing-recordings-at-the-source), check the mode on B and explicit deletion rights on A.

Site B sets the maximum available rights. Older custom grants stay in their original editor. New shares keep the mode agreed during pairing. Select all cameras, a site, a camera or a single function. Expand **Advanced settings** on an existing connection to see the site ID and technical details. Site A keeps ordinary role settings by site and camera ID during outages and when pairing again with the same identity. A rebuilt site with a different identity counts as a new site.

### Confirming an interrupted pairing

With two current installations, Site B keeps any previous share active until A has saved the new protected credential and sent a signed confirmation. Until then, B keeps the proposed access in memory for the lifetime of the original five-minute code. The new credential cannot open camera data before confirmation. A and B cannot make each other managers at the same time.

If the first reply is lost before A can save the credential, generate a new code and repeat the review. If A shows **Confirmation pending**, use **Retry confirmation** on A. This repeats only the signed confirmation. B might already have accepted it, in which case it checks the same active key without replacing rights. A restart of A preserves the pending draft. A refresh or website visit never confirms it automatically. If the code expired or B restarted before accepting, check B's current shares and discard the draft on A before restarting the review. Discarding the draft cannot revoke an already accepted grant on B. Release an unwanted manager there with administrator reauthentication.

Older peers retain their existing pairing behaviour for supported sharing features. Managed pairing requires a peer that supports the confirmation step.

## Access and playback

**Check the pairing with a regular viewer account.** In **Live & Archive**, choose the Site B camera group. Check that only the intended cameras and controls appear. If you shared recordings, play a known clip and seek through it. If you shared talkback, confirm the sound with someone at B. A successful site refresh alone verifies none of these media paths.

The source groups person and motion detections independently across playable files using the same [recorded mode and 30-second rule](ARCHIVE.md#recordings-and-detections-in-activity) as the local timeline. A newer controller can group individual detections from older sources. It cannot split motion markers already combined under the older 35-second rule. Update both sites to see person detections on new **All motion** recordings. Earlier event clips remain visible as recordings.

- Live access includes incoming audio. PTZ and microphone access each require live access plus their own grant. The camera must support the requested control. Set up the talkback secret on Site B first, either locally or through the managed camera editor. Microphone permission is requested at the browser's Site A origin.
- **Archive** includes playback, file downloads and export of a selected time range. An old playback-only share or role remains restricted until its administrator reviews the camera and selects **Upgrade to Archive**. An older peer can still limit the available actions. Disabling clip creation at Site B leaves playback and individual downloads available on current peers. A job belongs to the initiating viewer session and pairing. Site B enforces its own duration, temporary storage and cleanup limits. The controller and source recheck access for job status and result downloads.
- Live media starts on demand. HLS is receive-only. The calendar and export selection use the recording site's local day. Site B reads local disk or [SMB](SMB.md) footage, with previews and HTTP range requests proxied through Site A.
- The receiving site rechecks its grant on each operation. The controller checks the signed-in user's session and permissions. Removing a grant blocks subsequent requests using a previously copied URL. In-flight streams recheck authorization. Revoking an active WebRTC session can restart the shared gateway and briefly interrupt other live viewers. Video already delivered to a browser cannot be recalled.
- Limited shares leave camera administration local. A [Managed Site](#managing-cameras-on-another-site) also accepts administrative changes. In every mode, B records independently. Federation does not mirror the archive.

## Changing recordings at the source

1. Check the pairing mode. **Managed Site** supports both deletion methods. **Live View Only** and **Live View & Recordings** allow neither. For an older custom share, open **Settings → Integrations → Federation** at Site B. Select **Archive** and explicitly grant each method per camera. Save the share.
2. At Site A, refresh the site and open **Security → Roles**. Review the affected accounts. For User and custom roles, select or clear **Soft Delete** or **Hard Delete** per camera or use the column header for all eligible local and remote cameras. A dash means only some eligible cameras have that permission. Selecting a deletion method also selects **Archive** and preserves earlier playback-only limits. The Administrator role requires a separate choice per remote camera. General camera and site selectors and copying a role never grant remote deletion. Confirm with your administrator password.
3. In **Live & Archive** at Site A, select the remote camera and play an event. Use the recording action button and check the site, camera, time zone and affected parts. The timeline shows Site B's time. **Hide recording** keeps files under normal retention. Only an administrator signed in at Site B can see and restore hidden recordings there. **Delete permanently** requires explicit confirmation and cannot be undone.

Site B applies its own recording protections and metadata cleanup. For recordings on [SMB](SMB.md), confirmation covers the source operation and queuing the removal. The NAS copy can remain on disk until the destination is available again and the queued job finishes. Check the storage queue at Site B for completion.

Clear the method in A’s role to withdraw it from those users. For older custom shares, B can also revoke an individual method. A managed B can release its manager, which ends the entire handover. A temporary outage or removal of the source grant can leave a stored controller choice inactive. Review the role before granting access again. Upgrades and newly discovered cameras start without either method. The controller stores these choices with the pairing. Pairing again, including after a configuration restore, requires a fresh grant. With older peers, existing supported functions remain available and the controller omits remote File View and recording changes.

In **File View**, choose one remote camera or **All local and compatible remote cameras**. The default group stays local. Filters and confirmation times use Site A's time zone, so check the date when crossing a time zone boundary. Each search supports up to 10,000 indexed files per remote camera and 150,000 in total. Narrow the range on HTTP 413. If a visible site is unavailable, a combined search can return HTTP 503. Select a reachable camera or restore the connection. Review the count and time range per camera before confirming. A mixed selection offers only methods available for every recording.

If a response is lost, the controller can query the original operation's status without repeating it. Check completed, skipped, failed and unconfirmed counts. A remaining unconfirmed result stops further batches. Verify the source archive before taking any further action, particularly after a restart or a lost connection. Never assume a missing response means the recording survived.

## Operations and recovery

Use **Refresh** to check HTTPS, API v1, authentication and camera discovery. The panel shows last successful contact in UTC, response time, software version, time zone, free local storage, camera states and recording segment health. It does not certify the audio path. Check live video, HLS fallback, microphone with an actual listener, archive seek and export separately.

Under **Settings → Integrations**, switch between **Overview**, **Federation**, **Home Assistant** and **Remote Access & TURN** using the second row of tabs. Overview shows Federation, Home Assistant and TURN status. Select any status card to open its settings. Its **?** opens help without navigating. The [remote access tab](../TURN-SETUP.md) configures browser access separately. Opening Overview or Federation uses cached status only.

The last successful contact time comes from a validated inventory or an authenticated application request, including incoming requests on sharing sites. Times are UTC. Contacts older than five minutes are marked as historical. A failed inventory refresh can therefore show Offline alongside an older successful contact. The timestamp never extends camera access. These in-memory observations are lost on restart or re-pairing.

**Live & Archive** loads local cameras immediately. It updates remote choices in the background when opened, when returning to a tab and normally every 30 seconds while visible. Cached grants expire after 75 seconds. A failed inventory refresh hides the affected cameras and retries back off to five minutes. Use **Refresh** under **Settings → Integrations → Federation** to retry sooner. The controller supports up to 12 remote sites with up to 256 discovered cameras per site. API v1 rejects incompatible versions. Discovery never deletes recordings or scans the other site's disk.

The sharing site shows the administrator responsible for each connection and flags saved permissions that are unavailable due to account status, a disabled camera, missing talk credentials or disabled exports. Each user on the controller also needs permission there. When a pairing or camera changes while another administrator edits permissions, the stale form is rejected. Review the current values before submitting again.

- **403** — Check HTTPS proxy trust, certificate pin, clock synchronization, the sharing administrator's active role and both sets of grants. Signed requests allow up to 60 seconds of clock skew.
- **409** — Check API compatibility, camera state and media availability.
- **429** — Wait before retrying. Each remote site limits simultaneous media and control requests to protect recording capacity.
- **503** — Check VPN routing, HTTPS identity and gateway availability. If only direct live media fails, inspect UDP 8555 and the advertised edge IP.
- **Rotate or remove** — Revoke the incoming grant in Site B and remove the outgoing site in Site A. Each action only changes its own installation and works offline. Pair again with a fresh code for a new credential, endpoint or leaf fingerprint. A normal certificate renewal with a trusted chain and unchanged hostname needs no new pin when pinning is disabled.
- **Restore** — Configuration backups omit federation trust, including pending drafts. Revoke the old relationship at the surviving site before pairing again. For interrupted pairings, see [confirmation and recovery](#confirming-an-interrupted-pairing).

The [Federation API](API.md#federation-requests) uses an administrator-provided HTTPS endpoint. Automatic certificate provisioning, client certificate enrollment and VPN management are outside the application. Browser TURN credentials, camera authentication and site pairing credentials are separate.

## Validation

`tests/test_federation_recordings.py` and `tests/test_federation_actions_ui.py` cover both grants, mixed selections, lost responses and source-side recovery with disposable data. See the [two-process recording tests](measurements/federation-recordings.md).

`tests/test_federation_sites.py` runs two isolated Flask installations over loopback TLS with a temporary certificate. Tests cover scoped discovery, identity confirmation, replay rejection, revocation, range playback, previews, indexing and FFmpeg exports. Chromium exercises live HLS, archive playback, download and revocation with synthetic video and a simulated PTZ controller. To exercise the packaged HLS.js player in a source checkout, point `HLS_JS` at a local copy of the bundled script. A real camera speaker, VPN impairments, NAS availability and long recording runs require separate field verification. See [Validation](VALIDATION.md).

## Managing cameras on another site

A confirmed **Managed Site** lets an administrator on A use **Cameras** to switch
between sites. Choose the site at the top of **Add camera**, even when that
site is empty. An existing custom or limited share does not offer these controls.
Review roles at both sites before activation. The site and camera number together
identify the target. Changing the site opens a different form.

Provide a private IPv4 address reachable from B. B enforces its own address
policy, looks up named credential profiles locally, and runs the probes and
recorder. A has no need for a route to the camera. Remote administration requires
a private IPv4 literal for camera connection changes and device checks. Configure
other destinations locally. A receives profile names and opaque revisions from
B. Stored usernames and passwords stay on B.

With both sites updated, the confirmation dialog uses the administrator's
language on A for connection changes, detaching a Tapo profile and recording
changes. Check the site name before confirming. An older B can ignore the
language requested by A and return a warning in its own language. If an older
controller omits the language, B uses the delegating administrator's preference
for connection warnings. Cancelling leaves the camera unchanged.

### Choosing the login for a managed camera

In **Add a camera** or **Connection**, choose the local camera account for RTSP
and ONVIF and, independently, the optional TP-Link account for Tapo API access
and talkback. Each source has its own scope.

| Selection | Effect at the camera site (B) |
| --- | --- |
| Use the shared default | Follow B's default of this type, including later changes. Offered only if B has a default. |
| Profile | Follow the named profile on B, independently of B's default. |
| Individual credentials | Store a login exclusively for this camera. On an existing individual assignment, blank fields keep the corresponding saved values. A forwards newly typed values without saving them. |
| Copy from the manager (A) | Select an A profile, including one marked **Default**, and confirm sending that login to B. B encrypts its own independent copy for this camera. After saving, the selection reads **Individual credentials**. |
| No Tapo password | Remove the TP-Link login for this camera. The local video and event login is independent. |

Prefer a suitable profile already on B. Copy only to a trusted managed site.
An administrator of the receiving system controls its storage and keys.
Matching names or numbers never connect profiles. Changing or removing the
source profile on A does not change a copy. Repeat the explicit assignment
to rotate it. Neither site's profile list or defaults change.

Copying a login identical to the one already in use on B preserves the
camera's existing connection checks and PTZ configuration. If the local
camera login changes, review Home and presets after the connection test.
Changing only the Tapo password invalidates the previous Tapo account check
and leaves the video login and PTZ configuration intact.

Each copied login requires a separate checkbox. **Save** authorizes sending
the selected account over the signed HTTPS link. B first checks the active
management grant, camera, editor revision and private target address. The
manager rechecks the administrator, pairing and selected profile before sending.
A changed source or stale editor requires reopening the form. If B requests a
further review of recording impact or profile detachment, confirming submits
the assignment again. Cancelling that review preserves the previous assignment.
Older peers without the copy check offer only B's usual choices.

Run the connection test on B from **Overview**. In **Camera features**, select
**Read live values** with the intended account before applying device changes.
Both operations resolve the login on B, even if B has no shared default.
A newer check by another administrator invalidates the old form. A successful
HTTP response alone cannot confirm a device change. Check the verified result
or read the current values before retrying. During a Federation outage both
sites can still use their own stored logins for local capture and events.

### Activation and recovery

Use **Overview** to test, activate, deactivate or reactivate the camera. Check
the result at the selected site. Deactivating stops capture while keeping the
archive accessible to authorised viewers. Disconnecting a site removes central
access. Permanent removal additionally requires the controller administrator's
explicit permanent deletion permission for this camera and pairing. The preview
identifies the site, camera, all its recordings and the number of users losing
their last local camera. Review the consequences and confirm. A changed selection
or a newly archived recording invalidates that preview.

When you confirm an address, local account or stream change for an active
camera, B saves the change and checks the connection. If the check fails,
**Overview** shows that recording is paused. Correct the connection details
or run the camera test again to resume recording. Renaming the camera alone
leaves the stream running. Manually disabled cameras stay disabled.

Changes use the camera site's connection and recording revisions. B reserves
each write before acting and retains a result record without submitted fields.
A asks for the result after a lost response without repeating the save or
camera test. Older versions of B can acknowledge a connection change without
reporting whether a check ran. Check **Overview** to verify recording.
If the site stays offline, reopen **Cameras** in the same session and use
**Refresh** on the pending result within 30 minutes. Closing the notice only
dismisses it. Check the actual state before
submitting a new change. For **Apply to camera**, Refresh checks the recorded
verification outcome without sending another device command. If the first
status check confirms the change, Site A shows the confirmation and asks you
to **Read live values** to reopen the editor. Older sites may report completion
without a verification result. In that case the change remains uncertain.
An unverified result requires a fresh read. Other device requests can still
have an uncertain outcome. Read back settings or check restart recovery before
any further action.

### Local and remote controls

| Area | Managed Site behaviour |
| --- | --- |
| Connection and recording | Same form, address validation on B, B's stream test, high or low stream, recording format, event mode and timing exceptions. Global continuous recording takes precedence. |
| Camera features | The same PTZ and Tapo controls use B's current checks, model-specific capabilities and local write validation. A PTZ-only role does not acquire device administration. |
| Audio, alerts and detection | Refresh explicitly. Availability, ranges and verification come from B. Camera audio recording is separate from Akealens recording format. |
| Maintenance | Scheduled settings are distinct from restarting now. Confirm the site and camera before restart. Check recording recovery separately. No firmware search or installation is triggered. |
| Diagnostics | B supplies stream, audio, API freshness and recorder observations. Open site-local diagnostics for complete host history, network recovery, storage configuration or credential profile administration. |
| Retention | Site-wide under managed recording defaults, with impact review where needed. No per-camera retention override is introduced. |

The UI is rendered by A. The authenticated link only accepts the defined
camera operations and returns structured data. An older site without managed
pairing continues to use its existing shares. It cannot be administered by
selecting its numeric camera ID on the other site.
