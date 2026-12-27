"""External recording trigger and independently granted PTZ controls."""

from homeassistant.components.button import ButtonEntity

from .api import TRIGGER_RECORDING
from .coordinator import AkealensEntity, discover


async def async_setup_entry(hass, entry, async_add_entities):
    discover(entry, async_add_entities, lambda c, cid: [Trigger(c, cid, "trigger")], "control")
    discover(entry, async_add_entities, lambda c, cid: [
        Movement(c, cid, direction) for direction in ("left", "right", "up", "down")
    ], "ptz")


class Trigger(AkealensEntity, ButtonEntity):
    permission = "control"
    _attr_icon = "mdi:record-rec"
    _attr_supported_features = TRIGGER_RECORDING

    async def async_press(self):
        await self.async_trigger_recording("Home Assistant")

    async def async_trigger_recording(self, label):
        await self.request("trigger", {"label": label})
        await self.coordinator.async_request_refresh()


class Movement(AkealensEntity, ButtonEntity):
    permission = "ptz"

    def __init__(self, coordinator, cid, direction):
        super().__init__(coordinator, cid, "ptz_" + direction)
        self.direction = direction
        self._attr_icon = f"mdi:arrow-{direction}"

    async def async_press(self):
        # One bounded server-side movement. Never rely on a second stop request.
        await self.request("ptz", {"direction": self.direction})
