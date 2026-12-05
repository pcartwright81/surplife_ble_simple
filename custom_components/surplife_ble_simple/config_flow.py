"""Config flow for Surplife BLE Simple integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_ADDRESS
from homeassistant.helpers.device_registry import format_mac

from .const import DOMAIN, SERVICE_UUID

_LOGGER = logging.getLogger(__name__)


def _device_title(discovery_info: BluetoothServiceInfoBleak) -> str:
    """Return a non-empty user-facing title for a discovered device."""
    if discovery_info.name:
        return discovery_info.name
    return f"Surplife {discovery_info.address[-5:]}"


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):  # type: ignore[call-arg]
    """Handle a config flow for Surplife BLE Simple."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._discovery_info: BluetoothServiceInfoBleak | None = None
        self._discovered_devices: dict[str, BluetoothServiceInfoBleak] = {}

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle automatic Bluetooth discovery."""
        unique_id = format_mac(discovery_info.address)
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()

        self._discovery_info = discovery_info
        title = _device_title(discovery_info)
        self.context["title_placeholders"] = {"name": title}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm Bluetooth discovery."""
        assert self._discovery_info is not None
        title = _device_title(self._discovery_info)

        if user_input is not None:
            return self.async_create_entry(
                title=title,
                data={CONF_ADDRESS: self._discovery_info.address.upper()},
            )

        self._set_confirm_only()
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={"name": title},
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the user step to pick a discovered device."""
        errors: dict[str, str] = {}

        if user_input is not None:
            normalized_address = format_mac(user_input[CONF_ADDRESS])
            discovery_info = self._discovered_devices.get(normalized_address)
            if discovery_info is not None:
                await self.async_set_unique_id(normalized_address)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=_device_title(discovery_info),
                    data={CONF_ADDRESS: discovery_info.address.upper()},
                )
            errors["base"] = "cannot_connect"

        self._discovered_devices.clear()
        current_addresses = {
            format_mac(addr) for addr in self._async_current_ids() if addr
        }
        target_uuid = SERVICE_UUID.lower()

        for discovery_info in bluetooth.async_discovered_service_info(
            self.hass, connectable=True
        ):
            service_uuids_lower = {
                uuid.lower() for uuid in discovery_info.service_uuids
            }
            if target_uuid not in service_uuids_lower:
                continue

            normalized_address = format_mac(discovery_info.address)
            if normalized_address in current_addresses:
                continue

            _LOGGER.debug(
                "Found matching Surplife device: %s (%s)",
                _device_title(discovery_info),
                discovery_info.address,
            )
            self._discovered_devices[normalized_address] = discovery_info

        if not self._discovered_devices:
            return self.async_abort(reason="no_devices_found")

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ADDRESS): vol.In(
                        {
                            addr: f"{_device_title(info)} ({info.address.upper()})"
                            for addr, info in self._discovered_devices.items()
                        }
                    )
                }
            ),
            errors=errors,
        )
