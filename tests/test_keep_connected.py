"""The keep connected option, and the anti-replay byte of a new link."""

from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from bleak.exc import BleakError
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.applights_ble.const import DOMAIN, IDLE_HOLD
from custom_components.applights_ble.device import RECOVERY_DELAYS, AppLightsDevice
from custom_components.applights_ble.diagnostics import async_get_config_entry_diagnostics
from custom_components.applights_ble.protocol import (
    challenge_from_manufacturer_data,
    login_payload,
    transform,
)

from .conftest import MODE3_ADDRESS, MODE3_INFO, make_info
from .test_latest_command import OLD, _call, _sent
from .test_recovery import CONNECT, PRESENT, REACHABLE, _advance, _programs
from .test_restart import setup_entry

__all__ = ["setup_entry"]

DEVICE = "custom_components.applights_ble.device"
keep_connected = pytest.mark.keep_connected


@contextmanager
def _connections(client: MagicMock):
    """Count the connections, each one open again."""

    async def connect(*_args, **_kwargs):
        client.is_connected = True
        return client

    with patch(CONNECT, AsyncMock(side_effect=connect)) as mock:
        yield mock


def _hang_up(device: AppLightsDevice, client: MagicMock) -> None:
    """Drop the link from the controller side."""
    client.is_connected = False
    device._on_disconnect(client)


