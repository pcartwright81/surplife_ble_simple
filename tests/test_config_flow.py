"""Tests for Surplife BLE Simple config flow."""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import AbortFlow
from homeassistant.const import CONF_ADDRESS

from custom_components.surplife_ble_simple.config_flow import ConfigFlow
from custom_components.surplife_ble_simple.const import SERVICE_UUID


def _make_flow(configured_ids: set[str] | None = None) -> ConfigFlow:
    flow = ConfigFlow()
    flow.hass = MagicMock()
    flow.context = {}
    flow._configured_ids = set(configured_ids or set())
    return flow


def test_user_flow_filters_devices_and_does_not_log_unrelated_ble(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """User step discovers matching Surplife devices without logging unrelated BLE."""

    async def _run() -> None:
        unrelated = BluetoothServiceInfoBleak(
            name="Personal iPhone",
            address="11:22:33:44:55:66",
            service_uuids=["0000180f-0000-1000-8000-00805f9b34fb"],
            manufacturer_data={76: b"\x01\x02secret"},
        )
        surplife = BluetoothServiceInfoBleak(
            name=None,  # Missing advertised name should safely fall back
            address="AA:BB:CC:DD:EE:FF",
            service_uuids=[SERVICE_UUID.upper()],
        )

        flow = _make_flow()
        with (
            caplog.at_level(logging.DEBUG),
            patch(
                "custom_components.surplife_ble_simple.config_flow.bluetooth.async_discovered_service_info",
                return_value=[unrelated, surplife],
            ),
        ):
            form = await flow.async_step_user()
            assert form["type"] == "form"
            assert form["step_id"] == "user"
            assert "Personal iPhone" not in caplog.text
            assert "11:22:33:44:55:66" not in caplog.text

            result = await flow.async_step_user(
                user_input={CONF_ADDRESS: "aa:bb:cc:dd:ee:ff"}
            )
            assert result["type"] == "create_entry"
            assert result["title"] == "Surplife EE:FF"
            assert result["data"] == {CONF_ADDRESS: "AA:BB:CC:DD:EE:FF"}
            assert flow._unique_id == "aa:bb:cc:dd:ee:ff"

    asyncio.run(_run())


def test_user_flow_aborts_when_no_unconfigured_devices() -> None:
    """User step aborts cleanly when all matching devices are already configured."""

    async def _run() -> None:
        surplife = BluetoothServiceInfoBleak(
            name="Living Room",
            address="AA:BB:CC:DD:EE:FF",
            service_uuids=[SERVICE_UUID],
        )
        # Configured ID stored in lowercase vs advertisement in uppercase
        flow = _make_flow(configured_ids={"aa:bb:cc:dd:ee:ff"})
        with patch(
            "custom_components.surplife_ble_simple.config_flow.bluetooth.async_discovered_service_info",
            return_value=[surplife],
        ):
            result = await flow.async_step_user()
            assert result == {"type": "abort", "reason": "no_devices_found"}

    asyncio.run(_run())


def test_bluetooth_auto_discovery_flow() -> None:
    """Automatic Bluetooth discovery prompts for confirmation and creates entry."""

    async def _run() -> None:
        info = BluetoothServiceInfoBleak(
            name="Bedroom Bulb",
            address="aa:bb:cc:dd:ee:01",
            service_uuids=[SERVICE_UUID],
        )
        flow = _make_flow()
        form = await flow.async_step_bluetooth(info)
        assert form["type"] == "form"
        assert form["step_id"] == "bluetooth_confirm"
        assert form["description_placeholders"] == {"name": "Bedroom Bulb"}

        result = await flow.async_step_bluetooth_confirm(user_input={})
        assert result["type"] == "create_entry"
        assert result["title"] == "Bedroom Bulb"
        assert result["data"] == {CONF_ADDRESS: "AA:BB:CC:DD:EE:01"}

    asyncio.run(_run())


def test_bluetooth_discovery_aborts_if_already_configured() -> None:
    """Automatic discovery aborts when normalized MAC is already configured."""

    async def _run() -> None:
        info = BluetoothServiceInfoBleak(
            name="Bedroom Bulb",
            address="AA:BB:CC:DD:EE:01",
            service_uuids=[SERVICE_UUID],
        )
        flow = _make_flow(configured_ids={"aa:bb:cc:dd:ee:01"})
        with pytest.raises(AbortFlow, match="already_configured"):
            await flow.async_step_bluetooth(info)

    asyncio.run(_run())
