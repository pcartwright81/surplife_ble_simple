"""The Surplife BLE Simple integration."""

from __future__ import annotations

from typing import Final

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryError

from .device import SurplifeBLEDevice

PLATFORMS: Final[tuple[Platform, ...]] = (Platform.LIGHT,)

type SurplifeConfigEntry = ConfigEntry[SurplifeBLEDevice]


async def async_setup_entry(hass: HomeAssistant, entry: SurplifeConfigEntry) -> bool:
    """Set up Surplife BLE Simple from a config entry."""
    address = entry.data.get(CONF_ADDRESS)
    if not isinstance(address, str) or not address.strip():
        raise ConfigEntryError(
            f"Config entry {entry.entry_id} is missing a valid Bluetooth address"
        )

    device = SurplifeBLEDevice(hass, entry, address)
    entry.runtime_data = device

    async def _async_stop(_event: Event) -> None:
        await device.async_shutdown()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop)
    )
    entry.async_on_unload(device.async_shutdown)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    device.start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SurplifeConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = bool(await hass.config_entries.async_unload_platforms(entry, PLATFORMS))
    if unload_ok:
        await entry.runtime_data.async_shutdown()
    return unload_ok
