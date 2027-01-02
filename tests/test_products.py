"""Product families of the app: names, menus, plain mode and per-product controls."""

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_EFFECT,
    ATTR_EFFECT_LIST,
    ATTR_SUPPORTED_COLOR_MODES,
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
)
from homeassistant.components.number import ATTR_VALUE, DOMAIN as NUMBER_DOMAIN, SERVICE_SET_VALUE
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_ADDRESS,
    CONF_NAME,
    CONF_PASSWORD,
    SERVICE_TURN_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.applights_ble.const import DOMAIN, EFFECTS
from custom_components.applights_ble.device import AppLightsDevice, AppLightsError
from custom_components.applights_ble.products import (
    HALLOWEEN_SPOT_LIGHTS,
    KALEIDOSCOPE,
    KALEIDOSCOPE_12,
    KALEIDOSCOPE_STRING,
    PRODUCTS,
    SHOOTING_STAR,
    SNOWFLURRY,
    STRINGS,
    SUPER_FIRE,
    SUPER_SPOT_LIGHTS,
    product_from_name,
)
from custom_components.applights_ble.protocol import (
    PLAIN_LOGIN,
    brightness_payload,
    plain_payload,
    program_payload,
    speed_payload,
    transform,
)

from .conftest import ADDRESS, make_info

MARKER_DATA = {49800: bytes.fromhex("55ae205f44")}


@pytest.mark.parametrize(
    ("name", "type_id"),
    [
        ("Applights Strings", 1),
        ("LightShow Strings", 1),
        ("Applights Spot Lights", 2),
        ("LightShow Pathway", 3),
        ("Applights Kaleidoscope", 4),
        ("LightShow Snowflakes light", 5),
        ("SnowFlurryTM", 5),
        ("LightShow 5tubetree", 6),
        ("Applights Decor", 7),
        ("Kaleidoscope12lamps", 8),
        ("Super Kaleidoscope", 9),
        ("Snowflurry interface", 10),
        ("Star SpinnerC", 11),
        ("Super-fire", 12),
        ("Kaleidoscope string", 13),
        ("ShootingStarIcetube48", 14),
        ("Fire", 15),
        ("Star Spinner", 16),
        ("Bulb", 17),
        ("SuperSpotLights", 18),
        ("Megaxx", 19),
        ("HalloweenSpotLights", 20),
    ],
)
def test_product_from_name(name: str, type_id: int) -> None:
    product = product_from_name(name)
    assert product is not None
    assert product.type_id == type_id


def test_unknown_names() -> None:
    assert product_from_name(None) is None
    assert product_from_name("Other") is None


def test_every_product_has_a_menu() -> None:
    assert len(PRODUCTS) == 20
    for product in PRODUCTS:
        assert product.effects
        assert all(0 <= product.program(effect) <= 0xFE for effect in product.effects.values())


def test_strings_menu_is_unchanged() -> None:
    assert {name: STRINGS.program(effect) for name, effect in STRINGS.effects.items()} == EFFECTS


@pytest.mark.parametrize(
    ("product", "effect", "program"),
    [
        (KALEIDOSCOPE, "LightShow", 0x61),
        (KALEIDOSCOPE, "Red : Starry Night", 0x62),
        (KALEIDOSCOPE, "Red : Steady", 0x65),
        (KALEIDOSCOPE, "Red, Blue & White : Steady", 0x61 + 48),
        (KALEIDOSCOPE_12, "Red, White & Green : Steady", 0x61 + 56),
        (SUPER_FIRE, "Green : Fading", 0x62),
        (SUPER_FIRE, "Green : Flashing", 0x64),
        (KALEIDOSCOPE_STRING, "Red : Steady", 1),
        (KALEIDOSCOPE_STRING, "WR, WG & WB : LightShow", 238),
        (SHOOTING_STAR, "Rainbow Wave", 2),
        (SHOOTING_STAR, "Pure White : Shooting Star", 12),
        (SHOOTING_STAR, "White & Blue : Shooting Star", 172),
        (SUPER_SPOT_LIGHTS, "Purple", 0x61 + 23),
        (SUPER_SPOT_LIGHTS, "Warm White, Cool White & Warm White : Morphing Effects", 0x61 + 27),
        (SUPER_SPOT_LIGHTS, "Pink, Red, White & Purple : Morphing Effects", 0x61 + 35),
        (HALLOWEEN_SPOT_LIGHTS, "Pure White : Steady", 0x63),
        (HALLOWEEN_SPOT_LIGHTS, "Pure White : Color Fading", 0x61),
    ],
)
def test_menu_programs(product, effect: str, program: int) -> None:
    assert product.program(product.effects[effect]) == program


