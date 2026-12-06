"""Packets verified on real controllers."""

import pytest

from custom_components.applights_ble.const import EFFECTS, PROGRAM_OFF, PROGRAM_ON
from custom_components.applights_ble.protocol import (
    advertisement_marker,
    challenge_from_manufacturer_data,
    is_applights_advertisement,
    login_payload,
    program_payload,
    transform,
)


def test_login_wire_matches_capture() -> None:
    wire = transform(login_payload("000000"), "88:C2:55:AE:20:5F", None)
    assert wire.hex(" ") == "2c b5 3b c0 57 1d ca 83"


@pytest.mark.parametrize(
    ("address", "marker"),
    [
        pytest.param("F0:C7:7F:FD:32:07", 0x73, id="f0c7"),
        pytest.param("88:C2:55:AE:20:5F", 0x44, id="88c2"),
        pytest.param("E0:E5:CF:B4:17:C6", 0x1F, id="e0e5"),
    ],
)
def test_marker(address: str, marker: int) -> None:
    assert advertisement_marker(address) == marker


def test_challenge_mode3() -> None:
    data = {51184: bytes.fromhex("7ffd3207735a53945adaae")}
    assert challenge_from_manufacturer_data(data, "F0:C7:7F:FD:32:07") == 174


def test_no_challenge_mode2() -> None:
    data = {49800: bytes.fromhex("55ae205f44")}
    assert challenge_from_manufacturer_data(data, "88:C2:55:AE:20:5F") is None
    assert is_applights_advertisement(data, "88:C2:55:AE:20:5F")


@pytest.mark.parametrize(
    ("program", "payload"),
    [
        pytest.param(PROGRAM_ON, "67 a6 a0 00", id="on"),
        pytest.param(PROGRAM_OFF, "67 ff af 00", id="off"),
        pytest.param(0x86, "67 f8 a6 00", id="red_steady"),
        pytest.param(0x61, "67 a6 a1 00", id="lightshow"),
    ],
)
def test_program_payload(program: int, payload: str) -> None:
    assert program_payload(program).hex(" ") == payload


def test_effect_table_matches_app() -> None:
    assert len(EFFECTS) == 140
    assert EFFECTS["Christmas LightShow"] == 0x61
    assert EFFECTS["Rainbow Wave"] == 0x62
    assert EFFECTS["Multi : Starry Night"] == 0x63
    assert EFFECTS["Pure White : Steady"] == 0x6A
    assert EFFECTS["Red : Steady"] == 0x86
    assert EFFECTS["Green : Steady"] == 0x9A
    assert EFFECTS["Blue : Steady"] == 0xA6
    assert EFFECTS["Purple : Steady"] == 0xBA
    assert EFFECTS["Valentine : Steady"] == 0xBE
    assert EFFECTS["White & Blue : LightShow"] == 0xEC
    assert len(set(EFFECTS.values())) == 140


def test_password_length() -> None:
    with pytest.raises(ValueError):
        login_payload("")
    with pytest.raises(ValueError):
        login_payload("123456789")


def test_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        transform(b"\x00", "88:C2:55", None)
    with pytest.raises(ValueError):
        program_payload(256)
