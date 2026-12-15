"""Surplife BLE Simple Light Platform."""

from __future__ import annotations

from typing import Any, ClassVar

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_RGB_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import SurplifeConfigEntry
from .const import DOMAIN
from .device import SurplifeBLEDevice


async def async_setup_entry(
    _hass: HomeAssistant,
    config_entry: SurplifeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Light platform."""
    device = config_entry.runtime_data
    async_add_entities([SurplifeBLELight(device, config_entry.title)])


class SurplifeBLELight(RestoreEntity, LightEntity):
    """Surplife BLE Light Entity."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False
    _attr_supported_color_modes: ClassVar[set[ColorMode]] = {ColorMode.RGB}
    _attr_color_mode = ColorMode.RGB

    def __init__(self, device: SurplifeBLEDevice, name: str) -> None:
        """Initialize the light entity."""
        super().__init__()
        self._device = device
        normalized_mac = dr.format_mac(device.address)
        self._attr_unique_id = normalized_mac
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, normalized_mac)},
            connections={(dr.CONNECTION_BLUETOOTH, normalized_mac)},
            name=name,
            manufacturer="Surplife",
        )

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        return self._device.available

    @property
    def assumed_state(self) -> bool:
        """Return True if unable to access real-time notification state."""
        return not self._device.is_connected

    @property
    def is_on(self) -> bool | None:
        """Return True if light is on, False if off, or None if unknown."""
        return self._device.is_on

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        """Return the RGB color value."""
        return self._device.rgb_color

    @property
    def brightness(self) -> int | None:
        """Return the brightness value (0-255)."""
        return self._device.brightness

    async def async_added_to_hass(self) -> None:
        """Restore prior state and subscribe to live device updates."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None:
            restored_on: bool | None = None
            if last_state.state == STATE_ON:
                restored_on = True
            elif last_state.state == STATE_OFF:
                restored_on = False
            self._device.restore_state(
                is_on=restored_on,
                rgb_color=last_state.attributes.get(ATTR_RGB_COLOR),
                brightness=last_state.attributes.get(ATTR_BRIGHTNESS),
            )
        self.async_on_remove(self._device.register_callback(self._handle_device_update))

    @callback
    def _handle_device_update(self) -> None:
        """Push updated device state to Home Assistant."""
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the light on."""
        rgb = kwargs.get(ATTR_RGB_COLOR)
        brightness = kwargs.get(ATTR_BRIGHTNESS)
        await self._device.async_turn_on(rgb_color=rgb, brightness=brightness)

    async def async_turn_off(self, **_kwargs: Any) -> None:
        """Turn the light off."""
        await self._device.async_turn_off()