def test_plain_payloads() -> None:
    assert plain_payload(0x86, single_byte=True) == bytes([0x86])
    assert plain_payload(0x65, single_byte=False) == bytes([0x01, 0x05])
    assert plain_payload(0x60, single_byte=False) == bytes([0x01, 0x00])
    assert plain_payload(0xFF, single_byte=False) == bytes([0x01, 0xFF])
    assert plain_payload(8, single_byte=False, offset=1) == bytes([0x01, 0x08])
    with pytest.raises(ValueError):
        plain_payload(300, single_byte=True)


def test_level_payloads() -> None:
    assert brightness_payload(0) == bytes([0x98, 11])
    assert brightness_payload(150) == bytes([0x98, 100])
    assert speed_payload(0) == bytes([0x9E, 1])
    assert speed_payload(12) == bytes([0x9E, 10])


def _plain_client(client: MagicMock, version: bytes | None) -> None:
    """Make the fake client answer like a LightShow controller in plain mode."""

    async def write(_uuid, data, response=True):
        if data == PLAIN_LOGIN:
            client.notify_callback(None, bytearray(b"\xf1\x00"))

    client.write_gatt_char = AsyncMock(side_effect=write)
    client.read_gatt_char = AsyncMock(return_value=bytearray(version or b""))
    if version is None:
        version_char = MagicMock(properties=["write", "notify"])
        chars = MagicMock(properties=["write", "notify"])
        client.services.get_characteristic = MagicMock(
            side_effect=lambda uuid: version_char if "fff6" in uuid else chars
        )


@pytest.mark.parametrize("version", [b"LS-1", None], ids=["fff6", "no_fff6_read"])
async def test_plain_mode(hass: HomeAssistant, mock_client: MagicMock, version: bytes | None) -> None:
    _plain_client(mock_client, version)
    device = AppLightsDevice(hass, ADDRESS, "000000", "LightShow Kaleidoscope")
    info = make_info(ADDRESS, MARKER_DATA, name="LightShow Kaleidoscope")
    with (
        patch("custom_components.applights_ble.device.bluetooth.async_last_service_info", return_value=info),
        patch(
            "custom_components.applights_ble.device.bluetooth.async_ble_device_from_address",
            return_value=info.device,
        ),
    ):
        await device.send_effect("Red : Steady")
        await device.turn_off()
    sent = [call.args[1] for call in mock_client.write_gatt_char.call_args_list]
    assert sent == [PLAIN_LOGIN, bytes([0x01, 0x05]), bytes([0x01, 0xFF])]
    assert device.plain
    await device.async_shutdown()


async def test_plain_strings_send_one_byte(hass: HomeAssistant, mock_client: MagicMock) -> None:
    _plain_client(mock_client, b"LS-1")
    device = AppLightsDevice(hass, ADDRESS, "000000", "LightShow Strings")
    info = make_info(ADDRESS, MARKER_DATA, name="LightShow Strings")
    with (
        patch("custom_components.applights_ble.device.bluetooth.async_last_service_info", return_value=info),
        patch(
            "custom_components.applights_ble.device.bluetooth.async_ble_device_from_address",
            return_value=info.device,
        ),
    ):
        await device.send_effect("Red : Steady")
    assert mock_client.write_gatt_char.call_args.args[1] == bytes([0x86])
    await device.async_shutdown()


async def test_plain_login_unexpected(hass: HomeAssistant, mock_client: MagicMock) -> None:
    async def write(_uuid, data, response=True):
        mock_client.notify_callback(None, bytearray(b"\xf1\x01"))

    _plain_client(mock_client, b"LS-1")
    mock_client.write_gatt_char = AsyncMock(side_effect=write)
    device = AppLightsDevice(hass, ADDRESS, "000000", "LightShow Decor")
    info = make_info(ADDRESS, MARKER_DATA, name="LightShow Decor")
    with (
        patch("custom_components.applights_ble.device.bluetooth.async_last_service_info", return_value=info),
        patch(
            "custom_components.applights_ble.device.bluetooth.async_ble_device_from_address",
            return_value=info.device,
        ),
        pytest.raises(AppLightsError),
    ):
        await device.turn_on()


