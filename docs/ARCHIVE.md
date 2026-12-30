# Find, export and remove recordings

[1.0.0 Stable guides](README.md) · [Recording policies](RECORDING.md) · [Storage and retention](SMB.md) · [Permissions](INSTALLATION.md#camera-permissions-and-default-credentials)

**Looking for a delivery?** Start with the camera facing the door and the approximate time. You can review the video, keep a copy of an event or export a shorter interval.

1. Open **Live & Archive**, select the site and camera, and choose the day. Check the time zone displayed for the archive.
2. Drag the timeline to pan. Use the wheel or pinch to zoom. Select a recording or a detection to begin playback.
3. For an existing clip, use **Download**. For a specific interval, expand **Export**. For a list of matching files, open [File View](#file-view).

**Before you share a file**, play the downloaded copy from start to finish. Check both ends for extra footage and listen for private conversations. An export may start earlier or end later than your selection.

| What you want | Which control to use |
| --- | --- |
| Save a finished recording | [Download](#playing-a-sequence). A sequence may include several files. |
| Request the time around a delivery | [Export](#recording-duration-and-export). Compare **Requested** with **Included** before sharing. |
| Find a single file or manage several recordings | [File View](#file-view). Review the selected cameras and dates. |
| Stop new recordings but keep older ones available | [Deactivate the camera](#what-changes-when-you-remove-footage). Retention still applies. |

## Events and detections

Open **Events** to see the day’s recordings. A provisional or dashed range can appear while the recorder is still working. Wait for the first part to be validated and indexed before attempting playback.

On continuous recordings, **Detections** lets you jump directly to reported motion or people. Event-based recordings appear in **Events**. A missing detection marker does not mean the continuous video is missing.

- The timeline shows continuous footage in blue, motion in orange and people in red. Click a marker or a **Detections** entry to play from its start. Filter either type in the list. A person takes visual priority when detections overlap. Markers appear after the file is archived and indexed. They are stored in the existing timeline sidecar and follow the recording through retention.
- The timeline groups motion into one event if it resumes within 35 seconds of the previous stop. Each new stop restarts the 35-second window. The displayed duration runs from the first motion to the last stop, including pauses between them. Grouping works across consecutive files and on existing recordings. Gaps in playable video split events. Person markers keep their own times.
- An ONVIF interruption can leave footage without markers. A stream outage, shutdown or storage shortage can leave gaps. Existing reconnect and restart recovery resume recording when possible. The optional Recording Integrity monitor checks reported motion windows and does not certify uninterrupted coverage of an entire day.

## Playing a sequence

On each visible day the timeline groups adjacent finalized parts from the same camera, even across motion event IDs, when the measured gap or overlap is at most 150 ms. Interruptions, missing parts and deleted clips break continuity. This display rule never changes the recorder, files or Recording Integrity evidence. Clock overlap alone does not prove that frames are duplicates, so stream copy preserves the original samples.

Start anywhere in the sequence. **Download** prepares one MP4 for a closed multi-file sequence using the existing export limits and format checks. Wait for the export link below the timeline. During recording the button stays disabled. Single files download directly. For a sequence made up of separate events the download covers the selected day's group of files. Deletion and restore still apply to the original episode of the selected part.

The timeline shows finalized footage separately from recording or processing ranges. Use the timeline to jump to a different part. Compatible fragmented MP4 files play through a sliding browser buffer. Individual-file fallback can pause on transitions. Select the next calendar day to follow an episode past midnight. Older recordings without an episode ID remain independent. Hiding, restoring and purging a closed episode affect its retained parts. Archive retention still acts on individual files. Incomplete groups may require index recovery before these actions are available.

## Recording duration and export

[Example time selection in the archive time zone](screenshots/export-range.png)

Expand **Export** below the timeline. Set both local dates and times in the indicated archive time zone, then use the movie button. The end is excluded. Choose past times and avoid repeated or nonexistent times at daylight-saving changes. Only indexed, finalized recordings are eligible. Retry after processing finishes if the newest recording is absent. Empty intervals are omitted. The default elapsed limit (`MAX_EXPORT_HOURS`) is 24 hours even if little motion occurred. Administrators can enable exports in **Settings → General → Export & Downloads**. Set the elapsed limit (1–24 hours) and download retention in **Settings → Advanced settings → Export & Downloads**. This also limits event MP4 generation. For a longer episode, export a shorter interval.

**Check the included times before sharing.** The result shows the camera, archive time zone, **Requested** interval, **Included** source interval and video duration. Each time includes its UTC offset so you can distinguish the two occurrences of a repeated hour. When the recorded timestamps cover only part of the video, the result warns you and shows only the known interval. Review the warning and tick the confirmation box to reveal the download link if the interval is incomplete or extends outside your selection.

This applies to local and federated exports. Editing either time, selecting another camera or changing the archive day clears the result and confirmation. The old job can still finish on the server. If the server is busy, wait for it to finish and submit your new selection again.

### Why a clip can extend beyond the selection

The server copies video from authorized recordings that intersect the request. It can extend a cut to surrounding keyframes. Uncertain timing, reordered frames or a small timing gap elsewhere in the same clip can require the entire clip. **An eight-second request can include two minutes of video even when zero seconds are missing.** Missing time measures unavailable footage inside the request. Gaps are omitted from playback and overlapping footage may repeat. The source interval can therefore differ from the video duration. Legacy times are estimates.

The elapsed limit applies to the request. Additional footage across the job is limited to one hour. If the export fails, try smaller ranges or individual downloads. The server ignores the legacy `align` flag. See [validation and limits](VALIDATION.md#episode-and-range-validation).

### Format and resource limits

- Time-range selection excludes hidden recordings. A missing, changed or invalid selected source can stop an export. Check the camera, storage and index before retrying. A single job accepts up to 3,000 inputs and requires compatible video and audio. The index stores validated duration and full stream signatures keyed to the recording's identity and timeline metadata. The bounded background indexer handles new or missed recordings. Duration-only entries remain usable on the timeline and get full validation when selected for export. A warm export links unchanged recordings, copies the video and creates the MP4 with `+faststart`. It converts G.711 audio to AAC when needed. Preparation counts files. Merge progress uses output timestamps when durations are available. The archive must support hard links and finalized files should be treated as immutable. Editing an indexed file in place with its original timestamp can leave stale metadata.
- An export can run for up to 30 minutes. Finished downloads stay available for up to 180 minutes by default (adjustable from 30 to 1440 minutes). Disk pressure, reaching the three-job limit, a deleted recording or a restart can remove access sooner. Clips with incompatible video or audio formats remain individually downloadable.

## File view

In **Live & Archive**, open **Events → Open in File View**. The current camera and day are preselected. Check the archive time zone, adjust the range and refresh. A date alone covers the whole day. With explicit times, the start is included and the end excluded. Matching clips appear in full even when only part overlaps. Use the read-only recent list for pending, unindexed or older files.

**This page** selects the visible rows. **Select all matches** includes other pages of the current result. Review the count, size, cameras and time range before confirming. The preview includes matching parts of multi-file events. Incomplete sets are skipped. Refresh after changes or if a selection expires. [Desktop](screenshots/files-1180.png) · [Mobile](screenshots/files-390.png).

The timeline and File View use the same [camera permissions](INSTALLATION.md#camera-permissions-and-default-credentials). If a role allows only one deletion method, the confirmation offers just that method. Check the warning before proceeding. **Hide recording** hides footage from all regular users while retaining the files under the existing retention rules. **Delete permanently** removes the selected footage and metadata after an explicit warning. This cannot be undone.

File View offers only methods allowed for **every** camera in the selection. For example, if one camera allows only hiding and another allows only permanent deletion, select their recordings separately. A rights change can invalidate the confirmation or stop a multi-batch operation. Check the completed count before retrying. [Federation](FEDERATION.md#access-and-playback) can grant playback and export. To change or delete remote recordings, sign in on the site that recorded them.

## What changes when you remove footage?

Hiding a clip invalidates previous export links for its camera. An administrator at the recording site can restore a hidden recording while the files still exist. Retention and space limits continue to apply. On network storage, [queued deletion can take time](SMB.md#recovery-and-limitations).

To pause a camera, open **Cameras → select a camera → Overview → Deactivate camera**. This also stops live viewing and controls. To resume, choose **Test and reactivate**. **Deleting the camera** is a separate operation that can permanently remove its archive and working directories. Verify the site, camera and consequences before confirming.
