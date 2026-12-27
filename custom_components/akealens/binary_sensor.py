"""Server health, camera health and detections."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass as Kind, BinarySensorEntity

from .coordinator import AkealensEntity, discover

SERVER = {"connected": Kind.CONNECTIVITY, "storage_issue": Kind.PROBLEM, "recording_loss": Kind.PROBLEM}
CAMERA = {
    "online": Kind.CONNECTIVITY, "recording": Kind.RUNNING, "recorder_ok": Kind.CONNECTIVITY,
    "motion": Kind.MOTION, "person": Kind.OCCUPANCY,
}


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([Sensor(entry.runtime_data, None, key, kind) for key, kind in SERVER.items()])
    discover(entry, async_add_entities, lambda c, cid: [
        Sensor(c, cid, key, kind) for key, kind in CAMERA.items() if c.data["cameras"][cid].get(key) is not None
    ])


class Sensor(AkealensEntity, BinarySensorEntity):
    def __init__(self, coordinator, cid, key, kind):
        super().__init__(coordinator, cid, key)
        self._attr_device_class = kind
        self.key = key

    @property
    def available(self):
        return self.key == "connected" or super().available

    @property
    def is_on(self):
        if self.key == "connected":
            return self.coordinator.last_update_success
        return self.values.get(self.key)
