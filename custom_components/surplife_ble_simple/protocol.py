"""Pure BLE packet encoding and decoding for Surplife lights."""

from __future__ import annotations

from .const import (
    HEADER_RGB,
    NOTIFY_CMD_STATE,
    NOTIFY_HEADER,
    STATE_OFF,
    STATE_ON,
)

RGBColor = tuple[int, int, int]


def crc16_modbus(data: bytes) -> bytes:
    """Compute little-endian CRC-16/MODBUS matching CMD_ON/CMD_OFF framing."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 0x01:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc.to_bytes(2, "little")


def build_frame(payload: bytes) -> bytes:
    """Append CRC-16/MODBUS trailer to a command payload."""
    return payload + crc16_modbus(payload)


def validate_rgb(rgb: tuple[int, ...]) -> RGBColor:
    """Validate and clamp an RGB tuple to 8-bit channel bounds (0-255)."""
    if len(rgb) != 3:
        raise ValueError(f"RGB color must have exactly 3 channels, got {len(rgb)}")
    r, g, b = (max(0, min(255, int(channel))) for channel in rgb)
    return (r, g, b)


def validate_brightness(brightness: int) -> int:
    """Clamp brightness to Home Assistant's 0-255 range."""
    return max(0, min(255, int(brightness)))


def scale_rgb_by_brightness(rgb: RGBColor, brightness: int) -> RGBColor:
    """Scale RGB channels proportionally by a 0-255 brightness value."""
    r, g, b = validate_rgb(rgb)
    scale = validate_brightness(brightness) / 255.0
    return (round(r * scale), round(g * scale), round(b * scale))


def build_rgb_command(rgb: RGBColor) -> bytes:
    """Build an RGB color command packet with CRC-16/MODBUS framing.

    Uses the same CRC-16/MODBUS little-endian trailer as CMD_ON and CMD_OFF.
    """
    r, g, b = validate_rgb(rgb)
    payload = HEADER_RGB + bytes([r, g, b, 0x00, 0x00, 0x00, 0x00, 0x00])
    return build_frame(payload)


def parse_status_notification(data: bytes | bytearray) -> bool | None:
    """Parse an incoming notification packet for power state.

    Returns True (ON), False (OFF), or None if the packet is not a recognized
    power-state report.
    """
    if len(data) < 4 or data[0] != NOTIFY_HEADER:
        return None
    if data[2] != NOTIFY_CMD_STATE:
        return None
    if data[3] == STATE_ON:
        return True
    if data[3] == STATE_OFF:
        return False
    return None
