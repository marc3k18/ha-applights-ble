"""Shared fixtures."""

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.const import CONF_ADDRESS, CONF_PASSWORD
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.applights_ble.const import CONF_KEEP_CONNECTED, CONF_RESEND, DOMAIN
from custom_components.applights_ble.protocol import transform

ADDRESS = "88:C2:55:AE:20:5F"
MODE3_ADDRESS = "F0:C7:7F:FD:32:07"


def make_info(
    address: str, manufacturer_data: dict[int, bytes], name: str = "Applights Strings"
) -> BluetoothServiceInfoBleak:
    adv = AdvertisementData(
        local_name=name,
        manufacturer_data=manufacturer_data,
        service_data={},
        service_uuids=["0000fff0-0000-1000-8000-00805f9b34fb"],
        tx_power=None,
        rssi=-55,
        platform_data=(),
    )
    return BluetoothServiceInfoBleak(
        name=name,
        address=address,
        rssi=-55,
        manufacturer_data=manufacturer_data,
        service_data={},
        service_uuids=["0000fff0-0000-1000-8000-00805f9b34fb"],
        source="local",
        device=BLEDevice(address, name, None),
        advertisement=adv,
        connectable=True,
        time=0,
        tx_power=None,
    )


MODE2_INFO = make_info(ADDRESS, {49800: bytes.fromhex("55ae205f44")})
MODE3_INFO = make_info(MODE3_ADDRESS, {51184: bytes.fromhex("7ffd3207735a53945adaae")})
NOT_APPLIGHTS_INFO = make_info("11:22:33:44:55:66", {1: bytes.fromhex("0102030405")}, name="Other")


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable custom integrations."""


@pytest.fixture(autouse=True)
def no_connect_retry_delay() -> Generator[None]:
    """No pause between two connection attempts, nor inside the login, in tests."""
    device = "custom_components.applights_ble.device"
    with (
        patch(f"{device}.CONNECT_RETRY_DELAY", 0),
        patch(f"{device}.DISCOVERY_PAUSE", 0),
        patch(f"{device}.SUBSCRIBE_PAUSE", 0),
        patch(f"{device}.LOGIN_RESEND_DELAY", 0),
        patch(f"{device}.CHALLENGE_WAIT", 0),
    ):
        yield


@pytest.fixture
def mock_config_entry(request: pytest.FixtureRequest) -> MockConfigEntry:
    """Return a controller; tests marked "resend" or "keep_connected" turn that option on."""
    options = {
        option: True
        for option in (CONF_RESEND, CONF_KEEP_CONNECTED)
        if request.node.get_closest_marker(option)
    }
    return MockConfigEntry(
        domain=DOMAIN,
        title="AppLights 205F",
        unique_id=ADDRESS,
        data={CONF_ADDRESS: ADDRESS, CONF_PASSWORD: "000000"},
        options=options,
    )


@pytest.fixture
def mock_client() -> Generator[MagicMock]:
    """Fake Bleak client that answers the login."""
    client = MagicMock()
    client.is_connected = True
    client.write_gatt_char = AsyncMock()
    client.disconnect = AsyncMock()
    client.read_gatt_char = AsyncMock(return_value=bytearray(b"BTM4\x00\x00"))
    char = MagicMock(properties=["read", "write", "notify"])
    client.services.get_characteristic = MagicMock(return_value=char)
    client.login_answer = bytes.fromhex("37a5")

    async def start_notify(_char, callback):
        client.notify_callback = callback

    async def write(_uuid, data, response=True):
        if len(data) == 8 and client.login_answer is not None:
            device_address = client.address
            client.notify_callback(
                _char_obj, bytearray(transform(client.login_answer, device_address, client.challenge))
            )

    _char_obj = char
    client.start_notify = AsyncMock(side_effect=start_notify)
    client.write_gatt_char = AsyncMock(side_effect=write)
    client.address = ADDRESS
    client.challenge = None
    with (
        patch("custom_components.applights_ble.device.establish_connection", AsyncMock(return_value=client)),
        patch(
            "custom_components.applights_ble.device.close_stale_connections_by_address", AsyncMock()
        ) as close_stale,
        patch("custom_components.applights_ble.device.get_device", AsyncMock(return_value=None)),
    ):
        client.close_stale = close_stale
        yield client
