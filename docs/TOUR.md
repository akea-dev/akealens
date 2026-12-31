# Akealens on desktop and mobile

[1.1.0 RC1 guides](README.md) · [Try RC1](INSTALLATION.md#try-110-in-isolation) · [Install 1.0.0 Stable](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/INSTALLATION.md) · [Camera compatibility](../COMPATIBILITY.md)

These screenshots show the **early 1.1.0 preview** with synthetic footage and sample data. Labels and layout can differ from RC1. The garden scene and device responses are simulated. The pet and vehicle options illustrate how support can vary with model, firmware and permissions. Check [tested camera capabilities](TAPO-DEVICE.md) for real device results. The [1.0.0 interface](https://github.com/akea-dev/akealens/blob/v1.0.0/README.md#interface) has a different set of controls.

[Camera controls](#frame-a-view) · [Activity and export](#review-a-recording) · [Phone](#use-a-phone) · [Remote cameras](#manage-cameras-at-the-right-site) · [Access](#delegate-access) · [Integrity](#investigate-an-event)

## Frame a view

Choose a camera in **Live & Archive**. Open the four-arrow control to move it. Tap the inner ring for a small step, hold the outer ring to request faster movement, or use the edges of the picture. The centre returns to a saved Home. Try [saving the garden and gate views](EVERYDAY.md#look-at-the-gate-and-return-to-the-garden). [Check PTZ support and permissions](PTZ.md).

[![Live view with camera controls, dark theme](screenshots/guide/live-dark.webp)](screenshots/guide/live-dark.webp)

## Review a recording

Select a day and use [Activity](ARCHIVE.md#recordings-and-detections-in-activity) to jump to a recording or detection. For example, check who used the gate without watching the whole afternoon. Here the one-hour timeline shows the two-minute recording selected for export. On a phone you can pinch the timeline to zoom. When [exporting a range](ARCHIVE.md#recording-duration-and-export), check the actual source times before sharing it.

[![Activity, the archive timeline and a prepared two-minute export in the light theme](screenshots/guide/archive-light.webp)](screenshots/guide/archive-light.webp)

## Use a phone

On a narrow screen the controls move below the video. Tap a preset such as **Gate** to return to a familiar view. If the browser's native fullscreen hides web controls, exit that mode to operate the panel.

<a href="screenshots/guide/mobile-light.webp"><img src="screenshots/guide/mobile-light.webp" width="360" alt="Live camera controls on a narrow phone viewport in the light theme"></a>

## Manage cameras at the right site

In **Cameras**, check the site as well as the camera name before editing a connection, changing recording rules or deactivating a device. [Managed Site](FEDERATION.md#managing-cameras-on-another-site) lets an administrator make supported changes on the recorder that owns the camera.

<a href="screenshots/guide/cameras-dark.webp"><img src="screenshots/guide/cameras-dark.webp" width="360" alt="Mobile camera selector with Courtyard selected at the Studio site"></a>

Use **Camera features → Device information** to read [native Tapo settings](TAPO-DEVICE.md). The available controls depend on the camera's responses. A change here can also affect the Tapo app and other recorders.

[![Example Tapo settings for movement, detection, audio, image, notifications and maintenance](screenshots/guide/device-light.webp)](screenshots/guide/device-light.webp)

## Delegate access

To [share only the entrance](EVERYDAY.md#share-one-live-view), start with a new custom role. The example below shows a broader role for several cameras. Review **Security → Roles** before sharing. PTZ Control allows movement while PTZ Management also changes saved positions and routes. Archive access includes downloads and exports on current grants. Review [older grants and deletion rights](INSTALLATION.md#camera-permissions-and-default-credentials) separately.

[![The Operators role has different permissions on five cameras across two sites](screenshots/guide/permissions-dark.webp)](screenshots/guide/permissions-dark.webp)

## Investigate an event

Start with **Diagnostics → System Health**. If monitoring was active before the event, open **Recording Integrity** and compare camera notifications with [what reached the archive](TROUBLESHOOTING.md#recording-integrity). The 18 events here are example data. Even a clean result covers only reported events. A pending or unverified result needs more evidence.

[![Recording Integrity summary and filters showing synthetic events](screenshots/guide/recorder-light.webp)](screenshots/guide/recorder-light.webp)

You can change language, appearance, preferred camera, quality and sound under **My profile**. The interface supports Deutsch, English, Español, Français, Italiano, Русский, ไทย and 简体中文.
