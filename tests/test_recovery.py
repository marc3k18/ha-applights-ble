"""Background recovery: reconnect a controller that stopped answering and send the failed command again."""

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from bleak.exc import BleakError
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, SERVICE_TURN_OFF, SERVICE_TURN_ON, STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.applights_ble.device import AppLightsDevice, AppLightsError
from custom_components.applights_ble.diagnostics import async_get_config_entry_diagnostics

from .conftest import ADDRESS, MODE2_INFO

LIGHT = "light.applights_205f"
LAST = "sensor.applights_205f_last_command"
REACHABLE = "binary_sensor.applights_205f_reachable"
CONNECT = "custom_components.applights_ble.device.establish_connection"
PRESENT = "custom_components.applights_ble.device.bluetooth.async_address_present"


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
        patch(PRESENT, return_value=True),
        patch("custom_components.applights_ble.bluetooth.async_register_callback", return_value=lambda: None),
        patch("custom_components.applights_ble.bluetooth.async_track_unavailable", return_value=lambda: None),
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        yield mock_config_entry


def _programs(client: MagicMock) -> list:
    return [c for c in client.write_gatt_char.call_args_list if len(c.args[1]) == 4]


async def _fail_off(hass: HomeAssistant) -> None:
    with (
        patch(CONNECT, AsyncMock(side_effect=BleakError("Connection timed out"))),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)


async def _advance(hass: HomeAssistant, seconds: float) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


