# Camera settings on Tapo devices in 1.0.0

[Stable guides](README.md) · [Compatibility](../COMPATIBILITY.md) · [Recording rules](RECORDING.md) · [Talkback](LIVE-STREAMING.md#speak-through-the-camera)

**Getting too many clips of moving branches?** You can adjust how a supported camera detects motion or change which events Akealens saves. These choices have different effects.

| Goal | Change |
| --- | --- |
| Keep the camera's existing alerts but save only motion involving people | Choose [People only](RECORDING.md#motion-recording) on the recorder. First check that both notifications arrive. |
| Make the camera itself less sensitive | Check the device settings below. A change can also affect the Tapo app and other recorders. |
| Stop the browser from playing sound | Mute the player. Muting the camera's microphone can affect the recorded audio and other listeners. |
| Change the format of saved audio | Choose a [recording audio format](RECORDING.md#recording-audio). Speaker volume and talkback are separate. |

## Check the connection

Use the recorder connected directly to the camera. In 1.0.0, a Federation viewer can use granted controls such as directional movement. Device administration stays at the camera site.

1. Sign in as an administrator. Open **Diagnostics → System Health → Cameras**, select the camera and expand **Diagnostics & tests**. The local Tapo API needs a private network route to TCP 443. Live video can work independently.
2. Choose the authentication method supported by the firmware. **If a Tapo password is already configured, leave that field unchanged to reuse it.** A successful test with a newly entered Tapo password saves it on this camera, replacing any inherited Tapo profile. This also affects talkback. See [credential behavior](TROUBLESHOOTING.md#camera-diagnostics-and-recording-recovery).
3. Choose **Test API authentication**. After success, open **Cameras → Camera features → Local camera connection** and choose **Read live values**. Check the selected camera, model and firmware. A missing or unreadable value is not evidence that a setting is off.

## Change one setting and check the result

1. Note the current value. Only use controls shown for your camera. Model, firmware and account can affect which detector, audio and image settings are available.
2. Choose the new value in that control, review any confirmation and select **Apply to camera**. Disabling motion detection can stop event recording. A switch for another detector, such as baby crying, does not add it as an Akealens recording rule.
3. Read the live values again. For numeric sensitivity, the interface maps levels 1–10 to device values 10–100. Firmware can return a different value. Baby crying uses named levels where available. If a request times out, check the actual value before repeating it.
4. After changing detection, walk past the camera and verify a fresh clip in **Live & Archive**. Restore the previous setting if the camera misses events you care about.

If the camera rejects a login, check the selected credential and respect any displayed wait. Avoid repeated attempts. The [camera troubleshooting guide](TROUBLESHOOTING.md#camera-diagnostics-and-recording-recovery) covers the separate video, event and Tapo checks.
