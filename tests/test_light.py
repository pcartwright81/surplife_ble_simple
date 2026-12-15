"""Tests for SurplifeBLELight entity and integration entry lifecycle."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.components.light import ATTR_BRIGHTNESS, ATTR_RGB_COLOR, ColorMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS
from homeassistant.helpers import device_registry as dr

from custom_components.surplife_ble_simple import (
    async_setup_entry,
    async_unload_entry,
)
from custom_components.surplife_ble_simple.const import DOMAIN
from custom_components.surplife_ble_simple.device import SurplifeBLEDevice
from custom_components.surplife_ble_simple.light import (
    SurplifeBLELight,
)
from custom_components.surplife_ble_simple.light import (
    async_setup_entry as async_setup_light_entry,
)


def test_light_entity_metadata_and_defaults() -> None:
    """Light entity has proper HA naming, push polling disabled, and normalized IDs."""
    hass = MagicMock()
    entry: ConfigEntry[Any] = ConfigEntry(
        data={CONF_ADDRESS: "AA:BB:CC:DD:EE:FF"}, title="Desk Strip"
    )
    device = SurplifeBLEDevice(hass, entry, "AA:BB:CC:DD:EE:FF")
    entity = SurplifeBLELight(device, "Desk Strip")

    assert entity._attr_has_entity_name is True
    assert entity._attr_name is None
    assert entity._attr_should_poll is False
    assert entity._attr_supported_color_modes == {ColorMode.RGB}
    assert entity._attr_color_mode == ColorMode.RGB
    assert entity._attr_unique_id == "aa:bb:cc:dd:ee:ff"
    assert entity._attr_device_info["identifiers"] == {(DOMAIN, "aa:bb:cc:dd:ee:ff")}
    assert entity._attr_device_info["connections"] == {
        (dr.CONNECTION_BLUETOOTH, "aa:bb:cc:dd:ee:ff")
    }
    assert entity.is_on is None
    assert entity.brightness == 255
    assert entity.rgb_color == (255, 255, 255)
    assert entity.assumed_state is True


def test_light_entity_delegates_commands_and_subscribes_updates() -> None:
    """Turn on/off forwards RGB/brightness and device updates trigger state write."""

    async def _run() -> None:
        hass = MagicMock()
        entry: ConfigEntry[Any] = ConfigEntry(
            data={CONF_ADDRESS: "AA:BB:CC:DD:EE:FF"}, title="Desk Strip"
        )
        device = SurplifeBLEDevice(hass, entry, "AA:BB:CC:DD:EE:FF")
        device.async_turn_on = AsyncMock()  # type: ignore[method-assign]
        device.async_turn_off = AsyncMock()  # type: ignore[method-assign]
        entry.runtime_data = device

        added: list[SurplifeBLELight] = []
        await async_setup_light_entry(hass, entry, added.extend)
        assert len(added) == 1
        entity = added[0]
        entity.async_write_ha_state = MagicMock()

        await entity.async_added_to_hass()
        device._notify_callbacks()
        entity.async_write_ha_state.assert_called_once()

        await entity.async_turn_on(
            **{ATTR_RGB_COLOR: (10, 20, 30), ATTR_BRIGHTNESS: 120}
        )
        device.async_turn_on.assert_awaited_once_with(
            rgb_color=(10, 20, 30), brightness=120
        )

        await entity.async_turn_off()
        device.async_turn_off.assert_awaited_once()

    asyncio.run(_run())


def test_light_entity_restores_last_state_safely() -> None:
    """Entity restores valid prior power, RGB, and brightness without crashing on bad data."""

    async def _run() -> None:
        hass = MagicMock()
        entry: ConfigEntry[Any] = ConfigEntry(
            data={CONF_ADDRESS: "AA:BB:CC:DD:EE:FF"}, title="Desk Strip"
        )
        device = SurplifeBLEDevice(hass, entry, "AA:BB:CC:DD:EE:FF")
        entity = SurplifeBLELight(device, "Desk Strip")
        entity._last_state = MagicMock(
            state="on",
            attributes={ATTR_RGB_COLOR: [255, 64, 0], ATTR_BRIGHTNESS: 120},
        )

        await entity.async_added_to_hass()
        assert entity.is_on is True
        assert entity.rgb_color == (255, 64, 0)
        assert entity.brightness == 120

        # Corrupted persisted state is ignored safely
        device2 = SurplifeBLEDevice(hass, entry, "AA:BB:CC:DD:EE:FF")
        entity2 = SurplifeBLELight(device2, "Desk Strip")
        entity2._last_state = MagicMock(
            state="off",
            attributes={ATTR_RGB_COLOR: "bad", ATTR_BRIGHTNESS: 0},
        )
        await entity2.async_added_to_hass()
        assert entity2.is_on is False
        assert entity2.rgb_color == (255, 255, 255)
        assert entity2.brightness == 255

    asyncio.run(_run())


def test_integration_setup_and_unload_wires_runtime_data() -> None:
    """async_setup_entry stores device in runtime_data and unload shuts it down."""

    async def _run() -> None:
        hass = MagicMock()
        hass.bus.async_listen_once = MagicMock(return_value=lambda: None)
        hass.config_entries.async_forward_entry_setups = AsyncMock(return_value=True)
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)

        entry: ConfigEntry[Any] = ConfigEntry(
            data={CONF_ADDRESS: "AA:BB:CC:DD:EE:FF"}, title="Desk Strip"
        )

        with patch.object(SurplifeBLEDevice, "start") as mock_start:
            assert await async_setup_entry(hass, entry) is True
            assert isinstance(entry.runtime_data, SurplifeBLEDevice)
            mock_start.assert_called_once()
            assert len(entry._unload_callbacks) == 2

            assert await async_unload_entry(hass, entry) is True
            hass.config_entries.async_unload_platforms.assert_awaited_once()
            assert entry.runtime_data._shutting_down is True

    asyncio.run(_run())


def test_integration_setup_rejects_missing_address() -> None:
    """Missing or blank CONF_ADDRESS raises ConfigEntryError."""
    from homeassistant.exceptions import ConfigEntryError

    async def _run() -> None:
        hass = MagicMock()
        entry: ConfigEntry[Any] = ConfigEntry(data={}, title="Broken")
        try:
            await async_setup_entry(hass, entry)
        except ConfigEntryError:
            return
        raise AssertionError("Expected ConfigEntryError")

    asyncio.run(_run())
