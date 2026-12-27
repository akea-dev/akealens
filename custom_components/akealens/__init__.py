"""Akealens local integration."""

import voluptuous as vol

from homeassistant.const import CONF_TOKEN, CONF_URL, Platform
from homeassistant.core import SupportsResponse
from homeassistant.helpers import config_validation as cv, device_registry
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service import async_register_platform_entity_service

from .api import DOMAIN, TRIGGER_RECORDING, Client
from .coordinator import AkealensCoordinator
from .media_source import ClipView

PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.CAMERA, Platform.SELECT]


async def async_setup(hass, config):
    hass.http.register_view(ClipView())
    async_register_platform_entity_service(
        hass, DOMAIN, "trigger_recording", entity_domain=Platform.BUTTON,
        schema={vol.Optional("label", default="Home Assistant"): vol.All(str, vol.Length(min=1, max=64))},
        func="async_trigger_recording", required_features=[TRIGGER_RECORDING],
    )
    async_register_platform_entity_service(
        hass, DOMAIN, "find_recording", entity_domain=Platform.CAMERA,
        schema={
            vol.Optional("label"): vol.All(str, vol.Length(min=1, max=64)),
            vol.Optional("day"): cv.date,
        },
        func="async_find_recording", supports_response=SupportsResponse.ONLY,
    )
    return True


async def async_setup_entry(hass, entry):
    client = Client(async_get_clientsession(hass), entry.data[CONF_URL], entry.data[CONF_TOKEN])
    coordinator = AkealensCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    coordinator.server_device_id = device_registry.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, entry.unique_id)},
        name=entry.title, manufacturer="Akealens", model="Recorder",
    ).id
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass, entry):
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
