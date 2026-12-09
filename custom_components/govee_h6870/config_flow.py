"""Config flow for the Govee H6870 Local integration."""

from __future__ import annotations

import logging
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from .const import CONF_URL, DEFAULT_URL, DOMAIN

_LOGGER = logging.getLogger(__name__)

URL_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))


def _normalize_url(raw: str) -> str:
    url = str(raw or "").strip().rstrip("/")
    if url and "://" not in url:
        url = f"http://{url}"
    return url


class GoveeH6870ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle UI configuration and reconfiguration for the Govee H6870 Local Engine."""

    VERSION = 1

    async def _async_validate_url(self, url: str) -> str | None:
        """Validate connectivity to /api/info and return an error key or None."""
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                f"{url}/api/info",
                timeout=aiohttp.ClientTimeout(total=8),
            ) as resp:
                resp.raise_for_status()
                info = await resp.json()
                if not isinstance(info, dict) or "devices" not in info:
                    return "invalid_response"
        except Exception as exc:
            _LOGGER.warning("Cannot connect to Govee H6870 Engine at %s: %s", url, exc)
            return "cannot_connect"
        return None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        suggested_url = DEFAULT_URL

        if user_input is not None:
            url = _normalize_url(user_input[CONF_URL])
            suggested_url = url or DEFAULT_URL
            err = await self._async_validate_url(url) if url else "cannot_connect"
            if err:
                errors["base"] = err
            else:
                await self.async_set_unique_id(url)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Govee H6870 Engine ({url})",
                    data={CONF_URL: url},
                )

        schema = vol.Schema({vol.Required(CONF_URL, default=suggested_url): URL_SELECTOR})
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reconfigure(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Allow updating the Engine URL without removing entities or automations."""
        reconfigure_entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        current_url = str(reconfigure_entry.data.get(CONF_URL, DEFAULT_URL))

        if user_input is not None:
            url = _normalize_url(user_input[CONF_URL])
            current_url = url or current_url
            err = await self._async_validate_url(url) if url else "cannot_connect"
            if err:
                errors["base"] = err
            else:
                # Guard against colliding with a different existing config entry
                for existing in self._async_current_entries():
                    if existing.entry_id != reconfigure_entry.entry_id and existing.unique_id == url:
                        return self.async_abort(reason="already_configured")
                return self.async_update_reload_and_abort(
                    reconfigure_entry,
                    unique_id=url,
                    title=f"Govee H6870 Engine ({url})",
                    data_updates={CONF_URL: url},
                )

        schema = vol.Schema({vol.Required(CONF_URL, default=current_url): URL_SELECTOR})
        return self.async_show_form(step_id="reconfigure", data_schema=schema, errors=errors)
