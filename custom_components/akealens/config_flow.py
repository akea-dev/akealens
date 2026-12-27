"""Link one Akealens installation per config entry."""

import voluptuous as vol
from aiohttp import ClientError

from homeassistant import config_entries
from homeassistant.const import CONF_TOKEN, CONF_URL
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from .api import DOMAIN, Client, InvalidGrant, normalize_url


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        return await self._connect("user", None, user_input)

    async def async_step_reconfigure(self, user_input=None):
        return await self._connect("reconfigure", self._get_reconfigure_entry(), user_input)

    async def async_step_reauth(self, entry_data):
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        return await self._connect("reauth_confirm", self._get_reauth_entry(), user_input)

    async def _connect(self, step, entry, user_input):
        errors = {}
        url = entry.data[CONF_URL] if entry else ""
        if user_input is not None:
            token = user_input[CONF_TOKEN].strip()
            url = user_input[CONF_URL]
            try:
                url = normalize_url(url)
                if not token or not token.isascii() or not token.isprintable():
                    raise InvalidGrant
                state = await Client(async_get_clientsession(self.hass), url, token).state()
            except InvalidGrant:
                errors["base"] = "invalid_auth"
            except (ClientError, TimeoutError, ValueError):
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(str(state["id"]))
                data = {CONF_URL: url, CONF_TOKEN: token}
                if entry:
                    self._abort_if_unique_id_mismatch()
                    return self.async_update_reload_and_abort(entry, data_updates=data)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=state.get("name") or "Akealens", data=data)

        return self.async_show_form(
            step_id=step,
            data_schema=vol.Schema({
                vol.Required(CONF_URL, default=url): str,
                vol.Required(CONF_TOKEN): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
            }),
            errors=errors,
        )
