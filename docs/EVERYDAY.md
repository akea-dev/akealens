# Everyday tasks · 1.1.0 development

[All guides](README.md) · [First recording](QUICKSTART.md) · [Troubleshooting](TROUBLESHOOTING.md)

These examples start with a working camera. The interface supports eight languages and light and dark themes. This guide uses the English labels. Try them on one camera first. Check the result in the archive before applying the same settings to others.

## Keep the driveway all day and the garden only on motion

1. Leave the site policy on **All motion**. A site-wide **Continuous recording (24/7)** setting would affect every enabled camera.
2. In **Cameras**, choose the driveway. Open **Recording**, select **Continuous recording (24/7)** for that camera and save. Leave the garden on the system default.
3. Give the recorder time to finish a file. In **Live & Archive**, play a quiet minute on the driveway and a motion event in the garden. If either is missing, check [recording status](TROUBLESHOOTING.md#follow-a-missing-event).

**Want fewer clips of moving branches?** First check whether the camera sends person notifications as well as motion. Try [People only](RECORDING.md#motion-recording) on that camera and test a walk past it at night. If you also want to see animals, keep **All motion** or use continuous recording.

## Find a delivery and keep a copy

Choose the door camera and day in **Live & Archive**. Open [Activity](ARCHIVE.md#recordings-and-detections-in-activity). On a continuous recording, choose a person marker near the expected delivery time. With **People only**, look for the recording itself. Switch back to **All** if the detection filter hides it.

Select **Download** for an existing recording or [Export](ARCHIVE.md#recording-duration-and-export) for a time range. Check the actual start and end and listen to the audio before sharing. Keep your copy outside the normal retention folders. A [configuration backup](BACKUPS.md#coverage-and-limitations) does not include video.

## Share one live view

A visitor needs to see the entrance but should have no archive access or camera controls. Give them their own account.

1. As an administrator, open **Security → Roles** and create a custom role. New custom roles start with no rights. Check every column if you duplicate a role.
2. Grant live viewing for the entrance alone. Live viewing includes sound. Leave talkback, movement, archive and deletion rights off. Review the affected accounts and save.
3. Go to **Security → Users** and assign the new role. Sign in as the viewer in a separate browser session. Check the camera list, controls and archive access.

The built-in User role receives new cameras automatically. Use [custom roles](INSTALLATION.md#camera-permissions-and-default-credentials) for selective sharing. A viewer can still save what reaches their device.

## Pause a camera while keeping old clips

Close the browser if you just want to stop watching. The recorder keeps working. To stop recording too, go to **Cameras → Overview** and deactivate that camera. Existing recordings remain subject to retention. Deactivation stops Akealens connections. The camera itself may continue operating independently.

When you are ready, select **Overview → Test and reactivate**. A diagnostic test alone leaves the camera disabled. Allow the buffer to fill, trigger motion and check a new clip. Use [the recovery guide](TROUBLESHOOTING.md) if it does not appear.

## Look at the gate and return to the garden

A saved view lets you move a supported camera to the gate without losing the usual framing of the garden. [Set Home, save a preset and test both views](PTZ.md).

Review the [return delay and tracking settings](PTZ.md#first-activation-and-automatic-return). Tracking can delay a return. Moving a camera changes what everyone sees and what gets recorded. A digital zoom changes only your view.

## Choose how to connect another device

| Goal | Start here |
| --- | --- |
| Watch from another phone at home | Open the same recorder address in a browser. Use [HTTPS for talkback](LIVE-STREAMING.md#speak-through-the-camera). |
| Watch while away | Plan [private or protected remote access](../TURN-SETUP.md). Keep the LAN setup and camera ports private. |
| Record when a door sensor opens | Grant [Home Assistant](HOME-ASSISTANT.md) access to the selected local camera and use its recording trigger. |
| View a second location | Pair [two recorders](FEDERATION.md) over a private network. Each keeps its own archive. |
| Store video on a NAS | Compare [SMB storage, backup and archive modes](SMB.md). Check what is kept locally and test playback before relying on the share. |