async def test_failed_command_is_sent_again_when_controller_answers(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await _fail_off(hass)
    device: AppLightsDevice = setup_entry.runtime_data
    assert device.pending is not None
    assert device.pending.label == "OFF"
    assert hass.states.get(REACHABLE).state == STATE_OFF
    assert _programs(mock_client) == []

    await _advance(hass, 31)
    assert len(_programs(mock_client)) == 1
    assert hass.states.get(LIGHT).state == STATE_OFF
    assert hass.states.get(LAST).state == "received"
    assert hass.states.get(REACHABLE).state == STATE_ON
    assert device.pending is None
    assert not device.recovery_scheduled


async def test_recovery_backs_off_and_keeps_the_command(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await _fail_off(hass)
    device: AppLightsDevice = setup_entry.runtime_data
    failing = AsyncMock(side_effect=BleakError("Connection timed out"))
    with patch(CONNECT, failing):
        await _advance(hass, 31)
        assert failing.await_count == 1
        # Background attempts make one short connection attempt.
        assert failing.call_args.kwargs["max_attempts"] == 1
        assert device.pending is not None
        assert device.next_recovery_delay == 60
        await _advance(hass, 40)
        assert failing.await_count == 1
        await _advance(hass, 61)
        assert failing.await_count == 2
        assert device.next_recovery_delay == 120
    await _advance(hass, 121)
    assert hass.states.get(LIGHT).state == STATE_OFF
    assert device.next_recovery_delay == 30


async def test_newer_command_replaces_the_failed_one(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await _fail_off(hass)
    await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    device: AppLightsDevice = setup_entry.runtime_data
    assert device.pending is None
    assert not device.recovery_scheduled
    await _advance(hass, 31)
    assert len(_programs(mock_client)) == 1
    assert hass.states.get(LIGHT).state == STATE_ON


async def test_old_failed_command_is_dropped_but_connection_is_checked(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await _fail_off(hass)
    device: AppLightsDevice = setup_entry.runtime_data
    with patch("custom_components.applights_ble.device.RETRY_MAX_AGE", timedelta(seconds=0)):
        await _advance(hass, 31)
    assert _programs(mock_client) == []
    logins = [c for c in mock_client.write_gatt_char.call_args_list if len(c.args[1]) == 8]
    assert len(logins) == 1
    assert hass.states.get(REACHABLE).state == STATE_ON
    assert device.pending is None


async def test_probe_after_failure_without_command_to_resend(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    device: AppLightsDevice = setup_entry.runtime_data
    with (
        patch(CONNECT, AsyncMock(side_effect=BleakError("Connection timed out"))),
        pytest.raises(AppLightsError),
    ):
        await device.set_speed(5)
    assert device.pending is None
    assert device.recovery_scheduled
    await _advance(hass, 31)
    assert device.connection_ok is True
    assert hass.states.get(REACHABLE).state == STATE_ON
    assert _programs(mock_client) == []


async def test_probe_failure_is_retried(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    device: AppLightsDevice = setup_entry.runtime_data
    failing = AsyncMock(side_effect=BleakError("Connection timed out"))
    with patch(CONNECT, failing):
        with pytest.raises(AppLightsError):
            await device.set_speed(5)
        await _advance(hass, 31)
    assert device.connection_ok is False
    assert device.recovery_scheduled
    assert device.next_recovery_delay == 60


@pytest.mark.resend
async def test_no_attempt_while_not_advertising_then_soon_after_return(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await _fail_off(hass)
    device: AppLightsDevice = setup_entry.runtime_data
    with patch(PRESENT, return_value=False):
        device.async_handle_unavailable()
        await _advance(hass, 31)
    assert _programs(mock_client) == []
    # No connection attempt, but it keeps checking for links that keep the controller silent.
    assert device.recovery_scheduled
    assert device.pending is not None

    device.async_handle_advertisement()
    assert device.recovery_scheduled
    await _advance(hass, 6)
    assert len(_programs(mock_client)) == 1
    assert hass.states.get(LIGHT).state == STATE_OFF


async def test_rejected_password_stops_recovery(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await _fail_off(hass)
    device: AppLightsDevice = setup_entry.runtime_data
    mock_client.login_answer = bytes.fromhex("375a")
    await _advance(hass, 31)
    assert device.pending is None
    assert not device.recovery_scheduled
    assert hass.states.get(LAST).state == "rejected"


async def test_unload_cancels_recovery(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await _fail_off(hass)
    device: AppLightsDevice = setup_entry.runtime_data
    assert await hass.config_entries.async_unload(setup_entry.entry_id)
    assert not device.recovery_scheduled
    # Kept for the restore data saved at shutdown, but no longer retried.
    assert device.pending is not None
    device.async_set_pending(AsyncMock())
    assert not device.recovery_scheduled


async def test_commands_get_three_connection_attempts(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    connect = AsyncMock(side_effect=[BleakError("Connection timed out")] * 2 + [mock_client])
    with patch(CONNECT, connect):
        await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    # Three attempts of one try each, made by the integration so the lock is freed between them.
    assert connect.await_count == 3
    assert {call.kwargs["max_attempts"] for call in connect.call_args_list} == {1}
    assert hass.states.get(LAST).state == "received"


async def test_diagnostics_report_recovery(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await _fail_off(hass)
    with patch(
        "custom_components.applights_ble.diagnostics.bluetooth.async_address_reachability_diagnostics",
        return_value="no connectable scanner",
    ):
        data = await async_get_config_entry_diagnostics(hass, setup_entry)
    assert data["recovery"]["scheduled"] is True
    assert data["recovery"]["pending_command"] == "OFF"
    assert data["reachability"] == "no connectable scanner"


async def test_setup_without_advertisement_frees_a_held_link(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """A controller still connected to the adapter does not advertise; setup closes that link."""
    mock_config_entry.add_to_hass(hass)
    with (
        patch("custom_components.applights_ble.bluetooth.async_ble_device_from_address", return_value=None),
        patch(
            "custom_components.applights_ble.device.close_stale_connections_by_address",
            AsyncMock(side_effect=BleakError("dbus")),
        ) as close_stale,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
    close_stale.assert_awaited_once_with(ADDRESS)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_failed_connection_closes_half_open_links(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    mock_client.close_stale.reset_mock()
    await _fail_off(hass)
    # For each of the three attempts: once before connecting, once after the failure.
    assert mock_client.close_stale.await_count == 6


async def test_connection_is_never_cancelled_from_outside(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    with (
        patch(CONNECT, AsyncMock(side_effect=TimeoutError)),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    assert setup_entry.runtime_data.status.error == "Connection timed out"


async def test_background_failures_are_not_warnings(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    mock_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await _fail_off(hass)
    caplog.clear()
    with patch(CONNECT, AsyncMock(side_effect=BleakError("Connection timed out"))):
        await _advance(hass, 31)
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


@pytest.mark.resend
async def test_controller_back_from_a_power_cut_gets_its_state_again(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await hass.services.async_call(
        LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT, "effect": "Red : Glimmer"}, blocking=True
    )
    sent = len(_programs(mock_client))
    device: AppLightsDevice = setup_entry.runtime_data
    with patch(PRESENT, return_value=False):
        device.async_handle_unavailable()
    device.async_handle_advertisement()
    assert device.pending is not None
    assert device.pending.label == "RESYNC"
    await _advance(hass, 6)
    programs = _programs(mock_client)
    assert len(programs) == sent + 1
    assert programs[-1] == programs[sent - 1]
    assert hass.states.get(LIGHT).attributes["effect"] == "Red : Glimmer"
    assert device.pending is None


@pytest.mark.resend
async def test_light_shown_off_is_left_alone_after_a_power_cut(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    sent = len(_programs(mock_client))
    device: AppLightsDevice = setup_entry.runtime_data
    with patch(PRESENT, return_value=False):
        device.async_handle_unavailable()
    device.async_handle_advertisement()
    assert device.pending is None
    await _advance(hass, 6)
    assert len(_programs(mock_client)) == sent


async def test_failure_counts(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await _fail_off(hass)
    await _advance(hass, 31)
    device: AppLightsDevice = setup_entry.runtime_data
    stats = device.stats
    assert (stats.failures, stats.retried, stats.recovered) == (1, 0, 1)
    state = hass.states.get("sensor.applights_205f_failures_24_h")
    assert state.state == "1"
    assert state.attributes["recovered"] == 1
    assert state.attributes["last_failure"] is not None
    with patch(
        "custom_components.applights_ble.diagnostics.bluetooth.async_address_reachability_diagnostics",
        return_value=None,
    ):
        data = await async_get_config_entry_diagnostics(hass, setup_entry)
    assert data["failures_24h"]["failed"] == 1
    assert data["failures_24h"]["recovered"] == 1
    assert data["firmware"] == "BTM4"
    # A day later the counts are back to zero.
    with patch(
        "custom_components.applights_ble.device.dt_util.utcnow",
        return_value=dt_util.utcnow() + timedelta(hours=25),
    ):
        device.async_refresh()
        assert device.stats.failures == 0
    assert hass.states.get("sensor.applights_205f_failures_24_h").state == "0"


async def test_firmware_version_on_the_device_page(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    from homeassistant.helpers import device_registry as dr  # noqa: PLC0415

    from custom_components.applights_ble.const import DOMAIN  # noqa: PLC0415

    await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    entry = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, ADDRESS), setup_entry.entry_id)
    assert entry.sw_version == "BTM4"
    # Read once only.
    await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    assert mock_client.read_gatt_char.await_count == 1


async def test_unreadable_firmware_version_is_ignored(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    mock_client.read_gatt_char.side_effect = BleakError("not permitted")
    await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    assert setup_entry.runtime_data.firmware is None
    assert hass.states.get(LAST).state == "received"
    mock_client.read_gatt_char.side_effect = None
    mock_client.read_gatt_char.return_value = bytearray(b"\x00")
    await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    assert setup_entry.runtime_data.firmware is None


async def test_command_during_recovery_keeps_its_own_attempts(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    """A command sent while a background attempt runs is a full command, not a background attempt."""
    await _fail_off(hass)
    device: AppLightsDevice = setup_entry.runtime_data
    release = asyncio.Event()
    calls = 0

    async def connect(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            # The background attempt holds the controller for a while.
            await release.wait()
        raise BleakError("Connection timed out")

    with patch(CONNECT, AsyncMock(side_effect=connect)):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert calls == 1
        command = hass.async_create_task(
            hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
        )
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(HomeAssistantError):
            await command
        await hass.async_block_till_done()
    # One background attempt, then the three attempts of the command, counted as a failure.
    assert calls == 4
    assert device.stats.failures == 2


@pytest.mark.resend
async def test_links_left_open_are_closed_while_the_controller_is_silent(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    mock_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """After an adapter crash BlueZ can keep a link that silences the controller for hours."""
    await _fail_off(hass)
    device: AppLightsDevice = setup_entry.runtime_data
    mock_client.close_stale.reset_mock()
    with (
        patch(PRESENT, return_value=False),
        patch("custom_components.applights_ble.device._async_open_links", AsyncMock(return_value=1)),
    ):
        device.async_handle_unavailable()
        await hass.async_block_till_done()
        assert mock_client.close_stale.await_count == 1
        assert "closing 1 Bluetooth link(s) left open" in caplog.text
        await _advance(hass, 31)
        assert mock_client.close_stale.await_count == 2
        await _advance(hass, 61)
        assert mock_client.close_stale.await_count == 3
    assert _programs(mock_client) == []

    device.async_handle_advertisement()
    await _advance(hass, 6)
    assert len(_programs(mock_client)) == 1
    assert hass.states.get(LIGHT).state == STATE_OFF


async def test_silent_controller_that_answers_is_not_checked(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    """Nothing failed: a controller that stops advertising is just unplugged, no check is scheduled."""
    device: AppLightsDevice = setup_entry.runtime_data
    with patch(PRESENT, return_value=False):
        device.async_handle_unavailable()
        await hass.async_block_till_done()
        await _advance(hass, 700)
    assert not device.recovery_scheduled


async def test_own_session_is_not_closed_as_a_stale_link(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    device: AppLightsDevice = setup_entry.runtime_data
    mock_client.close_stale.reset_mock()
    assert await device._async_release_links() is False
    mock_client.close_stale.assert_not_awaited()
