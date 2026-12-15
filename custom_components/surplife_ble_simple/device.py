"""BLE connection and state controller for Surplife lights."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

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
    CHANNEL_MAX,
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
    from bleak.backends.device import BLEDevice
    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)


class SurplifeBLEDevice:
    """Manages persistent BLE connection, notifications, and commands."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry[Any],
        address: str,
    ) -> None:
        """Initialize the BLE device controller."""
        normalized_address = address.strip().upper()
        if not normalized_address:
            raise ValueError("BLE device address must be a non-empty string")

        self._hass = hass
        self._entry = config_entry
        self._address = normalized_address

        self._client: BleakClientWithServiceCache | None = None
        self._notify_started = False
        self._connect_lock = asyncio.Lock()
        self._operation_lock = asyncio.Lock()
        self._started = False
        self._shutting_down = False
        self._seen_available = False

        self._connect_task: asyncio.Task[None] | None = None
        self._reconnect_task: asyncio.Task[None] | None = None
        self._backoff = INITIAL_RECONNECT_DELAY
        self._unsub_adv: Callable[[], None] | None = None
        self._unsub_unavailable: Callable[[], None] | None = None
        self._callbacks: list[Callable[[], None]] = []

        self._is_on: bool | None = None
        self._rgb_color: RGBColor = (CHANNEL_MAX, CHANNEL_MAX, CHANNEL_MAX)
        self._brightness: int = CHANNEL_MAX
        self._color_set = False
        self._brightness_set = False

    @property
    def address(self) -> str:
        """Return the uppercase BLE MAC address."""
        return self._address

    @property
    def is_connected(self) -> bool:
        """Return True when actively connected to the BLE peripheral."""
        return self._client is not None and bool(self._client.is_connected)

    @property
    def available(self) -> bool:
        """Return True if connected or currently visible to a connectable adapter."""
        return self.is_connected or bool(
            bluetooth.async_address_present(self._hass, self._address, connectable=True)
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
    def restore_state(
        self,
        *,
        is_on: bool | None = None,
        rgb_color: Sequence[float] | None = None,
        brightness: float | None = None,
    ) -> None:
        """Restore persisted entity state without overriding live device state."""
        if is_on is not None and self._is_on is None:
            self._is_on = is_on
        if rgb_color is not None and not self._color_set:
            try:
                self._rgb_color = validate_rgb(rgb_color)
            except (TypeError, ValueError):
                _LOGGER.debug(
                    "Ignoring invalid restored RGB color for %s: %r",
                    self._address,
                    rgb_color,
                )
        if brightness is not None and not self._brightness_set:
            try:
                restored_brightness = validate_brightness(brightness)
                if restored_brightness > 0:
                    self._brightness = restored_brightness
            except (TypeError, ValueError):
                _LOGGER.debug(
                    "Ignoring invalid restored brightness for %s: %r",
                    self._address,
                    brightness,
                )

    @callback
    def register_callback(
        self, update_callback: Callable[[], None]
    ) -> Callable[[], None]:
        """Register a listener invoked whenever device state or connectivity changes."""
        if update_callback not in self._callbacks:
            self._callbacks.append(update_callback)

        def _remove() -> None:
            if update_callback in self._callbacks:
                self._callbacks.remove(update_callback)

        return _remove

    @callback
    def _notify_callbacks(self) -> None:
        """Notify all registered entity listeners with per-listener error isolation."""
        if self._shutting_down:
            return
        for update_callback in list(self._callbacks):
            try:
                update_callback()
            except Exception:
                _LOGGER.exception(
                    "Error in state update callback for %s", self._address
                )

    def start(self) -> None:
        """Register Bluetooth callbacks and begin initial connection."""
        if self._shutting_down or self._started:
            return
        self._started = True
        self._seen_available = bool(
            bluetooth.async_address_present(self._hass, self._address, connectable=True)
        )

        self._unsub_adv = bluetooth.async_register_callback(
            self._hass,
            self._on_advertisement,
            BluetoothCallbackMatcher(address=self._address, connectable=True),
            BluetoothScanningMode.PASSIVE,
        )
        self._unsub_unavailable = bluetooth.async_track_unavailable(
            self._hass,
            self._on_unavailable,
            self._address,
            connectable=True,
        )
        self._start_connect_task()

    @callback
    def _async_get_ble_device(self) -> BLEDevice | None:
        """Look up the latest connectable BLEDevice from Home Assistant."""
        ble_device: BLEDevice | None = bluetooth.async_ble_device_from_address(
            self._hass, self._address, connectable=True
        )
        return ble_device

    @callback
    def _cancel_reconnect_task(self) -> None:
        """Cancel any pending reconnect backoff sleep task."""
        if self._reconnect_task is not None and not self._reconnect_task.done():
            self._reconnect_task.cancel()
        self._reconnect_task = None

    @callback
    def _start_connect_task(self) -> None:
        """Launch a single background connect attempt if one is not already running."""
        if self._shutting_down or self.is_connected:
            return
        if self._connect_task is not None and not self._connect_task.done():
            return
        self._connect_task = self._entry.async_create_background_task(
            self._hass,
            self._async_connect_background(),
            f"surplife_connect_{self._address}",
        )

    @callback
    def _on_advertisement(
        self,
        _service_info: BluetoothServiceInfoBleak,
        _change: BluetoothChange,
    ) -> None:
        """Handle BLE advertisements to recover quickly after unavailability."""
        if self._shutting_down:
            return

        was_available = self._seen_available
        self._seen_available = True
        if not was_available:
            self._notify_callbacks()

        if self.is_connected:
            return

        if not was_available:
            self._backoff = INITIAL_RECONNECT_DELAY
            self._cancel_reconnect_task()
            self._start_connect_task()
        elif self._reconnect_task is None or self._reconnect_task.done():
            self._start_connect_task()

    @callback
    def _on_unavailable(self, _service_info: BluetoothServiceInfoBleak) -> None:
        """Handle Home Assistant notification that the device left BLE range."""
        if self._shutting_down:
            return

        was_available = self._seen_available
        self._seen_available = False
        if was_available and not self.is_connected:
            self._notify_callbacks()

    async def async_shutdown(self) -> None:
        """Cancel all background tasks and cleanly disconnect from the device."""
        self._shutting_down = True
        self._started = False

        if self._unsub_adv is not None:
            self._unsub_adv()
            self._unsub_adv = None

        if self._unsub_unavailable is not None:
            self._unsub_unavailable()
            self._unsub_unavailable = None

        tasks = [
            task
            for task in (self._connect_task, self._reconnect_task)
            if task is not None and not task.done()
        ]
        self._connect_task = None
        self._reconnect_task = None

        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        async with self._connect_lock:
            client, self._client = self._client, None
            notify_started, self._notify_started = self._notify_started, False
            if client is not None:
                await self._async_safe_disconnect(client, stop_notify=notify_started)

    async def _async_connect_background(self) -> None:
        """Connect in background and schedule exponential backoff on error."""
        try:
            await self._async_connect()
        except asyncio.CancelledError:
            raise
        except (BleakError, TimeoutError, OSError) as err:
            if self._shutting_down:
                return
            _LOGGER.warning("Failed to connect to %s: %s", self._address, err)
            self._schedule_reconnect()
        finally:
            if self._connect_task is asyncio.current_task():
                self._connect_task = None

    async def _async_connect(self) -> BleakClientWithServiceCache:
        """Establish a serialized BLE connection and subscribe to notifications."""
        async with self._connect_lock:
            if self._shutting_down:
                raise BleakError("Device controller is shutting down")

            if self._client is not None and self._client.is_connected:
                return self._client

            ble_device = self._async_get_ble_device()
            if not ble_device:
                self._seen_available = False
                raise BleakNotFoundError(f"Device {self._address} not found")

            _LOGGER.debug("Connecting to %s", self._address)
            client = await establish_connection(
                BleakClientWithServiceCache,
                ble_device,
                self._address,
                disconnected_callback=self._on_disconnect,
                ble_device_callback=self._async_get_ble_device,
            )

            notify_started = False
            try:
                if self._shutting_down:
                    raise BleakError("Device controller shut down during connect")

                async with asyncio.timeout(GATT_WRITE_TIMEOUT):
                    await client.start_notify(NOTIFY_UUID, self._handle_notification)
                notify_started = True
                _LOGGER.debug("Subscribed to notifications on %s", NOTIFY_UUID)

                async with asyncio.timeout(GATT_WRITE_TIMEOUT):
                    await client.write_gatt_char(
                        WRITE_UUID, POKE_COMMAND, response=True
                    )
                _LOGGER.debug("Sent poke command to %s", self._address)
            except BaseException:
                await self._async_safe_disconnect(client, stop_notify=notify_started)
                raise

            self._client = client
            self._notify_started = notify_started
            self._seen_available = True
            self._backoff = INITIAL_RECONNECT_DELAY
            self._cancel_reconnect_task()
            _LOGGER.info("Connected to %s", self._address)

        self._notify_callbacks()
        return client

    async def _async_safe_disconnect(
        self, client: BleakClient, *, stop_notify: bool = True
    ) -> None:
        """Best-effort disconnect that never raises BLE or timeout errors."""
        if not client.is_connected:
            return
        if stop_notify:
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
        """Clear and disconnect a failing client while holding the connect lock."""
        cleared = False
        async with self._connect_lock:
            notify_started = True
            if self._client is client:
                self._client = None
                notify_started = self._notify_started
                self._notify_started = False
                cleared = True
            await self._async_safe_disconnect(client, stop_notify=notify_started)
        if cleared:
            self._notify_callbacks()

    @callback
    def _on_disconnect(self, client: BleakClient) -> None:
        """Handle BLE disconnect callback, ignoring stale client instances."""
        if client is not self._client:
            return

        _LOGGER.warning("Disconnected from %s", self._address)
        self._client = None
        self._notify_started = False
        if not self._shutting_down:
            self._notify_callbacks()
            self._schedule_reconnect()

    @callback
    def _schedule_reconnect(self) -> None:
        """Schedule a reconnection attempt with bounded exponential backoff."""
        if self._shutting_down or self.is_connected:
            return
        if self._reconnect_task is not None and not self._reconnect_task.done():
            return

        delay = self._backoff
        self._backoff = min(self._backoff * 2, MAX_RECONNECT_DELAY)

        async def _reconnect() -> None:
            try:
                await asyncio.sleep(delay)
            finally:
                if self._reconnect_task is asyncio.current_task():
                    self._reconnect_task = None
            if not self._shutting_down and not self.is_connected:
                self._start_connect_task()

        self._reconnect_task = self._entry.async_create_background_task(
            self._hass,
            _reconnect(),
            f"surplife_reconnect_{self._address}",
        )
        _LOGGER.debug("Scheduled reconnect to %s in %.1f seconds", self._address, delay)

    @callback
    def _handle_notification(
        self, _sender: BleakGATTCharacteristic, data: bytearray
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

    async def _async_send_command_locked(self, packet: bytes) -> None:
        """Send a raw command with timeout and one reconnect retry (lock held)."""
        if self._shutting_down:
            raise HomeAssistantError(f"Device {self._address} is shutting down")

        last_error: Exception | None = None
        for attempt in range(2):
            if self._shutting_down:
                raise HomeAssistantError(f"Device {self._address} is shutting down")

            try:
                client = await self._async_connect()
            except BleakNotFoundError as err:
                last_error = err
                _LOGGER.warning(
                    "Device %s not found before command: %s", self._address, err
                )
                break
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
            except (BleakError, TimeoutError, OSError) as err:
                last_error = err
                _LOGGER.warning(
                    "GATT write failed for %s (attempt %d/2): %s",
                    self._address,
                    attempt + 1,
                    err,
                )
                await self._async_invalidate_client(client)
            else:
                _LOGGER.debug("Sent command to %s: %s", self._address, packet.hex())
                return

        if not self._shutting_down:
            self._schedule_reconnect()
        raise HomeAssistantError(
            f"Failed to send command to {self._address}: {last_error}"
        ) from last_error

    async def async_turn_on(
        self,
        rgb_color: Sequence[float] | None = None,
        brightness: float | None = None,
    ) -> None:
        """Turn the light on, optionally updating RGB color and/or brightness."""
        validated_rgb: RGBColor | None = None
        validated_brightness: int | None = None
        try:
            if rgb_color is not None:
                validated_rgb = validate_rgb(rgb_color)
            if brightness is not None:
                validated_brightness = validate_brightness(brightness)
        except (TypeError, ValueError) as err:
            raise HomeAssistantError(f"Invalid light parameters: {err}") from err

        async with self._operation_lock:
            if validated_brightness == 0:
                await self._async_send_command_locked(CMD_OFF)
                self._is_on = False
            elif validated_rgb is not None or validated_brightness is not None:
                target_rgb = (
                    validated_rgb if validated_rgb is not None else self._rgb_color
                )
                target_brightness = (
                    validated_brightness
                    if validated_brightness is not None
                    else self._brightness
                )
                scaled_rgb = scale_rgb_by_brightness(target_rgb, target_brightness)
                packet = build_rgb_command(scaled_rgb)
                await self._async_send_command_locked(packet)

                self._rgb_color = target_rgb
                self._brightness = target_brightness
                self._color_set = True
                self._brightness_set = True
                self._is_on = True
            else:
                await self._async_send_command_locked(CMD_ON)
                self._is_on = True

        self._notify_callbacks()

    async def async_turn_off(self) -> None:
        """Turn the light off."""
        async with self._operation_lock:
            await self._async_send_command_locked(CMD_OFF)
            self._is_on = False

        self._notify_callbacks()
