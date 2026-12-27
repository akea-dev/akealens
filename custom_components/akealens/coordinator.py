"""Share a single local poll across all entities in this installation."""

from datetime import timedelta
import logging

from aiohttp import ClientError

from homeassistant.core import callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator, UpdateFailed

from .api import CLIP, DOMAIN, InvalidGrant

LOGGER = logging.getLogger(__name__)


class AkealensCoordinator(DataUpdateCoordinator):
    def __init__(self, hass, entry, client):
        super().__init__(
            hass, LOGGER, config_entry=entry, name=entry.title,
            update_interval=timedelta(seconds=5), always_update=False,
        )
        self.client = client

    async def _async_update_data(self):
        try:
            state = await self.client.state()
        except InvalidGrant as err:
            raise ConfigEntryAuthFailed("Invalid Akealens grant") from err
        except (ClientError, TimeoutError, ValueError) as err:
            raise UpdateFailed("Cannot reach Akealens") from err
        if str(state["id"]) != self.config_entry.unique_id:
            raise UpdateFailed("Unexpected Akealens installation")
        if self.last_update_success and self.data:
            # A reconnect only establishes the new baseline. Never replay old detections.
            for cid, camera in state["cameras"].items():
                previous = self.data["cameras"].get(cid)
                if not previous:
                    continue
                common = {
                    "entry_id": self.config_entry.entry_id, "camera_id": cid, "camera": camera.get("name"),
                }
                for kind in ("motion", "person"):
                    at = camera.get(kind + "_at") or 0
                    if at > (previous.get(kind + "_at") or 0):
                        self.hass.bus.async_fire("akealens_detection", {
                            **common, "type": kind, "timestamp": at,
                        })
                latest = camera.get("latest") or {}
                previous_epoch = (previous.get("latest") or {}).get("epoch", 0)
                if (camera.get("media") and previous.get("media")
                        and latest.get("epoch", 0) > previous_epoch
                        and CLIP.fullmatch(latest.get("id", ""))):
                    ref = f"{self.config_entry.entry_id}/{cid}/clip/{latest['id']}"
                    self.hass.bus.async_fire("akealens_recording", {
                        **common, "timestamp": latest["epoch"], "label": latest.get("label", ""),
                        "day": latest.get("day"), "media_content_id": f"media-source://{DOMAIN}/{ref}",
                    })
        return state


def discover(entry, add_entities, factory, permission=None):
    """Add newly permitted cameras without reloading the config entry."""
    coordinator = entry.runtime_data
    added = set()

    @callback
    def discover_new():
        entities = []
        for cid, camera in coordinator.data["cameras"].items():
            if cid in added or (permission and not camera.get(permission)):
                continue
            entities.extend(factory(coordinator, cid))
            added.add(cid)
        if entities:
            add_entities(entities)

    discover_new()
    entry.async_on_unload(coordinator.async_add_listener(discover_new))


class AkealensEntity(CoordinatorEntity):
    _attr_has_entity_name = True
    permission = None

    def __init__(self, coordinator, cid, key):
        super().__init__(coordinator)
        self.cid = cid
        entry = coordinator.config_entry
        device_id = entry.unique_id if cid is None else f"{entry.unique_id}-{cid}"
        self._attr_unique_id = f"{device_id}-{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)}, manufacturer="Akealens",
            name=entry.title if cid is None else self.values.get("name", f"Camera {cid}"),
            model="Recorder" if cid is None else "Camera",
            **({} if cid is None else {"via_device_id": coordinator.server_device_id}),
        )

    @property
    def values(self):
        if self.cid is None:
            return self.coordinator.data
        return self.coordinator.data["cameras"].get(self.cid, {})

    @property
    def available(self):
        return super().available and bool(self.values) and (
            not self.permission or bool(self.values.get(self.permission))
        )

    async def request(self, endpoint, payload=None):
        if not self.available:
            raise HomeAssistantError("Akealens camera unavailable")
        try:
            return await self.coordinator.client.fetch(f"/cameras/{self.cid}/{endpoint}", payload)
        except (ClientError, TimeoutError, InvalidGrant, ValueError) as err:
            raise HomeAssistantError("Akealens request failed") from err
