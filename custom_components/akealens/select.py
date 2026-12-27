"""Recording mode selection."""

from homeassistant.components.select import SelectEntity

from .coordinator import AkealensEntity, discover


async def async_setup_entry(hass, entry, async_add_entities):
    discover(entry, async_add_entities, lambda c, cid: [Mode(c, cid, "mode")], "control")


class Mode(AkealensEntity, SelectEntity):
    permission = "control"
    _attr_options = ["motion", "continuous"]

    @property
    def current_option(self):
        return self.values.get("mode")

    async def async_select_option(self, option):
        await self.request("mode", {"mode": option})
        await self.coordinator.async_request_refresh()
