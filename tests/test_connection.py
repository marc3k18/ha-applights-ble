"""Connection recovery: stale service cache, stale held connection, one connection at a time."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from bleak.exc import BleakError
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.const import ATTR_ENTITY_ID, SERVICE_TURN_OFF, SERVICE_TURN_ON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.applights_ble.device import AppLightsDevice, AppLightsError

from .conftest import ADDRESS, MODE2_INFO

LIGHT = "light.applights_205f"
LAST = "sensor.applights_205f_last_command"


@pytest.fixture
async def setup_entry(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> MockConfigEntry:
    info = MODE2_INFO
    with (
        patch(
            "custom_components.applights_ble.bluetooth.async_ble_device_from_address",
            return_value=info.device,
        ),
        patch(
            "custom_components.applights_ble.device.bluetooth.async_ble_device_from_address",
            return_value=info.device,
        ),
        patch("custom_components.applights_ble.device.bluetooth.async_last_service_info", return_value=info),
        patch("custom_components.applights_ble.device.bluetooth.async_address_present", return_value=True),
        patch("custom_components.applights_ble.bluetooth.async_register_callback", return_value=lambda: None),
        patch("custom_components.applights_ble.bluetooth.async_track_unavailable", return_value=lambda: None),
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        yield mock_config_entry


async def test_incomplete_service_cache_is_rediscovered(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    good = mock_client.services.get_characteristic.return_value
    answers = iter([None, good, good, good, good, good])
    mock_client.services.get_characteristic = MagicMock(side_effect=lambda _uuid: next(answers))
    mock_client.clear_cache = AsyncMock()
    with patch(
        "custom_components.applights_ble.device.establish_connection", AsyncMock(return_value=mock_client)
    ) as connect:
        await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    assert [call.kwargs["use_services_cache"] for call in connect.call_args_list] == [True, False]
    mock_client.clear_cache.assert_awaited_once()
    assert hass.states.get(LAST).state == "received"


async def test_missing_characteristic_after_rediscovery(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    mock_client.services.get_characteristic = MagicMock(return_value=None)
    mock_client.clear_cache = AsyncMock()
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    assert hass.states.get(LAST).state == "error"
    assert "FFF1 not found" in setup_entry.runtime_data.status.error


async def test_stale_held_connection_retries_once(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    original = mock_client.write_gatt_char.side_effect
    failures = iter([BleakError("stale")])

    async def flaky(uuid, data, response=True):
        if len(data) == 4 and (error := next(failures, None)) is not None:
            raise error
        await original(uuid, data, response)

    mock_client.write_gatt_char.side_effect = flaky
    await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    assert hass.states.get(LAST).state == "received"
    assert mock_client.disconnect.call_count == 1


async def test_connections_are_one_at_a_time(hass: HomeAssistant, mock_client: MagicMock) -> None:
    active = 0
    peak = 0

    async def slow_connect(*_args, **_kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return mock_client

    devices = [AppLightsDevice(hass, ADDRESS, "000000") for _ in range(3)]
    with (
        patch("custom_components.applights_ble.device.establish_connection", side_effect=slow_connect),
        patch(
            "custom_components.applights_ble.device.bluetooth.async_last_service_info",
            return_value=MODE2_INFO,
        ),
        patch(
            "custom_components.applights_ble.device.bluetooth.async_ble_device_from_address",
            return_value=MODE2_INFO.device,
        ),
    ):
        mock_client.is_connected = False
        await asyncio.gather(*(device.verify_login() for device in devices))
    assert peak == 1


async def test_write_error_is_retried_once_on_a_new_link(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    original = mock_client.write_gatt_char.side_effect

    async def failing(uuid, data, response=True):
        if len(data) == 4:
            raise BleakError("write failed")
        await original(uuid, data, response)

    mock_client.write_gatt_char.side_effect = failing
    with (
        patch("custom_components.applights_ble.device.RETRY_DELAY", 0),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    programs = [c for c in mock_client.write_gatt_char.call_args_list if len(c.args[1]) == 4]
    assert len(programs) == 2
    assert hass.states.get(LAST).state == "error"
    stats = setup_entry.runtime_data.stats
    assert (stats.failures, stats.retried) == (1, 0)


async def test_gatt_error_saved_by_the_immediate_retry(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    original = mock_client.write_gatt_char.side_effect
    failures = iter([BleakError("GATT Protocol Error: Unlikely Error")])

    async def flaky(uuid, data, response=True):
        if len(data) == 4 and (error := next(failures, None)) is not None:
            raise error
        await original(uuid, data, response)

    mock_client.write_gatt_char.side_effect = flaky
    with patch("custom_components.applights_ble.device.RETRY_DELAY", 0):
        await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    assert hass.states.get(LAST).state == "received"
    # The link was dropped and made again before the second try.
    assert mock_client.disconnect.await_count >= 1
    stats = setup_entry.runtime_data.stats
    assert (stats.failures, stats.retried) == (0, 1)
    state = hass.states.get("sensor.applights_205f_failures_24_h")
    assert state.state == "0"
    assert state.attributes["retried"] == 1


async def test_failed_connection_is_not_retried_again(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    with (
        patch(
            "custom_components.applights_ble.device.establish_connection",
            AsyncMock(side_effect=BleakError("Failed to connect after 3 attempt(s)")),
        ) as connect,
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    # Three connection attempts, and no immediate retry on top of them.
    assert connect.await_count == 3
    assert "Failed to connect" in setup_entry.runtime_data.status.error


async def test_unanswered_login_reconnects_once(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    original = mock_client.write_gatt_char.side_effect
    logins = iter([None] * 3)

    async def ignore_first_link(uuid, data, response=True):
        if len(data) == 8 and next(logins, "answer") is None:
            return
        await original(uuid, data, response)

    mock_client.write_gatt_char.side_effect = ignore_first_link
    with (
        patch("custom_components.applights_ble.device.LOGIN_TIMEOUT", 0.01),
        patch("custom_components.applights_ble.device.RETRY_DELAY", 0),
    ):
        await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    assert hass.states.get(LAST).state == "received"
    assert mock_client.disconnect.call_count == 1


async def test_unanswered_login_twice_is_an_error(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    mock_client.login_answer = None
    with (
        patch("custom_components.applights_ble.device.LOGIN_TIMEOUT", 0.01),
        patch("custom_components.applights_ble.device.RETRY_DELAY", 0),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    assert hass.states.get(LAST).state == "error"
    logins = [c for c in mock_client.write_gatt_char.call_args_list if len(c.args[1]) == 8]
    # Three writes on each of the two links, as in the app.
    assert len(logins) == 6


async def test_silent_login_is_written_again_on_the_same_link(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    original = mock_client.write_gatt_char.side_effect
    logins = iter([None, None])

    async def answer_third_login(uuid, data, response=True):
        if len(data) == 8 and next(logins, "answer") is None:
            return
        await original(uuid, data, response)

    mock_client.write_gatt_char.side_effect = answer_third_login
    await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    assert hass.states.get(LAST).state == "received"
    assert len([c for c in mock_client.write_gatt_char.call_args_list if len(c.args[1]) == 8]) == 3
    mock_client.disconnect.assert_not_called()


async def test_stale_adapter_links_are_closed_before_connecting(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    mock_client.close_stale.assert_awaited_with(ADDRESS)


async def test_stale_link_cleanup_failure_is_ignored(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    mock_client.close_stale.side_effect = BleakError("dbus")
    await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    assert hass.states.get(LAST).state == "received"


async def test_a_silent_controller_lets_the_others_connect_between_its_attempts(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    silent = AppLightsDevice(hass, "88:C2:55:AE:17:C6", "000000")
    healthy = AppLightsDevice(hass, ADDRESS, "000000")
    order: list[str] = []

    async def connect(_client_class, _device, address, **_kwargs):
        order.append(address)
        await asyncio.sleep(0)
        if address == silent.address:
            raise BleakError("Connection timed out")
        return mock_client

    with (
        patch("custom_components.applights_ble.device.establish_connection", side_effect=connect),
        patch(
            "custom_components.applights_ble.device.bluetooth.async_last_service_info",
            return_value=MODE2_INFO,
        ),
        patch(
            "custom_components.applights_ble.device.bluetooth.async_ble_device_from_address",
            return_value=MODE2_INFO.device,
        ),
    ):
        mock_client.is_connected = False
        results = await asyncio.gather(silent.verify_login(), healthy.verify_login(), return_exceptions=True)
    assert isinstance(results[0], AppLightsError)
    assert results[1] is None
    # The healthy controller connects right after the first failed attempt, not after all three.
    assert order == [silent.address, healthy.address, silent.address, silent.address]
