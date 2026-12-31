# Akealens guides · 1.1.0 RC1

<a name="akealens-documentation"></a>

[Project overview](../README.md) · [Screen tour](TOUR.md) · [Version differences](CHOOSING.md#which-version-am-i-using) · [Security reports](../SECURITY.md)

[Install 1.1.0 RC1](https://github.com/akea-dev/akealens/blob/v1.1.0-rc.1/docs/QUICKSTART.md) on an isolated host or [rehearse an upgrade](../UPDATE.md#independent-restore-check). The templates in this tag use `v1.1.0-rc.1`. For Stable, use the [1.0.0 installation guide](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/INSTALLATION.md).

## Start here

- **Thinking about trying it?** [Check your camera, decide where detection should run and estimate storage](CHOOSING.md).
- **Ready to install?** [Save and play your first motion clip](QUICKSTART.md).
- **Already recording?** [Set up the front door and garden, share one view or pause a camera](EVERYDAY.md).
- **Something missing?** [Follow a single event](TROUBLESHOOTING.md#follow-a-missing-event) or [find your symptom](TROUBLESHOOTING.md#first-checks).

## Set up a recorder

| Task | Start here |
| --- | --- |
| Choose a camera and host | [Which setup fits?](CHOOSING.md) · [Models and firmware tested](../COMPATIBILITY.md) · [Capacity and its limits](CAPACITY.md) |
| Make your first recording | [Trusted LAN with one Compose file](QUICKSTART.md) · [Optional settings](IMAGES.md#optional-settings) |
| Serve the browser over HTTPS | [Traefik](TRAEFIK.md) · [Existing proxy and separate environment files](IMAGES.md#new-installation-without-git) |
| Build your own image | [Source build, proxy, storage and activation](INSTALLATION.md#new-lan-installation) |
| Plan network access | [Ports and camera callbacks](INSTALLATION.md#camera-connectivity) · [Remote access, client certificates and TURN](../TURN-SETUP.md) |
| Change or move a running installation | [Snapshot, update and rollback](../UPDATE.md) · [Migrate to the published image](IMAGES.md#updates-and-local-build-migration) |

## Use cameras and recordings

| Task | Guide |
| --- | --- |
| Decide when and what to save | [Motion, people and 24/7](RECORDING.md) · [Audio formats](RECORDING.md#recording-audio) · [Clip rotation](RECORDING.md#clip-rotation) |
| Find a moment, download or remove footage | [Activity and timeline](ARCHIVE.md) · [File View](ARCHIVE.md#file-view) · [Time-range exports](ARCHIVE.md#recording-duration-and-export) |
| Watch live and use talkback | [WebRTC, HLS and stream selection](LIVE-STREAMING.md) · [Playback recovery](LIVE-STREAMING.md#playback-and-recovery) |
| Adjust the view | [PTZ, Home, presets and patrols](PTZ.md) · [Native camera settings and limitations](TAPO-DEVICE.md) |
| Manage access | [Share just one live view](EVERYDAY.md#share-one-live-view) · [Users, roles and credentials](INSTALLATION.md#camera-permissions-and-default-credentials) · [PTZ grants](PTZ.md#grants) |
| Understand a setting | [Factory settings and overrides](INSTALLATION.md#factory-settings) · [Environment file](../akealens.env.example) · [Managed defaults](FEDERATION.md#managed-recording-defaults) |

## Operate and connect sites

| Task | Guide |
| --- | --- |
| Keep or transfer media | [Storage modes and retention](SMB.md) · [Buffer and journal recovery](RECORDING.md#recording-buffer-and-recovery) |
| Protect configuration and recordings | [Download or schedule a configuration backup](BACKUPS.md) · [Test a complete restore](../UPDATE.md#independent-restore-check) |
| View or manage another site | [Federation modes, pairing and recovery](FEDERATION.md) · [Remote camera administration](FEDERATION.md#managing-cameras-on-another-site) |
| Connect automation | [Home Assistant setup and examples](HOME-ASSISTANT.md) · [API routes and access](API.md) |
| Investigate a gap or warning | [Troubleshooting by symptom](TROUBLESHOOTING.md) · [Recording Integrity](TROUBLESHOOTING.md#recording-integrity) · [Incident collection](RECORDER-DIAGNOSTICS.md#observe-for-48-hours) |

## Build, test and release

- [Architecture and source map](ARCHITECTURE.md) connects features to code, state and tests. The [recorder lifecycle](RECORDER-LIFECYCLE.md) and [timeline clock](TIMELINE-CLOCK.md) explain recovery and timing.
- [Contributing](../CONTRIBUTING.md) covers development dependencies and regression commands. Read [AGENTS.md](../AGENTS.md) for change rules and [branch synchronization](BRANCHES.md) for the stable boundary.
- [Validation](VALIDATION.md) separates [repeatable recording labs](RECORDING-LABS.md), field acceptance and [previous measurements](VALIDATION.md#reading-the-evidence). [Pi 4 comparisons](PI4-CAPACITY.md) use controlled workloads. Recheck on the target hardware.
- [Release and distribution](DISTRIBUTION.md) covers native images, inventories, corresponding source and approval. See [licensing](../LICENSE), [third-party notices](../THIRD_PARTY_NOTICES.md) and the [changelog](../CHANGELOG.md).
