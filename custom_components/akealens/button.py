"""External recording trigger."""

from homeassistant.components.button import ButtonEntity

from .coordinator import AkealensEntity, discover


async def async_setup_entry(hass, entry, async_add_entities):
    discover(entry, async_add_entities, lambda c, cid: [Trigger(c, cid, "trigger")], "control")


class Trigger(AkealensEntity, ButtonEntity):
    permission = "control"
    _attr_icon = "mdi:record-rec"

    async def async_press(self):
        await self.async_trigger_recording("Home Assistant")

    async def async_trigger_recording(self, label):
        await self.request("trigger", {"label": label})
        await self.coordinator.async_request_refresh()
