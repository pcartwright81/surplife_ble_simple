"""Test configuration and lightweight Home Assistant / Bleak shims.

Installs minimal module shims only when `homeassistant`, `bleak`,
`bleak_retry_connector`, or `voluptuous` are not installed in the test
environment, allowing the full unit test suite to execute without requiring
the entire Home Assistant runtime.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Generic, TypeVar


def _install_voluptuous_shim() -> None:
    if importlib.util.find_spec("voluptuous") is not None:
        return

    vol = types.ModuleType("voluptuous")

    class Required:
        def __init__(self, key: str) -> None:
            self.schema = key

        def __hash__(self) -> int:
            return hash(self.schema)

        def __eq__(self, other: object) -> bool:
            if isinstance(other, Required):
                return self.schema == other.schema
            return self.schema == other

    class In:
        def __init__(self, container: Any) -> None:
            self.container = container

    class Schema:
        def __init__(self, schema: dict[Any, Any]) -> None:
            self.schema = schema

    vol.Required = Required  # type: ignore[attr-defined]
    vol.In = In  # type: ignore[attr-defined]
    vol.Schema = Schema  # type: ignore[attr-defined]
    sys.modules["voluptuous"] = vol


def _install_bleak_shims() -> None:
    if importlib.util.find_spec("bleak") is None:
        bleak = types.ModuleType("bleak")
        bleak_exc = types.ModuleType("bleak.exc")
        bleak_backends = types.ModuleType("bleak.backends")
        bleak_char = types.ModuleType("bleak.backends.characteristic")

        class BleakError(Exception):
            """Simulated Bleak error."""

        class BleakClient:
            is_connected: bool = False

            async def start_notify(self, uuid: str, cb: Any) -> None: ...
            async def stop_notify(self, uuid: str) -> None: ...
            async def write_gatt_char(
                self, uuid: str, data: bytes | bytearray, response: bool = True
            ) -> None: ...
            async def disconnect(self) -> None: ...

        class BleakGATTCharacteristic:
            uuid: str = ""

        bleak.BleakClient = BleakClient  # type: ignore[attr-defined]
        bleak_exc.BleakError = BleakError  # type: ignore[attr-defined]
        bleak_char.BleakGATTCharacteristic = BleakGATTCharacteristic  # type: ignore[attr-defined]

        sys.modules["bleak"] = bleak
        sys.modules["bleak.exc"] = bleak_exc
        sys.modules["bleak.backends"] = bleak_backends
        sys.modules["bleak.backends.characteristic"] = bleak_char

    if importlib.util.find_spec("bleak_retry_connector") is None:
        bleak_mod = sys.modules["bleak"]
        bleak_exc_mod = sys.modules["bleak.exc"]
        base_client: Any = bleak_mod.BleakClient
        base_error: Any = bleak_exc_mod.BleakError

        brc = types.ModuleType("bleak_retry_connector")

        class BleakNotFoundError(base_error):
            """Simulated BleakNotFoundError."""

        class BleakClientWithServiceCache(base_client):
            """Simulated cached BleakClient."""

        async def establish_connection(*args: Any, **kwargs: Any) -> Any:
            raise NotImplementedError("Must be patched in tests")

        brc.BleakClientWithServiceCache = BleakClientWithServiceCache  # type: ignore[attr-defined]
        brc.BleakNotFoundError = BleakNotFoundError  # type: ignore[attr-defined]
        brc.establish_connection = establish_connection  # type: ignore[attr-defined]
        sys.modules["bleak_retry_connector"] = brc


def _install_homeassistant_shims() -> None:
    if importlib.util.find_spec("homeassistant") is not None:
        return

    T = TypeVar("T")

    ha = types.ModuleType("homeassistant")
    ha_const = types.ModuleType("homeassistant.const")
    ha_core = types.ModuleType("homeassistant.core")
    ha_exc = types.ModuleType("homeassistant.exceptions")
    ha_ce = types.ModuleType("homeassistant.config_entries")
    ha_comp = types.ModuleType("homeassistant.components")
    ha_bt = types.ModuleType("homeassistant.components.bluetooth")
    ha_light = types.ModuleType("homeassistant.components.light")
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_dr = types.ModuleType("homeassistant.helpers.device_registry")
    ha_entity = types.ModuleType("homeassistant.helpers.entity")
    ha_ep = types.ModuleType("homeassistant.helpers.entity_platform")
    ha_restore = types.ModuleType("homeassistant.helpers.restore_state")

    class Platform(StrEnum):
        LIGHT = "light"

    ha_const.CONF_ADDRESS = "address"  # type: ignore[attr-defined]
    ha_const.EVENT_HOMEASSISTANT_STOP = "homeassistant_stop"  # type: ignore[attr-defined]
    ha_const.Platform = Platform  # type: ignore[attr-defined]
    ha_const.STATE_ON = "on"  # type: ignore[attr-defined]
    ha_const.STATE_OFF = "off"  # type: ignore[attr-defined]

    def callback(func: Callable[..., Any]) -> Callable[..., Any]:
        return func

    class Event:
        pass

    class HomeAssistant:
        pass

    ha_core.HomeAssistant = HomeAssistant  # type: ignore[attr-defined]
    ha_core.Event = Event  # type: ignore[attr-defined]
    ha_core.callback = callback  # type: ignore[attr-defined]

    class HomeAssistantError(Exception):
        pass

    class ConfigEntryError(HomeAssistantError):
        pass

    ha_exc.HomeAssistantError = HomeAssistantError  # type: ignore[attr-defined]
    ha_exc.ConfigEntryError = ConfigEntryError  # type: ignore[attr-defined]

    class AbortFlow(Exception):
        def __init__(self, reason: str) -> None:
            super().__init__(reason)
            self.reason = reason

    class ConfigEntry(Generic[T]):
        def __init__(
            self,
            *,
            data: dict[str, Any] | None = None,
            title: str = "Test Device",
            entry_id: str = "entry-1",
        ) -> None:
            self.data = data or {}
            self.title = title
            self.entry_id = entry_id
            self.runtime_data: Any = None
            self._unload_callbacks: list[Callable[[], Any]] = []

        def async_on_unload(self, func: Callable[[], Any]) -> None:
            self._unload_callbacks.append(func)

        def async_create_background_task(
            self, hass: Any, target: Coroutine[Any, Any, Any], name: str
        ) -> asyncio.Task[Any]:
            return asyncio.create_task(target, name=name)

    class ConfigFlow:
        domain: str = ""

        def __init_subclass__(cls, domain: str = "", **kwargs: Any) -> None:
            super().__init_subclass__(**kwargs)
            cls.domain = domain

        def __init__(self) -> None:
            self.hass: Any = None
            self.context: dict[str, Any] = {}
            self._unique_id: str | None = None
            self._configured_ids: set[str] = set()
            self._in_progress_ids: set[str] = set()
            self._confirm_only = False
            self._last_raise_on_progress: bool | None = None

        async def async_set_unique_id(
            self, unique_id: str | None = None, *, raise_on_progress: bool = True
        ) -> None:
            self._last_raise_on_progress = raise_on_progress
            if raise_on_progress and unique_id in self._in_progress_ids:
                raise AbortFlow("already_in_progress")
            self._unique_id = unique_id

        def _abort_if_unique_id_configured(self) -> None:
            if self._unique_id in self._configured_ids:
                raise AbortFlow("already_configured")

        def _async_current_ids(self) -> set[str | None]:
            return set(self._configured_ids)

        def _set_confirm_only(self) -> None:
            self._confirm_only = True

        def async_create_entry(
            self, *, title: str, data: dict[str, Any]
        ) -> dict[str, Any]:
            return {"type": "create_entry", "title": title, "data": data}

        def async_show_form(
            self,
            *,
            step_id: str,
            data_schema: Any = None,
            errors: dict[str, str] | None = None,
            description_placeholders: dict[str, str] | None = None,
        ) -> dict[str, Any]:
            return {
                "type": "form",
                "step_id": step_id,
                "data_schema": data_schema,
                "errors": errors or {},
                "description_placeholders": description_placeholders or {},
            }

        def async_abort(self, *, reason: str) -> dict[str, Any]:
            return {"type": "abort", "reason": reason}

    ha_ce.ConfigEntry = ConfigEntry  # type: ignore[attr-defined]
    ha_ce.ConfigFlow = ConfigFlow  # type: ignore[attr-defined]
    ha_ce.ConfigFlowResult = dict[str, Any]  # type: ignore[attr-defined]
    ha_ce.AbortFlow = AbortFlow  # type: ignore[attr-defined]

    class BluetoothScanningMode(StrEnum):
        PASSIVE = "passive"
        ACTIVE = "active"

    class BluetoothChange(StrEnum):
        ADVERTISEMENT = "advertisement"

    @dataclass
    class BluetoothCallbackMatcher:
        address: str | None = None
        connectable: bool = True

    @dataclass
    class BluetoothServiceInfoBleak:
        name: str | None
        address: str
        service_uuids: list[str] = field(default_factory=list)
        manufacturer_data: dict[int, bytes] = field(default_factory=dict)

    def _not_patched(*args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError("Must be patched in tests")

    ha_bt.BluetoothScanningMode = BluetoothScanningMode  # type: ignore[attr-defined]
    ha_bt.BluetoothChange = BluetoothChange  # type: ignore[attr-defined]
    ha_bt.BluetoothCallbackMatcher = BluetoothCallbackMatcher  # type: ignore[attr-defined]
    ha_bt.BluetoothServiceInfoBleak = BluetoothServiceInfoBleak  # type: ignore[attr-defined]
    ha_bt.async_ble_device_from_address = _not_patched  # type: ignore[attr-defined]
    ha_bt.async_address_present = lambda hass, addr, connectable=True: False  # type: ignore[attr-defined]
    ha_bt.async_register_callback = lambda hass, cb, matcher, mode: (lambda: None)  # type: ignore[attr-defined]
    ha_bt.async_track_unavailable = lambda hass, cb, addr, connectable=True: (lambda: None)  # type: ignore[attr-defined]
    ha_bt.async_discovered_service_info = lambda hass, connectable=True: []  # type: ignore[attr-defined]

    class ColorMode(StrEnum):
        RGB = "rgb"
        ONOFF = "onoff"

    class LightEntity:
        _attr_has_entity_name: bool = False
        _attr_name: str | None = None
        _attr_should_poll: bool = True
        _attr_unique_id: str | None = None
        _attr_device_info: Any = None

        def __init__(self) -> None:
            self._on_remove_callbacks: list[Callable[[], None]] = []

        async def async_added_to_hass(self) -> None:
            pass

        def async_on_remove(self, func: Callable[[], None]) -> None:
            if not hasattr(self, "_on_remove_callbacks"):
                self._on_remove_callbacks = []
            self._on_remove_callbacks.append(func)

        def async_write_ha_state(self) -> None:
            pass

    class RestoreEntity:
        _last_state: Any = None

        async def async_added_to_hass(self) -> None:
            await super().async_added_to_hass()  # type: ignore[misc]

        async def async_get_last_state(self) -> Any:
            return self._last_state

    ha_light.ATTR_RGB_COLOR = "rgb_color"  # type: ignore[attr-defined]
    ha_light.ATTR_BRIGHTNESS = "brightness"  # type: ignore[attr-defined]
    ha_light.ColorMode = ColorMode  # type: ignore[attr-defined]
    ha_light.LightEntity = LightEntity  # type: ignore[attr-defined]

    def format_mac(mac: str) -> str:
        to_test = mac.strip()
        if len(to_test) == 17 and to_test.count(":") == 5:
            return to_test.lower()
        if len(to_test) == 17 and to_test.count("-") == 5:
            return to_test.replace("-", ":").lower()
        return to_test.lower()

    class DeviceInfo(dict[str, Any]):
        pass

    ha_dr.CONNECTION_BLUETOOTH = "bluetooth"  # type: ignore[attr-defined]
    ha_dr.DeviceInfo = DeviceInfo  # type: ignore[attr-defined]
    ha_dr.format_mac = format_mac  # type: ignore[attr-defined]

    ha_entity.DeviceInfo = DeviceInfo  # type: ignore[attr-defined]
    ha_ep.AddEntitiesCallback = Callable[..., None]  # type: ignore[attr-defined]
    ha_restore.RestoreEntity = RestoreEntity  # type: ignore[attr-defined]

    ha.config_entries = ha_ce  # type: ignore[attr-defined]
    ha.components = ha_comp  # type: ignore[attr-defined]
    ha.helpers = ha_helpers  # type: ignore[attr-defined]
    ha_comp.bluetooth = ha_bt  # type: ignore[attr-defined]
    ha_comp.light = ha_light  # type: ignore[attr-defined]
    ha_helpers.device_registry = ha_dr  # type: ignore[attr-defined]
    ha_helpers.entity = ha_entity  # type: ignore[attr-defined]
    ha_helpers.entity_platform = ha_ep  # type: ignore[attr-defined]
    ha_helpers.restore_state = ha_restore  # type: ignore[attr-defined]

    for name, module in [
        ("homeassistant", ha),
        ("homeassistant.const", ha_const),
        ("homeassistant.core", ha_core),
        ("homeassistant.exceptions", ha_exc),
        ("homeassistant.config_entries", ha_ce),
        ("homeassistant.components", ha_comp),
        ("homeassistant.components.bluetooth", ha_bt),
        ("homeassistant.components.light", ha_light),
        ("homeassistant.helpers", ha_helpers),
        ("homeassistant.helpers.device_registry", ha_dr),
        ("homeassistant.helpers.entity", ha_entity),
        ("homeassistant.helpers.entity_platform", ha_ep),
        ("homeassistant.helpers.restore_state", ha_restore),
    ]:
        sys.modules[name] = module


_install_voluptuous_shim()
_install_bleak_shims()
_install_homeassistant_shims()
