"""Unit tests for the pure Surplife BLE protocol codec."""

from __future__ import annotations

import pytest

from custom_components.surplife_ble_simple.const import (
    CMD_OFF,
    CMD_ON,
    HEADER_RGB,
    POKE_COMMAND,
)
from custom_components.surplife_ble_simple.protocol import (
    build_frame,
    build_rgb_command,
    crc16_modbus,
    parse_status_notification,
    scale_rgb_by_brightness,
    validate_brightness,
    validate_rgb,
)


def test_crc16_matches_verified_power_commands() -> None:
    """CRC-16/MODBUS matches the verified ON and OFF hardware frames."""
    assert build_frame(bytes([0xA0, 0x11, 0x04, 0x01])) == CMD_ON
    assert build_frame(bytes([0xA0, 0x11, 0x04, 0x00])) == CMD_OFF
    assert crc16_modbus(bytes([0xA0, 0x11, 0x04, 0x01])) == b"\xb1\x21"
    assert crc16_modbus(bytes([0xA0, 0x11, 0x04, 0x00])) == b"\x70\xe1"


def test_packet_constants_are_immutable_bytes() -> None:
    """Command constants are immutable bytes objects."""
    for const_val in (CMD_ON, CMD_OFF, HEADER_RGB, POKE_COMMAND):
        assert isinstance(const_val, bytes)


def test_build_rgb_command_framing_and_clamping() -> None:
    """RGB packets include header, 8-byte payload, and 2-byte CRC-16/MODBUS."""
    packet = build_rgb_command((255, 128, 0))
    expected_payload = HEADER_RGB + bytes([255, 128, 0, 0, 0, 0, 0, 0])
    assert packet == expected_payload + crc16_modbus(expected_payload)
    assert len(packet) == 13

    # Out-of-range inputs are clamped safely
    clamped = build_rgb_command((300, -10, 42))
    assert clamped[:6] == HEADER_RGB + bytes([255, 0, 42])


def test_validate_rgb_rejects_wrong_length() -> None:
    """RGB validation rejects tuples that do not have 3 elements."""
    with pytest.raises(ValueError):
        validate_rgb((255, 0))
    with pytest.raises(ValueError):
        validate_rgb((255, 0, 0, 0))


def test_brightness_validation_and_scaling() -> None:
    """Brightness scales RGB channels proportionally and clamps bounds."""
    assert validate_brightness(300) == 255
    assert validate_brightness(-5) == 0
    assert scale_rgb_by_brightness((255, 100, 0), 255) == (255, 100, 0)
    assert scale_rgb_by_brightness((255, 100, 0), 0) == (0, 0, 0)
    assert scale_rgb_by_brightness((255, 100, 50), 128) == (128, 50, 25)


def test_crc16_matches_standard_modbus_vector() -> None:
    """Table-driven CRC-16/MODBUS matches the canonical '123456789' check value 0x4B37."""
    assert crc16_modbus(b"123456789") == (0x4B37).to_bytes(2, "little")
    assert crc16_modbus(bytearray(b"123456789")) == b"\x37\x4b"
    assert crc16_modbus(memoryview(b"123456789")) == b"\x37\x4b"


def test_validate_rgb_accepts_list_and_rounds_finite_floats() -> None:
    """RGB validation accepts lists/tuples and finite floats."""
    assert validate_rgb([10, 20.6, 30.2]) == (10, 21, 30)


@pytest.mark.parametrize(
    "invalid_rgb",
    [
        "123",
        b"\x01\x02\x03",
        bytearray(b"\x01\x02\x03"),
        {1: 0, 2: 0, 3: 0},
        (True, 0, 0),
        (0, False, 0),
        (0, 0, "10"),
    ],
)
def test_validate_rgb_rejects_invalid_types(invalid_rgb: object) -> None:
    """RGB validation rejects strings, bytes, mappings, and booleans."""
    with pytest.raises(TypeError):
        validate_rgb(invalid_rgb)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "invalid_value",
    [float("nan"), float("inf"), float("-inf")],
)
def test_validate_rejects_non_finite_floats(invalid_value: float) -> None:
    """Non-finite floats raise ValueError rather than OverflowError."""
    with pytest.raises(ValueError):
        validate_rgb((invalid_value, 0, 0))
    with pytest.raises(ValueError):
        validate_brightness(invalid_value)


def test_validate_brightness_rejects_bool_and_non_numeric() -> None:
    """Brightness validation rejects booleans and non-numeric types."""
    with pytest.raises(TypeError):
        validate_brightness(True)
    with pytest.raises(TypeError):
        validate_brightness("128")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (bytearray([0xA1, 0x00, 0x66, 0x01]), True),
        (bytearray([0xA1, 0x05, 0x66, 0x00, 0xAA, 0xBB]), False),
        (bytearray([0xA1, 0x00, 0x66, 0x02]), None),  # Unknown state byte
        (bytearray([0xA1, 0x00, 0x55, 0x01]), None),  # Non-state command
        (bytearray([0xA0, 0x00, 0x66, 0x01]), None),  # Wrong header
        (bytearray([0xA1, 0x00, 0x66]), None),  # Too short
        (bytearray(), None),
    ],
)
def test_parse_status_notification(payload: bytearray, expected: bool | None) -> None:
    """Notification parser distinguishes ON, OFF, and ignored/malformed frames."""
    assert parse_status_notification(payload) is expected