async def test_without_the_option_the_link_closes_when_idle(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    with _connections(mock_client) as connect:
        await _advance(hass, 700)
        connect.assert_not_called()
        await _call(hass, "turn_on", effect=OLD)
        await _advance(hass, IDLE_HOLD + 1)
    mock_client.disconnect.assert_awaited_once()
    assert not setup_entry.runtime_data.connected


@keep_connected
async def test_connects_after_setup_and_stays_connected(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    device: AppLightsDevice = setup_entry.runtime_data
    with _connections(mock_client) as connect:
        assert not device.connected
        await _advance(hass, 6)
        assert device.connected
        # Nothing is sent that nobody asked for.
        assert _programs(mock_client) == []
        await _call(hass, "turn_on", effect=OLD)
        await _advance(hass, IDLE_HOLD + 1)
        await _advance(hass, 3600)
        await _call(hass, "turn_off")
        assert connect.await_count == 1
    mock_client.disconnect.assert_not_called()
    diagnostics = await async_get_config_entry_diagnostics(hass, setup_entry)
    assert diagnostics["keep_connected"] is True
    assert diagnostics["connected"] is True


@keep_connected
async def test_reachable_while_connected_and_not_advertising(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    """A connected controller does not advertise: that is not a failure."""
    device: AppLightsDevice = setup_entry.runtime_data
    with _connections(mock_client) as connect:
        await _advance(hass, 6)
        with patch(PRESENT, return_value=False):
            device.async_handle_unavailable()
            await hass.async_block_till_done()
            assert hass.states.get(REACHABLE).state == STATE_ON
            await _call(hass, "turn_on", effect=OLD)
            sent = len(_sent(mock_client))
            # Unplugged: the link drops and nothing advertises.
            _hang_up(device, mock_client)
            await hass.async_block_till_done()
            assert hass.states.get(REACHABLE).state == STATE_OFF
            await _advance(hass, 31)
            assert connect.await_count == 1
            assert device.recovery_scheduled
        device.async_handle_advertisement()
        await _advance(hass, 6)
    assert connect.await_count == 2
    assert hass.states.get(REACHABLE).state == STATE_ON
    # The resend option is off: only the connection is remade.
    assert len(_sent(mock_client)) == sent


@keep_connected
async def test_link_that_keeps_dropping_is_remade_less_and_less_often(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock, freezer
) -> None:
    device: AppLightsDevice = setup_entry.runtime_data
    with _connections(mock_client) as connect:
        await _advance(hass, 6)
        for count, delay in enumerate((*RECOVERY_DELAYS, RECOVERY_DELAYS[-1]), start=1):
            _hang_up(device, mock_client)
            assert device._relink_delay() == delay
            await _advance(hass, delay - 2)
            assert connect.await_count == count
            await _advance(hass, delay + 1)
            assert connect.await_count == count + 1
        # A link that lasted is remade right away.
        freezer.tick(timedelta(minutes=11))
        _hang_up(device, mock_client)
        await _advance(hass, 6)
    assert device.connected
    assert connect.await_count == count + 2


@keep_connected
async def test_link_dropped_during_the_attempt_is_remade(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    device: AppLightsDevice = setup_entry.runtime_data
    probe = device._async_probe

    async def drop_after_login() -> None:
        await probe()
        _hang_up(device, mock_client)

    with _connections(mock_client) as connect:
        with patch.object(device, "_async_probe", drop_after_login):
            await _advance(hass, 6)
        assert device.recovery_scheduled
        await _advance(hass, 31)
    assert connect.await_count == 2
    assert device.connected


@keep_connected
async def test_failed_connection_is_tried_again(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    device: AppLightsDevice = setup_entry.runtime_data
    with patch(CONNECT, AsyncMock(side_effect=BleakError("timed out"))):
        await _advance(hass, 6)
    assert hass.states.get(REACHABLE).state == STATE_OFF
    with _connections(mock_client):
        await _advance(hass, 61)
    assert device.connected


@keep_connected
async def test_rejected_password_stops_the_attempts(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    mock_client.login_answer = bytes.fromhex("375a")
    with _connections(mock_client) as connect:
        await _advance(hass, 6)
        tries = connect.await_count
        await _advance(hass, 700)
        assert connect.await_count == tries
    assert not setup_entry.runtime_data.recovery_scheduled
    flows = hass.config_entries.flow.async_progress()
    assert [flow["step_id"] for flow in flows if flow["handler"] == DOMAIN] == ["reauth_confirm"]


@keep_connected
async def test_unload_closes_the_link_for_good(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    device: AppLightsDevice = setup_entry.runtime_data
    with _connections(mock_client) as connect:
        await _advance(hass, 6)
        await hass.config_entries.async_unload(setup_entry.entry_id)
        mock_client.disconnect.assert_awaited_once()
        _hang_up(device, mock_client)
        await _advance(hass, 700)
        assert connect.await_count == 1


NEWER_INFO = make_info(MODE3_ADDRESS, {51184: bytes.fromhex("7ffd3207734adf4a6d0fc8")})
OLD_BYTE = challenge_from_manufacturer_data(MODE3_INFO.manufacturer_data, MODE3_ADDRESS)
NEW_BYTE = challenge_from_manufacturer_data(NEWER_INFO.manufacturer_data, MODE3_ADDRESS)


def _heard(info, time: float) -> MagicMock:
    """Return what another adapter heard, and when."""
    scanner = MagicMock(discovered_device_timestamps={MODE3_ADDRESS: time})
    return MagicMock(scanner=scanner, advertisement=info.advertisement)


@pytest.mark.parametrize(
    ("latest", "others", "expected"),
    [
        pytest.param([MODE3_INFO, MODE3_INFO, NEWER_INFO], [], NEW_BYTE, id="waits"),
        pytest.param([MODE3_INFO], [_heard(NEWER_INFO, 1)], NEW_BYTE, id="other-adapter"),
        pytest.param([MODE3_INFO], [_heard(NEWER_INFO, -1)], OLD_BYTE, id="other-adapter-older"),
        pytest.param([MODE3_INFO], [], OLD_BYTE, id="gives-up"),
    ],
)
async def test_new_link_uses_a_new_anti_replay_byte(
    hass: HomeAssistant, mock_client: MagicMock, latest: list, others: list, expected: int
) -> None:
    """Right after a link, Home Assistant can still hold the advertisement from before it."""
    assert OLD_BYTE != NEW_BYTE
    mock_client.address = MODE3_ADDRESS
    mock_client.challenge = OLD_BYTE
    device = AppLightsDevice(hass, MODE3_ADDRESS, "000000")
    bluetooth = f"{DEVICE}.bluetooth"
    with (
        patch(f"{bluetooth}.async_last_service_info", return_value=MODE3_INFO) as info,
        patch(f"{bluetooth}.async_ble_device_from_address", return_value=MODE3_INFO.device),
        patch(f"{bluetooth}.async_scanner_devices_by_address", return_value=others),
        patch(f"{DEVICE}.CHALLENGE_WAIT", 0.04),
        patch(f"{DEVICE}.CHALLENGE_POLL", 0.01),
    ):
        await device.verify_login()
        mock_client.challenge = expected
        heard = iter(latest)
        info.side_effect = lambda *_args, **_kwargs: next(heard, latest[-1])
        await device.verify_login()
    login = transform(login_payload("000000"), MODE3_ADDRESS, expected)
    assert mock_client.write_gatt_char.call_args.args[1] == login
    await device.async_shutdown()
