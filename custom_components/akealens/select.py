"""Recording mode selection."""

from homeassistant.components.select import SelectEntity

from .coordinator import AkealensEntity, discover


async def async_setup_entry(hass, entry, async_add_entities):
    discover(entry, async_add_entities, lambda c, cid: [Mode(c, cid, "mode")], "control")


class Mode(AkealensEntity, SelectEntity):
    permission = "control"

    @property
    def options(self):
        if "rule" in self.values:
            return ["inherit", "person", "all_motion", "continuous", "motion"]
        return ["motion", "continuous"]

    @property
    def current_option(self):
        return self.values.get("rule", self.values.get("mode"))

    async def async_select_option(self, option):
        await self.request("mode", {"mode": option})
        await self.coordinator.async_request_refresh()