async def test_lightshow_with_btm2_stays_encrypted(hass: HomeAssistant, mock_client: MagicMock) -> None:
    mock_client.read_gatt_char = AsyncMock(return_value=bytearray(b"BTM2-4"))
    device = AppLightsDevice(hass, ADDRESS, "000000", "LightShow Strings")
    info = make_info(ADDRESS, MARKER_DATA, name="LightShow Strings")
    with (
        patch("custom_components.applights_ble.device.bluetooth.async_last_service_info", return_value=info),
        patch(
            "custom_components.applights_ble.device.bluetooth.async_ble_device_from_address",
            return_value=info.device,
        ),
    ):
        await device.turn_on()
    assert not device.plain
    assert mock_client.write_gatt_char.call_args.args[1] == transform(program_payload(0x60), ADDRESS, None)
    await device.async_shutdown()


async def test_lightshow_fff6_read_error_is_plain(hass: HomeAssistant, mock_client: MagicMock) -> None:
    from bleak.exc import BleakError  # noqa: PLC0415

    _plain_client(mock_client, b"")
    mock_client.read_gatt_char = AsyncMock(side_effect=BleakError("read"))
    device = AppLightsDevice(hass, ADDRESS, "000000", "LightShow Pathway")
    info = make_info(ADDRESS, MARKER_DATA, name="LightShow Pathway")
    with (
        patch("custom_components.applights_ble.device.bluetooth.async_last_service_info", return_value=info),
        patch(
            "custom_components.applights_ble.device.bluetooth.async_ble_device_from_address",
            return_value=info.device,
        ),
    ):
        await device.turn_on()
    assert device.plain
    assert mock_client.write_gatt_char.call_args.args[1] == bytes([0x60])
    await device.async_shutdown()


async def _setup(hass: HomeAssistant, name: str) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="AppLights 205F",
        unique_id=ADDRESS,
        data={CONF_ADDRESS: ADDRESS, CONF_PASSWORD: "000000", CONF_NAME: name},
    )
    info = make_info(ADDRESS, MARKER_DATA, name=name)
    entry.add_to_hass(hass)
    with (
        patch(
            "custom_components.applights_ble.bluetooth.async_ble_device_from_address",
            return_value=info.device,
        ),
        patch("custom_components.applights_ble.bluetooth.async_register_callback", return_value=lambda: None),
        patch("custom_components.applights_ble.bluetooth.async_track_unavailable", return_value=lambda: None),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


@pytest.fixture
def radio():
    info = make_info(ADDRESS, MARKER_DATA, name="Applights Snowflurry")
    with (
        patch(
            "custom_components.applights_ble.device.bluetooth.async_ble_device_from_address",
            return_value=info.device,
        ),
        patch("custom_components.applights_ble.device.bluetooth.async_last_service_info", return_value=info),
        patch("custom_components.applights_ble.device.bluetooth.async_address_present", return_value=True),
    ):
        yield


async def test_snowflurry_light(hass: HomeAssistant, mock_client: MagicMock, radio) -> None:
    entry = await _setup(hass, "Applights Snowflurry")
    light = "light.applights_205f"
    state = hass.states.get(light)
    assert state.attributes[ATTR_EFFECT_LIST] == list(SNOWFLURRY.effects)
    assert state.attributes[ATTR_SUPPORTED_COLOR_MODES] == [ColorMode.BRIGHTNESS]
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, ADDRESS), entry.entry_id)
    assert device.model == "AppLights Snowflurry (untested)"

    await hass.services.async_call(
        LIGHT_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: light, ATTR_EFFECT: "Red : Classic Cascade"},
        blocking=True,
    )
    sent = [call.args[1] for call in mock_client.write_gatt_char.call_args_list]
    assert sent[-2] == transform(program_payload(0x61 + 4), ADDRESS, None)
    assert sent[-1] == transform(bytes([0x93, 0xAA]), ADDRESS, None)

    await hass.services.async_call(
        LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: light, ATTR_BRIGHTNESS: 128}, blocking=True
    )
    assert mock_client.write_gatt_char.call_args.args[1] == transform(bytes([0x98, 50]), ADDRESS, None)
    assert hass.states.get(light).attributes[ATTR_BRIGHTNESS] == 128
    assert hass.states.get("number.applights_205f_speed") is None
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_brightness_turns_on_when_off(hass: HomeAssistant, mock_client: MagicMock, radio) -> None:
    await _setup(hass, "Bulb")
    light = "light.applights_205f"
    await hass.services.async_call(LIGHT_DOMAIN, "turn_off", {ATTR_ENTITY_ID: light}, blocking=True)
    await hass.services.async_call(
        LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: light, ATTR_BRIGHTNESS: 255}, blocking=True
    )
    sent = [call.args[1] for call in mock_client.write_gatt_char.call_args_list]
    assert sent[-2] == transform(program_payload(0x60), ADDRESS, None)
    assert sent[-1] == transform(bytes([0x98, 100]), ADDRESS, None)


