"""HA obtains JPEGs on demand and handles live MJPEG and snapshots."""

from homeassistant.components.camera import Camera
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
