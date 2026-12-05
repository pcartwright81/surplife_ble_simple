"""Tests for SurplifeBLEDevice concurrency, leaks, backoff, and command handling."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from bleak.exc import BleakError
from homeassistant.components.bluetooth import (
    BluetoothChange,
    BluetoothServiceInfoBleak,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import HomeAssistantError

from custom_components.surplife_ble_simple.const import (
    CMD_OFF,
    CMD_ON,
    INITIAL_RECONNECT_DELAY,
    NOTIFY_UUID,
    POKE_COMMAND,
    WRITE_UUID,
)
from custom_components.surplife_ble_simple.device import SurplifeBLEDevice
from custom_components.surplife_ble_simple.protocol import build_rgb_command


class FakeBleakClient:
    """Minimal fake BleakClient recording all GATT operations."""

    def __init__(self, *, disconnect_cb: Any = None) -> None:
        self.is_connected = True
        self.disconnect_cb = disconnect_cb
        self.writes: list[tuple[str, bytes, bool]] = []
        self.notify_callbacks: dict[str, Any] = {}
        self.disconnect_calls = 0
        self.stop_notify_calls = 0
        self.fail_start_notify: Exception | None = None
        self.fail_writes: list[Exception | None] = []
        self.write_delay: float = 0.0

    async def start_notify(self, uuid: str, cb: Any) -> None:
        if self.fail_start_notify:
            raise self.fail_start_notify
        self.notify_callbacks[uuid] = cb

    async def stop_notify(self, uuid: str) -> None:
        self.stop_notify_calls += 1
        self.notify_callbacks.pop(uuid, None)

    async def write_gatt_char(
        self, uuid: str, data: bytes | bytearray, response: bool = True
    ) -> None:
        if self.write_delay:
            await asyncio.sleep(self.write_delay)
        if self.fail_writes:
            exc = self.fail_writes.pop(0)
            if exc is not None:
                raise exc
        self.writes.append((uuid, bytes(data), response))

    async def disconnect(self) -> None:
        self.disconnect_calls += 1
        self.is_connected = False


def _make_device(address: str = "aa:bb:cc:dd:ee:ff") -> SurplifeBLEDevice:
    hass = MagicMock()
    entry: ConfigEntry[Any] = ConfigEntry(data={"address": address}, title="Lamp")
    return SurplifeBLEDevice(hass, entry, address)


def test_concurrent_connect_is_serialized_and_does_not_leak() -> None:
    """Simultaneous connect calls only establish a single BLE connection."""

    async def _run() -> None:
        device = _make_device()
        created_clients: list[FakeBleakClient] = []

        async def fake_establish(*args: Any, **kwargs: Any) -> FakeBleakClient:
            await asyncio.sleep(0.02)
            client = FakeBleakClient(disconnect_cb=kwargs.get("disconnected_callback"))
            created_clients.append(client)
            return client

        with (
            patch(
                "custom_components.surplife_ble_simple.device.bluetooth.async_ble_device_from_address",
                return_value=MagicMock(),
            ),
            patch(
                "custom_components.surplife_ble_simple.device.establish_connection",
                side_effect=fake_establish,
            ),
        ):
            results = await asyncio.gather(
                device._async_connect(),
                device._async_connect(),
                device._async_connect(),
            )
            assert len(created_clients) == 1
            assert results[0] is results[1] is results[2] is created_clients[0]
            assert created_clients[0].writes == [(WRITE_UUID, POKE_COMMAND, True)]
            await device.async_shutdown()
            assert created_clients[0].disconnect_calls == 1

    asyncio.run(_run())


def test_partial_init_failure_disconnects_client() -> None:
    """Failure in start_notify or poke disconnects the newly opened client."""

    async def _run() -> None:
        device = _make_device()
        client = FakeBleakClient()
        client.fail_start_notify = BleakError("notify failed")

        with (
            patch(
                "custom_components.surplife_ble_simple.device.bluetooth.async_ble_device_from_address",
                return_value=MagicMock(),
            ),
            patch(
                "custom_components.surplife_ble_simple.device.establish_connection",
                return_value=client,
            ),
        ):
            with pytest.raises(BleakError, match="notify failed"):
                await device._async_connect()

            assert client.disconnect_calls == 1
            assert not device.is_connected

    asyncio.run(_run())


def test_shutdown_cancels_inflight_connect_and_disconnects() -> None:
    """Shutdown during an in-flight connect cleanly disconnects without leaking."""

    async def _run() -> None:
        device = _make_device()
        connect_started = asyncio.Event()
        release_connect = asyncio.Event()
        client = FakeBleakClient()

        async def slow_establish(*args: Any, **kwargs: Any) -> FakeBleakClient:
            connect_started.set()
            await release_connect.wait()
            return client

        with (
            patch(
                "custom_components.surplife_ble_simple.device.bluetooth.async_ble_device_from_address",
                return_value=MagicMock(),
            ),
            patch(
                "custom_components.surplife_ble_simple.device.establish_connection",
                side_effect=slow_establish,
            ),
            patch(
                "custom_components.surplife_ble_simple.device.bluetooth.async_register_callback",
                return_value=lambda: None,
            ),
        ):
            device.start()
            await connect_started.wait()
            release_connect.set()
            await device.async_shutdown()
            assert not device.is_connected
            assert device._connect_task is None
            assert device._reconnect_task is None

    asyncio.run(_run())


def test_stale_disconnect_callback_does_not_drop_new_client() -> None:
    """A delayed disconnect callback from an old client must be ignored."""

    async def _run() -> None:
        device = _make_device()
        old_client = FakeBleakClient()
        new_client = FakeBleakClient()

        with (
            patch(
                "custom_components.surplife_ble_simple.device.bluetooth.async_ble_device_from_address",
                return_value=MagicMock(),
            ),
            patch(
                "custom_components.surplife_ble_simple.device.establish_connection",
                return_value=new_client,
            ),
        ):
            await device._async_connect()
            assert device.is_connected

            # Stale disconnect from previous client should have no effect
            device._on_disconnect(old_client)
            assert device.is_connected
            assert device._client is new_client

            await device.async_shutdown()

    asyncio.run(_run())


def test_write_failure_does_not_corrupt_state_and_raises_ha_error() -> None:
    """Failed turn_on/turn_off raises HomeAssistantError and keeps prior state."""

    async def _run() -> None:
        device = _make_device()
        device._is_on = False
        device._rgb_color = (10, 20, 30)

        with (
            patch(
                "custom_components.surplife_ble_simple.device.bluetooth.async_ble_device_from_address",
                return_value=None,
            ),
        ):
            with pytest.raises(HomeAssistantError):
                await device.async_turn_on(rgb_color=(255, 0, 0), brightness=128)

            # State must NOT have been mutated optimistically on failure
            assert device.is_on is False
            assert device.rgb_color == (10, 20, 30)
            assert device.brightness == 255
            await device.async_shutdown()

    asyncio.run(_run())


def test_write_retries_once_after_disconnecting_broken_client() -> None:
    """A transient GATT write failure invalidates the client and succeeds on retry."""

    async def _run() -> None:
        device = _make_device()
        client1 = FakeBleakClient()
        # First write is POKE_COMMAND (succeeds), second write is CMD_ON (fails)
        client1.fail_writes = [None, BleakError("broken pipe")]
        client2 = FakeBleakClient()
        clients = [client1, client2]

        async def fake_establish(*args: Any, **kwargs: Any) -> FakeBleakClient:
            return clients.pop(0)

        with (
            patch(
                "custom_components.surplife_ble_simple.device.bluetooth.async_ble_device_from_address",
                return_value=MagicMock(),
            ),
            patch(
                "custom_components.surplife_ble_simple.device.establish_connection",
                side_effect=fake_establish,
            ),
        ):
            await device.async_turn_on()
            assert client1.disconnect_calls == 1
            assert client2.writes[-1] == (WRITE_UUID, CMD_ON, True)
            assert device.is_on is True
            await device.async_shutdown()

    asyncio.run(_run())


def test_turn_on_rgb_and_brightness_updates_state_and_notifies_listeners() -> None:
    """Changing RGB and brightness sends scaled packet and notifies entity callbacks."""

    async def _run() -> None:
        device = _make_device()
        client = FakeBleakClient()
        updates = 0

        def on_update() -> None:
            nonlocal updates
            updates += 1

        unsub = device.register_callback(on_update)

        with (
            patch(
                "custom_components.surplife_ble_simple.device.bluetooth.async_ble_device_from_address",
                return_value=MagicMock(),
            ),
            patch(
                "custom_components.surplife_ble_simple.device.establish_connection",
                return_value=client,
            ),
        ):
            await device.async_turn_on(rgb_color=(200, 100, 0), brightness=128)
            assert device.is_on is True
            assert device.rgb_color == (200, 100, 0)
            assert device.brightness == 128
            expected_packet = build_rgb_command((100, 50, 0))
            assert client.writes[-1] == (WRITE_UUID, expected_packet, True)
            assert updates >= 2  # connect + turn_on

            await device.async_turn_off()
            assert device.is_on is False
            assert client.writes[-1] == (WRITE_UUID, CMD_OFF, True)

            # Notification updates state
            notify_cb = client.notify_callbacks[NOTIFY_UUID]
            notify_cb(MagicMock(), bytearray([0xA1, 0x00, 0x66, 0x01]))
            assert device.is_on is True

            unsub()
            await device.async_shutdown()

    asyncio.run(_run())


def test_exponential_backoff_and_advertisement_recovery() -> None:
    """Reconnect delay doubles on failure and resets when a BLE advert arrives."""

    async def _run() -> None:
        device = _make_device()
        recorded_delays: list[float] = []
        real_sleep = asyncio.sleep
        hold = asyncio.Event()

        async def fake_sleep(delay: float) -> None:
            recorded_delays.append(delay)
            await hold.wait()

        with (
            patch(
                "custom_components.surplife_ble_simple.device.asyncio.sleep",
                side_effect=fake_sleep,
            ),
            patch(
                "custom_components.surplife_ble_simple.device.bluetooth.async_ble_device_from_address",
                return_value=None,
            ),
        ):
            device._schedule_reconnect()
            await real_sleep(0)
            assert recorded_delays == [INITIAL_RECONNECT_DELAY]
            assert device._backoff == INITIAL_RECONNECT_DELAY * 2

            # Receiving an advertisement resets backoff and cancels sleeping reconnect
            device._on_advertisement(
                BluetoothServiceInfoBleak(name="Lamp", address=device.address),
                BluetoothChange.ADVERTISEMENT,
            )
            assert device._backoff == INITIAL_RECONNECT_DELAY
            await device.async_shutdown()

    asyncio.run(_run())


def test_timeout_error_in_background_connect_schedules_reconnect() -> None:
    """TimeoutError is caught in background connect and does not kill retry loop."""

    async def _run() -> None:
        device = _make_device()

        with (
            patch(
                "custom_components.surplife_ble_simple.device.bluetooth.async_ble_device_from_address",
                return_value=MagicMock(),
            ),
            patch(
                "custom_components.surplife_ble_simple.device.establish_connection",
                side_effect=TimeoutError("BLE connect timed out"),
            ),
        ):
            await device._async_connect_background()
            assert device._reconnect_task is not None
            assert not device._reconnect_task.done()
            await device.async_shutdown()

    asyncio.run(_run())
