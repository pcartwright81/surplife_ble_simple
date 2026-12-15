"""Pure BLE packet encoding and decoding for Surplife lights."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Final

from .const import (
    CHANNEL_MAX,
    CHANNEL_MIN,
    HEADER_RGB,
    NOTIFY_CMD_STATE,
    NOTIFY_HEADER,
    NOTIFY_MIN_LENGTH,
    RGB_CHANNEL_COUNT,
    RGB_PADDING,
    STATE_OFF,
    STATE_ON,
)

type RGBColor = tuple[int, int, int]
type ByteBuffer = bytes | bytearray | memoryview


def _build_crc16_modbus_table() -> tuple[int, ...]:
    """Precompute the 256-entry reflected CRC-16/MODBUS lookup table."""
    table: list[int] = []
    for byte in range(256):
        crc = byte
        for _ in range(8):
            if crc & 0x01:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
        table.append(crc)
    return tuple(table)


_CRC16_MODBUS_TABLE: Final[tuple[int, ...]] = _build_crc16_modbus_table()


def crc16_modbus(data: ByteBuffer) -> bytes:
    """Compute little-endian CRC-16/MODBUS matching CMD_ON/CMD_OFF framing."""
    crc = 0xFFFF
    table = _CRC16_MODBUS_TABLE
    for byte in data:
        crc = (crc >> 8) ^ table[(crc ^ byte) & 0xFF]
    return crc.to_bytes(2, "little")


def build_frame(payload: ByteBuffer) -> bytes:
    """Append CRC-16/MODBUS trailer to a command payload."""
    raw = bytes(payload)
    return raw + crc16_modbus(raw)


def _validate_channel(value: object, label: str) -> int:
    """Validate and clamp a single numeric channel to 0-255."""
    if isinstance(value, bool):
        raise TypeError(f"{label} must be a number, not bool")
    if isinstance(value, int):
        return max(CHANNEL_MIN, min(CHANNEL_MAX, value))
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{label} must be a finite number, got {value!r}")
        return max(CHANNEL_MIN, min(CHANNEL_MAX, round(value)))
    raise TypeError(f"{label} must be an int or float, got {type(value).__name__}")


def validate_rgb(rgb: Sequence[float]) -> RGBColor:
    """Validate and clamp an RGB sequence to 8-bit channel bounds (0-255)."""
    if isinstance(rgb, (str, bytes, bytearray, memoryview)) or not isinstance(
        rgb, Sequence
    ):
        raise TypeError(
            f"RGB color must be a 3-element sequence, got {type(rgb).__name__}"
        )
    if len(rgb) != RGB_CHANNEL_COUNT:
        raise ValueError(
            f"RGB color must have exactly {RGB_CHANNEL_COUNT} channels, got {len(rgb)}"
        )
    r = _validate_channel(rgb[0], "Red channel")
    g = _validate_channel(rgb[1], "Green channel")
    b = _validate_channel(rgb[2], "Blue channel")
    return (r, g, b)


def validate_brightness(brightness: float) -> int:
    """Validate and clamp brightness to Home Assistant's 0-255 range."""
    return _validate_channel(brightness, "Brightness")


def scale_rgb_by_brightness(rgb: RGBColor, brightness: int) -> RGBColor:
    """Scale RGB channels proportionally by a 0-255 brightness value."""
    r, g, b = validate_rgb(rgb)
    scale = validate_brightness(brightness) / float(CHANNEL_MAX)
    return (round(r * scale), round(g * scale), round(b * scale))


def build_rgb_command(rgb: RGBColor) -> bytes:
    """Build an RGB color command packet with CRC-16/MODBUS framing.

    Uses the same CRC-16/MODBUS little-endian trailer as CMD_ON and CMD_OFF.
    """
    r, g, b = validate_rgb(rgb)
    payload = HEADER_RGB + bytes((r, g, b)) + RGB_PADDING
    return build_frame(payload)


def parse_status_notification(data: ByteBuffer) -> bool | None:
    """Parse an incoming notification packet for power state.

    Returns True (ON), False (OFF), or None if the packet is not a recognized
    power-state report.
    """
    if len(data) < NOTIFY_MIN_LENGTH or data[0] != NOTIFY_HEADER:
        return None
    if data[2] != NOTIFY_CMD_STATE:
        return None
    if data[3] == STATE_ON:
        return True
    if data[3] == STATE_OFF:
        return False
    return None
