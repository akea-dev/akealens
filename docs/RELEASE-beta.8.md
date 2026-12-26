# Akealens 1.0.0 · Build 26Q4.1-beta.8

- Administrators can override pre-roll, post-roll and recording policy independently for each camera (#3). Empty durations inherit the effective system values. Explicit zero stays fixed. Changes wait for the end of the current episode, including post-roll. People only requires both motion and person notifications.
- The public compatibility baseline starts at beta.7. PR #5 removed obsolete initialization paths and unused code, preserved schema 20 baseline repair and introduced atomic versioned migrations. Schema 21 adds independent camera overrides. Existing cameras inherit all three defaults.
- Published native AMD64 and ARM64 images, a GHCR Compose file, SBOMs, license notices and release checks. The local source build remains supported.

[Beta 8 is available on GitHub](https://github.com/akea-dev/akealens/releases/tag/v1.0.0-beta.8) with image digests, SPDX inventories and corresponding source. Before any upgrade, [back up the stopped installation](../UPDATE.md). Restore the complete pre-upgrade snapshot for rollback. See [image setup and migration](IMAGES.md) and [distribution review](DISTRIBUTION.md). Native CI and simulated events do not establish long-term Raspberry Pi or camera firmware behavior.
