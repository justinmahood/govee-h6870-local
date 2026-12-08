"""Config flow for the Govee H6870 Local integration."""

from __future__ import annotations

import logging
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_URL, DEFAULT_URL, DOMAIN

_LOGGER = logging.getLogger(__name__)


class GoveeH6870ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle UI configuration for connecting to the Govee H6870 Local Engine Add-on."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            url = str(user_input[CONF_URL]).strip().rstrip("/")
            session = async_get_clientsession(self.hass)
            try:
                async with session.get(f"{url}/api/info", timeout=aiohttp.ClientTimeout(total=8)) as resp:
                    resp.raise_for_status()
                    info = await resp.json()
                    if "devices" not in info:
                        errors["base"] = "invalid_response"
            except Exception as exc:
                _LOGGER.warning("Cannot connect to Govee H6870 Engine at %s: %s", url, exc)
                errors["base"] = "cannot_connect"

            if not errors:
                await self.async_set_unique_id(url)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Govee H6870 Engine ({url})",
                    data={CONF_URL: url},
                )

        schema = vol.Schema({vol.Required(CONF_URL, default=DEFAULT_URL): str})
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)
