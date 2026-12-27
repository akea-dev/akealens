"""Native receive-only WebRTC, on-demand JPEG snapshots and recording lookup."""

from homeassistant.components.camera import Camera, CameraEntityFeature, WebRTCAnswer
from homeassistant.exceptions import HomeAssistantError

from .api import CLIP, DOMAIN
from .coordinator import AkealensEntity, discover


async def async_setup_entry(hass, entry, async_add_entities):
    discover(entry, async_add_entities, lambda c, cid: [Preview(c, cid)], "media")


class Preview(AkealensEntity, Camera):
    permission = "media"
    _attr_name = None
    _attr_frame_interval = 1.0

    def __init__(self, coordinator, cid):
        Camera.__init__(self)
        AkealensEntity.__init__(self, coordinator, cid, "preview")

    @property
    def is_recording(self):
        return self.values.get("recording", False)

    @property
    def supported_features(self):
        if self.values.get("media") and self.values.get("webrtc"):
            return CameraEntityFeature.STREAM
        return CameraEntityFeature(0)

    async def async_handle_async_webrtc_offer(self, offer_sdp, session_id, send_message):
        """Bridge only signalling. HA never sees a camera URL or encodes a stream."""
        if not self.supported_features or not 0 < len(offer_sdp) <= 65536:
            raise HomeAssistantError("Akealens WebRTC unavailable")
        response = await self.request("webrtc", {"sdp": offer_sdp})
        answer = response.get("sdp")
        if not isinstance(answer, str) or not answer.startswith("v=0") or len(answer) > 65536:
            raise HomeAssistantError("Invalid Akealens WebRTC answer")
        if not self.available or not self.supported_features:
            raise HomeAssistantError("Akealens WebRTC unavailable")
        send_message(WebRTCAnswer(answer))

    async def async_on_webrtc_candidate(self, session_id, candidate):
        # Akealens returns its complete reachable candidates in a single answer.
        # The browser initiates ICE checks. There is no trickle endpoint.
        return

    async def async_camera_image(self, width=None, height=None):
        try:
            return await self.request("snapshot")
        except HomeAssistantError:
            return None

    async def async_find_recording(self, label="", day=None):
        """Return only media references. Never return a signed URL or grant."""
        endpoint = "recordings" + (f"?day={day}" if day else "")
        data = await self.request(endpoint)
        clips = sorted(data.get("clips", []), key=lambda clip: clip.get("start", 0), reverse=True)
        for clip in clips:
            if label and not any(trigger[1] == label for trigger in clip.get("triggers", [])):
                continue
            if CLIP.fullmatch(clip["id"]):
                entry = self.coordinator.config_entry.entry_id
                return {
                    "found": True, "title": clip["title"], "start": clip.get("start"),
                    "media_content_id": f"media-source://{DOMAIN}/{entry}/{self.cid}/clip/{clip['id']}",
                }
        return {"found": False}
