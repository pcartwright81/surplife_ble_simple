"""BLE connection and state controller for Surplife lights."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.exc import BleakError
from bleak_retry_connector import (
    BleakClientWithServiceCache,
    BleakNotFoundError,
    establish_connection,
)
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothCallbackMatcher,
    BluetoothChange,
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .const import (
    CMD_OFF,
    CMD_ON,
    GATT_WRITE_TIMEOUT,
    INITIAL_RECONNECT_DELAY,
    MAX_RECONNECT_DELAY,
    NOTIFY_UUID,
    POKE_COMMAND,
    WRITE_UUID,
)
from .protocol import (
    RGBColor,
    build_rgb_command,
    parse_status_notification,
    scale_rgb_by_brightness,
    validate_brightness,
    validate_rgb,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)


class SurplifeBLEDevice:
    """Manages persistent BLE connection, notifications, and commands."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        address: str,
    ) -> None:
        """Initialize the BLE device controller."""
        self._hass = hass
        self._entry = config_entry
        self._address = address.upper()

        self._client: BleakClientWithServiceCache | None = None
        self._connect_lock = asyncio.Lock()
        self._operation_lock = asyncio.Lock()
        self._shutting_down = False

        self._connect_task: asyncio.Task[None] | None = None
        self._reconnect_task: asyncio.Task[None] | None = None
        self._backoff = INITIAL_RECONNECT_DELAY
        self._unsub_adv: Callable[[], None] | None = None
        self._callbacks: list[Callable[[], None]] = []

        self._is_on: bool | None = None
        self._rgb_color: RGBColor = (255, 255, 255)
        self._brightness: int = 255

    @property
    def address(self) -> str:
        """Return the uppercase BLE MAC address."""
        return self._address

    @property
    def is_connected(self) -> bool:
        """Return True when actively connected to the BLE peripheral."""
        return self._client is not None and self._client.is_connected

    @property
    def available(self) -> bool:
        """Return True if connected or currently visible to a connectable adapter."""
        return self.is_connected or bluetooth.async_address_present(
            self._hass, self._address, connectable=True
        )

    @property
    def is_on(self) -> bool | None:
        """Return current power state, or None if not yet known."""
        return self._is_on

    @property
    def rgb_color(self) -> RGBColor:
        """Return the last known unscaled RGB color."""
        return self._rgb_color

    @property
    def brightness(self) -> int:
        """Return the last known brightness (0-255)."""
        return self._brightness

    @callback
    def register_callback(
        self, update_callback: Callable[[], None]
    ) -> Callable[[], None]:
        """Register a listener invoked whenever device state or connectivity changes."""
        self._callbacks.append(update_callback)

        @callback
        def _remove() -> None:
            if update_callback in self._callbacks:
                self._callbacks.remove(update_callback)

        return _remove

    @callback
    def _notify_callbacks(self) -> None:
        """Notify all registered entity listeners."""
        if self._shutting_down:
            return
        for update_callback in list(self._callbacks):
            update_callback()

    def start(self) -> None:
        """Register advertisement callbacks and begin initial connection."""
        if self._shutting_down:
            return

        self._unsub_adv = bluetooth.async_register_callback(
            self._hass,
            self._on_advertisement,
            BluetoothCallbackMatcher(address=self._address, connectable=True),
            BluetoothScanningMode.PASSIVE,
        )
        self._start_connect_task()

    @callback
    def _start_connect_task(self) -> None:
        """Launch a single background connect attempt if one is not already running."""
        if self._shutting_down:
            return
        if self._connect_task and not self._connect_task.done():
            return
        self._connect_task = self._entry.async_create_background_task(
            self._hass,
            self._async_connect_background(),
            f"surplife_connect_{self._address}",
        )

    @callback
    def _on_advertisement(
        self,
        service_info: BluetoothServiceInfoBleak,
        change: BluetoothChange,
    ) -> None:
        """Handle BLE advertisement updates to recover quickly when device powers on."""
        if self._shutting_down:
            return

        self._notify_callbacks()
        if not self.is_connected:
            self._backoff = INITIAL_RECONNECT_DELAY
            if self._reconnect_task and not self._reconnect_task.done():
                self._reconnect_task.cancel()
            self._start_connect_task()

    async def async_shutdown(self) -> None:
        """Cancel all background tasks and cleanly disconnect from the device."""
        self._shutting_down = True

        if self._unsub_adv is not None:
            self._unsub_adv()
            self._unsub_adv = None

        tasks = [
            task
            for task in (self._connect_task, self._reconnect_task)
            if task is not None and not task.done()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        self._connect_task = None
        self._reconnect_task = None

        async with self._connect_lock:
            client, self._client = self._client, None
            if client is not None:
                await self._async_safe_disconnect(client)

    async def _async_connect_background(self) -> None:
        """Attempt connection in background and schedule exponential backoff on error."""
        try:
            await self._async_connect()
        except asyncio.CancelledError:
            raise
        except (BleakError, TimeoutError, OSError) as err:
            _LOGGER.warning("Failed to connect to %s: %s", self._address, err)
            self._schedule_reconnect()

    async def _async_connect(self) -> BleakClientWithServiceCache:
        """Establish a serialized BLE connection and subscribe to notifications."""
        async with self._connect_lock:
            if self._shutting_down:
                raise BleakError("Device controller is shutting down")

            if self._client and self._client.is_connected:
                return self._client

            ble_device = bluetooth.async_ble_device_from_address(
                self._hass, self._address, connectable=True
            )
            if not ble_device:
                raise BleakNotFoundError(f"Device {self._address} not found")

            _LOGGER.debug("Connecting to %s", self._address)
            client = await establish_connection(
                BleakClientWithServiceCache,
                ble_device,
                self._address,
                disconnected_callback=self._on_disconnect,
                ble_device_callback=lambda: bluetooth.async_ble_device_from_address(
                    self._hass, self._address, connectable=True
                ),
            )

            if self._shutting_down:
                await self._async_safe_disconnect(client)
                raise BleakError("Device controller shut down during connect")

            try:
                await client.start_notify(NOTIFY_UUID, self._handle_notification)
                _LOGGER.debug("Subscribed to notifications on %s", NOTIFY_UUID)

                async with asyncio.timeout(GATT_WRITE_TIMEOUT):
                    await client.write_gatt_char(
                        WRITE_UUID, POKE_COMMAND, response=True
                    )
                _LOGGER.debug("Sent poke command to %s", self._address)
            except BaseException:
                await self._async_safe_disconnect(client)
                raise

            self._client = client
            self._backoff = INITIAL_RECONNECT_DELAY
            _LOGGER.info("Connected to %s", self._address)
            self._notify_callbacks()
            return client

    async def _async_safe_disconnect(self, client: BleakClient) -> None:
        """Best-effort disconnect that never raises BLE or timeout errors."""
        if not client.is_connected:
            return
        try:
            async with asyncio.timeout(GATT_WRITE_TIMEOUT):
                await client.stop_notify(NOTIFY_UUID)
        except (BleakError, TimeoutError, OSError):
            pass
        try:
            async with asyncio.timeout(GATT_WRITE_TIMEOUT):
                await client.disconnect()
        except (BleakError, TimeoutError, OSError):
            pass

    async def _async_invalidate_client(self, client: BleakClient) -> None:
        """Clear and disconnect a failing client instance."""
        async with self._connect_lock:
            if self._client is client:
                self._client = None
        await self._async_safe_disconnect(client)
        self._notify_callbacks()

    @callback
    def _on_disconnect(self, client: BleakClient) -> None:
        """Handle BLE disconnect callback, ignoring stale client instances."""
        if client is not self._client:
            return

        _LOGGER.warning("Disconnected from %s", self._address)
        self._client = None
        if not self._shutting_down:
            self._notify_callbacks()
            self._schedule_reconnect()

    @callback
    def _schedule_reconnect(self) -> None:
        """Schedule a reconnection attempt with bounded exponential backoff."""
        if self._shutting_down:
            return
        if self._reconnect_task and not self._reconnect_task.done():
            return

        delay = self._backoff
        self._backoff = min(self._backoff * 2, MAX_RECONNECT_DELAY)

        async def _reconnect() -> None:
            await asyncio.sleep(delay)
            if not self._shutting_down:
                await self._async_connect_background()

        self._reconnect_task = self._entry.async_create_background_task(
            self._hass,
            _reconnect(),
            f"surplife_reconnect_{self._address}",
        )
        _LOGGER.debug("Scheduled reconnect to %s in %.1f seconds", self._address, delay)

    @callback
    def _handle_notification(
        self, sender: BleakGATTCharacteristic, data: bytearray
    ) -> None:
        """Handle incoming BLE notifications."""
        if self._shutting_down:
            return

        _LOGGER.debug("Received notification from %s: %s", self._address, data.hex())
        new_state = parse_status_notification(data)
        if new_state is not None and self._is_on != new_state:
            self._is_on = new_state
            _LOGGER.info(
                "Device %s state updated: %s",
                self._address,
                "ON" if new_state else "OFF",
            )
            self._notify_callbacks()

    async def _async_send_command(self, packet: bytes) -> None:
        """Send a raw command with serialization, timeout, and one reconnect retry."""
        async with self._operation_lock:
            last_error: Exception | None = None
            for attempt in range(2):
                try:
                    client = await self._async_connect()
                except (BleakError, TimeoutError, OSError) as err:
                    last_error = err
                    _LOGGER.warning(
                        "Connect failed before command for %s (attempt %d/2): %s",
                        self._address,
                        attempt + 1,
                        err,
                    )
                    if attempt == 1:
                        break
                    continue

                try:
                    async with asyncio.timeout(GATT_WRITE_TIMEOUT):
                        await client.write_gatt_char(WRITE_UUID, packet, response=True)
                    _LOGGER.debug("Sent command to %s: %s", self._address, packet.hex())
                    return
                except (BleakError, TimeoutError, OSError) as err:
                    last_error = err
                    _LOGGER.warning(
                        "GATT write failed for %s (attempt %d/2): %s",
                        self._address,
                        attempt + 1,
                        err,
                    )
                    await self._async_invalidate_client(client)

            self._schedule_reconnect()
            raise HomeAssistantError(
                f"Failed to send command to {self._address}: {last_error}"
            ) from last_error

    async def async_turn_on(
        self,
        rgb_color: RGBColor | None = None,
        brightness: int | None = None,
    ) -> None:
        """Turn the light on, optionally updating RGB color and/or brightness."""
        if rgb_color is not None or brightness is not None:
            try:
                target_rgb = (
                    validate_rgb(rgb_color)
                    if rgb_color is not None
                    else self._rgb_color
                )
                target_brightness = (
                    validate_brightness(brightness)
                    if brightness is not None
                    else self._brightness
                )
            except (TypeError, ValueError) as err:
                raise HomeAssistantError(f"Invalid light parameters: {err}") from err

            scaled_rgb = scale_rgb_by_brightness(target_rgb, target_brightness)
            packet = build_rgb_command(scaled_rgb)
            await self._async_send_command(packet)

            self._rgb_color = target_rgb
            self._brightness = target_brightness
            self._is_on = True
            self._notify_callbacks()
        else:
            await self._async_send_command(CMD_ON)
            self._is_on = True
            self._notify_callbacks()

    async def async_turn_off(self) -> None:
        """Turn the light off."""
        await self._async_send_command(CMD_OFF)
        self._is_on = False
        self._notify_callbacks()
