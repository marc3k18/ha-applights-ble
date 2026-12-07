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

from custom_components.applights_ble.device import AppLightsDevice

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
    answers = iter([None, good, good, good, good])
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


async def test_write_error_on_fresh_connection_is_not_retried(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    original = mock_client.write_gatt_char.side_effect

    async def failing(uuid, data, response=True):
        if len(data) == 4:
            raise BleakError("write failed")
        await original(uuid, data, response)

    mock_client.write_gatt_char.side_effect = failing
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    programs = [c for c in mock_client.write_gatt_char.call_args_list if len(c.args[1]) == 4]
    assert len(programs) == 1
    assert hass.states.get(LAST).state == "error"


async def test_unanswered_login_reconnects_once(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    original = mock_client.write_gatt_char.side_effect
    logins = iter([None])

    async def ignore_first_login(uuid, data, response=True):
        if len(data) == 8 and next(logins, "answer") is None:
            return
        await original(uuid, data, response)

    mock_client.write_gatt_char.side_effect = ignore_first_login
    with (
        patch("custom_components.applights_ble.device.LOGIN_TIMEOUT", 0.01),
        patch("custom_components.applights_ble.device.LOGIN_RETRY_DELAY", 0),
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
        patch("custom_components.applights_ble.device.LOGIN_RETRY_DELAY", 0),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    assert hass.states.get(LAST).state == "error"
    logins = [c for c in mock_client.write_gatt_char.call_args_list if len(c.args[1]) == 8]
    assert len(logins) == 2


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
