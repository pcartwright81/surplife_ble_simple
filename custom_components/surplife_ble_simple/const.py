"""Constants for Surplife BLE Simple integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "surplife_ble_simple"

# BLE GATT UUIDs
SERVICE_UUID: Final = "0000c04c-0000-1000-8000-00805f9b34fb"
WRITE_UUID: Final = "0000a04c-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID: Final = "0000f04c-0000-1000-8000-00805f9b34fb"

# Command packets (immutable bytes)
# Poke command to trigger status report from device
POKE_COMMAND: Final = bytes([0x77, 0x00, 0x00, 0x03])

# Power commands (payload + 2-byte little-endian CRC-16/MODBUS)
CMD_ON: Final = bytes([0xA0, 0x11, 0x04, 0x01, 0xB1, 0x21])
CMD_OFF: Final = bytes([0xA0, 0x11, 0x04, 0x00, 0x70, 0xE1])

# RGB command header
HEADER_RGB: Final = bytes([0xA0, 0x04, 0x1A])

# Protocol bounds and framing constants
RGB_CHANNEL_COUNT: Final = 3
CHANNEL_MIN: Final = 0
CHANNEL_MAX: Final = 255
RGB_PADDING: Final = bytes(5)
NOTIFY_MIN_LENGTH: Final = 4
MAX_DEVICE_NAME_LENGTH: Final = 64

# Notification packet constants
NOTIFY_HEADER: Final = 0xA1
NOTIFY_CMD_STATE: Final = 0x66
STATE_OFF: Final = 0x00
STATE_ON: Final = 0x01

# Connection timing constants (seconds)
INITIAL_RECONNECT_DELAY: Final = 5.0
MAX_RECONNECT_DELAY: Final = 300.0
GATT_WRITE_TIMEOUT: Final = 5.0
