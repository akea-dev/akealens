# Akealens 1.1.0 on desktop and mobile

[All guides](README.md) · [Compare versions](CHOOSING.md#which-version-am-i-using) · [Camera compatibility](../COMPATIBILITY.md)

These screenshots show the Akealens 1.1.0 interface with simulated video, events and camera responses. The controls you see depend on your model, firmware and permissions. [See the 1.0.0 Stable interface](https://github.com/akea-dev/akealens/blob/v1.0.0/README.md#interface).

[Activity](#review-a-recording) · [Camera controls](#frame-a-view) · [Phone](#use-a-phone) · [Remote cameras](#manage-cameras-at-the-right-site) · [Access](#delegate-access) · [Integrity](#investigate-an-event)

## Review a recording

Choose a day in **Calendar**. The garden camera has 25 recordings and five person detections. Select **Detections** to narrow the list or **All** to see both. Here the two-minute recording starting at 16:30 is playing. The red marks on the timeline show where the camera reported a person.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/guide/garden-dark.webp">
  <img alt="Garden playback at 16:30 with a one-hour timeline, recording intervals and person detections in Activity" src="screenshots/guide/garden-light.webp">
</picture>

[Activity](ARCHIVE.md#recordings-and-detections-in-activity) changes with the recording mode and camera capabilities. On a phone, pinch the timeline to zoom.

<details>
<summary>Save the two-minute clip</summary>

Expand **Export** and set the start and end times. Compare **Requested** and **Included** before sharing a file. In this example both cover 16:30 to 16:32. [How range exports work](ARCHIVE.md#recording-duration-and-export).

[![Prepared export with the requested and included times beneath the timeline](screenshots/guide/archive-light.webp)](screenshots/guide/archive-light.webp)

</details>

## Frame a view

Choose a camera in **Live & Archive**. Open the four-arrow control to move it. Tap the inner ring for a small step, hold the outer ring to request faster movement, or use the edges of the picture. The centre returns to a saved Home. Try [saving the garden and gate views](EVERYDAY.md#look-at-the-gate-and-return-to-the-garden). [Check PTZ support and permissions](PTZ.md).

[![Live view with camera controls, dark theme](screenshots/guide/live-dark.webp)](screenshots/guide/live-dark.webp)

## Use a phone

On a narrow screen the controls move below the video. Here **Gate** brings the entrance into view. Tap the house in the centre to return Home. If the browser's native fullscreen hides web controls, exit that mode to operate the panel.

<a href="screenshots/guide/mobile-light.webp"><img src="screenshots/guide/mobile-light.webp" width="360" alt="Phone showing the gate with movement controls and three saved views"></a>

## Manage cameras at the right site

In **Cameras**, check the site as well as the camera name before editing a connection, changing recording rules or deactivating a device. [Managed Site](FEDERATION.md#managing-cameras-on-another-site) lets an administrator make supported changes on the recorder that owns the camera.

<a href="screenshots/guide/cameras-dark.webp"><img src="screenshots/guide/cameras-dark.webp" width="360" alt="Mobile camera selector with Courtyard selected at the Studio site"></a>

Use **Camera features → Device information** to read [native Tapo settings](TAPO-DEVICE.md). The pet and vehicle options are examples. Check [tested camera capabilities](../COMPATIBILITY.md#development-checks) before relying on a detector. A change here can also affect the Tapo app and other recorders.

[![Example Tapo settings for movement, detection, audio, image, notifications and maintenance](screenshots/guide/device-light.webp)](screenshots/guide/device-light.webp)

## Delegate access

To [share only the entrance](EVERYDAY.md#share-one-live-view), start with a new custom role. The example below shows a broader role for several cameras. Review **Security → Roles** before sharing. PTZ Control allows movement while PTZ Management also changes saved positions and routes. Archive access includes downloads and exports on current grants. Review [older grants and deletion rights](INSTALLATION.md#camera-permissions-and-default-credentials) separately.

[![The Operators role has different permissions on five cameras across two sites](screenshots/guide/permissions-dark.webp)](screenshots/guide/permissions-dark.webp)

## Investigate an event

Start with **Diagnostics → System Health**. If monitoring was active before the event, open **Recording Integrity** and compare camera notifications with [what reached the archive](TROUBLESHOOTING.md#recording-integrity). The 18 events here are example data. Even a clean result covers only reported events. A pending or unverified result needs more evidence.

[![Recording Integrity summary and filters showing synthetic events](screenshots/guide/recorder-light.webp)](screenshots/guide/recorder-light.webp)

You can change language, appearance, preferred camera, quality and sound under **My profile**. The interface supports Deutsch, English, Español, Français, Italiano, Русский, ไทย and 简体中文.