async def test_onoff_product(hass: HomeAssistant, mock_client: MagicMock, radio) -> None:
    await _setup(hass, "Megaxx")
    state = hass.states.get("light.applights_205f")
    assert state.attributes[ATTR_SUPPORTED_COLOR_MODES] == [ColorMode.ONOFF]
    await hass.services.async_call(
        LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: "light.applights_205f"}, blocking=True
    )
    assert mock_client.write_gatt_char.call_args.args[1] == transform(program_payload(0x60), ADDRESS, None)


async def test_speed(hass: HomeAssistant, mock_client: MagicMock, radio) -> None:
    await _setup(hass, "HalloweenSpotLights")
    speed = "number.applights_205f_speed"
    assert hass.states.get(speed).state == "unknown"
    await hass.services.async_call(
        NUMBER_DOMAIN, SERVICE_SET_VALUE, {ATTR_ENTITY_ID: speed, ATTR_VALUE: 7}, blocking=True
    )
    assert mock_client.write_gatt_char.call_args.args[1] == transform(bytes([0x9E, 7]), ADDRESS, None)
    assert hass.states.get(speed).state == "7.0"


async def test_speed_error(hass: HomeAssistant, mock_client: MagicMock, radio) -> None:
    from homeassistant.exceptions import HomeAssistantError  # noqa: PLC0415

    await _setup(hass, "SuperSpotLights")
    mock_client.write_gatt_char = AsyncMock(side_effect=AppLightsError("boom"))
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            SERVICE_SET_VALUE,
            {ATTR_ENTITY_ID: "number.applights_205f_speed", ATTR_VALUE: 3},
            blocking=True,
        )


async def test_failed_speed_is_sent_again(hass: HomeAssistant, mock_client: MagicMock, radio) -> None:
    from homeassistant.exceptions import HomeAssistantError  # noqa: PLC0415

    entry = await _setup(hass, "SuperSpotLights")
    speed = "number.applights_205f_speed"
    original = mock_client.write_gatt_char.side_effect
    mock_client.write_gatt_char.side_effect = AppLightsError("boom")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            NUMBER_DOMAIN, SERVICE_SET_VALUE, {ATTR_ENTITY_ID: speed, ATTR_VALUE: 4}, blocking=True
        )
    assert entry.runtime_data.pending is not None
    mock_client.write_gatt_char.side_effect = original
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done()
    assert mock_client.write_gatt_char.call_args.args[1] == transform(bytes([0x9E, 4]), ADDRESS, None)
    assert hass.states.get(speed).state == "4.0"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_speed_unavailable_while_not_advertising(
    hass: HomeAssistant, mock_client: MagicMock, radio
) -> None:
    entry = await _setup(hass, "HalloweenSpotLights")
    speed = "number.applights_205f_speed"
    assert hass.states.get(speed).state != STATE_UNAVAILABLE
    with patch("custom_components.applights_ble.device.bluetooth.async_address_present", return_value=False):
        entry.runtime_data.async_handle_unavailable()
        await hass.async_block_till_done()
        assert hass.states.get(speed).state == STATE_UNAVAILABLE
        # Connected: it does not advertise, but takes commands.
        entry.runtime_data._client = mock_client
        entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
        assert hass.states.get(speed).state != STATE_UNAVAILABLE
    assert await hass.config_entries.async_unload(entry.entry_id)
