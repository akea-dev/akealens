"""Recording mode selection."""

from homeassistant.components.select import SelectEntity

from .coordinator import AkealensEntity, discover


async def async_setup_entry(hass, entry, async_add_entities):
    discover(entry, async_add_entities, lambda c, cid: [Mode(c, cid, "mode")], "control")
    discover(entry, async_add_entities, lambda c, cid: [Preset(c, cid, "preset")], "ptz_recall")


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


class Preset(AkealensEntity, SelectEntity):
    """Recall is a command. Never claim the camera is still at the last target."""

    permission = "ptz_recall"

    @property
    def options(self):
        return list(self.values.get("presets", {}).values())

    @property
    def current_option(self):
        return None

    async def async_select_option(self, option):
        for key, name in self.values.get("presets", {}).items():
            if name == option:
                await self.request("position", {"action": "recall", "preset": key})
                return
        raise ValueError("Unknown camera preset")
