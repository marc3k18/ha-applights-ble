"""Without the resend option (the default), nothing is sent that the user did not just ask for."""

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from bleak.exc import BleakError
from homeassistant.components.light import ATTR_EFFECT
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant, State
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, mock_restore_cache_with_extra_data

from custom_components.applights_ble.const import CONF_KEEP_CONNECTED, CONF_RESEND
from custom_components.applights_ble.device import AppLightsDevice

from .test_latest_command import NEW, OFF, OLD, _call, _sent
from .test_recovery import CONNECT, LAST, LIGHT, PRESENT, REACHABLE, _advance, _fail_off, _programs
from .test_restart import _bluetooth, _setup, setup_entry

__all__ = ["setup_entry"]


async def test_state_is_not_sent_again_after_a_gap(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    """The phone app may have set something else during the gap."""
    await _call(hass, "turn_on", effect=OLD)
    sent = len(_sent(mock_client))
    device: AppLightsDevice = setup_entry.runtime_data
    await device._drop_connection()
    with patch(PRESENT, return_value=False):
        device.async_handle_unavailable()
        await hass.async_block_till_done()
    device.async_handle_advertisement()
    assert device.pending is None
    await _advance(hass, 700)
    assert len(_sent(mock_client)) == sent


@pytest.mark.parametrize(
    ("service", "data"),
    [pytest.param("turn_off", {}, id="off"), pytest.param("turn_on", {"effect": NEW}, id="effect")],
)
async def test_command_for_a_silent_controller_fails_and_is_not_kept(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    mock_client: MagicMock,
    service: str,
    data: dict[str, str],
) -> None:
    await _call(hass, "turn_on", effect=OLD)
    sent = len(_sent(mock_client))
    device: AppLightsDevice = setup_entry.runtime_data
    await device._drop_connection()
    with patch(PRESENT, return_value=False):
        device.async_handle_unavailable()
        with pytest.raises(HomeAssistantError) as err:
            await _call(hass, service, **data)
        assert err.value.translation_key == "not_reachable"
        await hass.async_block_till_done()
        assert hass.states.get(LAST).state == "error"
        assert device.stats.failures == 1
        assert device.pending is None
        # Still checking for a link that keeps the controller silent.
        assert device.recovery_scheduled
        mock_client.close_stale.reset_mock()
        await _advance(hass, 31)
        mock_client.close_stale.assert_awaited()
    device.async_handle_advertisement()
    await _advance(hass, 6)
    # The connection is checked again, but no command is sent.
    assert hass.states.get(REACHABLE).state == STATE_ON
    assert len(_sent(mock_client)) == sent
    assert hass.states.get(LIGHT).attributes["effect"] == OLD


async def test_failed_command_is_dropped_when_the_controller_goes_silent(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await _fail_off(hass)
    device: AppLightsDevice = setup_entry.runtime_data
    assert device.pending is not None
    with patch(PRESENT, return_value=False):
        device.async_handle_unavailable()
        assert device.pending is None
    device.async_handle_advertisement()
    await _advance(hass, 6)
    assert _programs(mock_client) == []


async def test_command_that_fails_during_the_gap_is_dropped_on_return(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    device: AppLightsDevice = setup_entry.runtime_data
    with patch(PRESENT, return_value=False):
        device.async_handle_unavailable()
    await _fail_off(hass)
    assert device.pending is not None
    device.async_handle_advertisement()
    assert device.pending is None
    await _advance(hass, 6)
    assert _programs(mock_client) == []


async def test_failed_command_is_only_retried_for_a_few_minutes(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock, freezer
) -> None:
    await _fail_off(hass)
    device: AppLightsDevice = setup_entry.runtime_data
    with patch(CONNECT, AsyncMock(side_effect=BleakError("timed out"))):
        await _advance(hass, 31)
    assert device.pending is not None
    freezer.tick(timedelta(minutes=6))
    await _advance(hass, 1)
    assert device.pending is None
    assert OFF not in _sent(mock_client)


async def test_nothing_is_sent_after_a_restart(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    pending = {"on": False, "label": "OFF", "when": dt_util.utcnow().isoformat()}
    mock_restore_cache_with_extra_data(
        hass, [(State(LIGHT, STATE_ON, {ATTR_EFFECT: OLD}), {"pending": pending})]
    )
    with _bluetooth():
        device = await _setup(hass, mock_config_entry)
        assert device.pending is None
        await _advance(hass, 700)
    assert _programs(mock_client) == []
    assert hass.states.get(LIGHT).state == STATE_ON


async def test_failed_command_is_not_saved_for_a_restart(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await _fail_off(hass)
    device: AppLightsDevice = setup_entry.runtime_data
    assert device.pending is not None
    assert device.pending_restore is None


async def test_option_is_off_by_default_and_reloads_the_controller(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    assert setup_entry.runtime_data.resend is False
    result = await hass.config_entries.options.async_init(setup_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["data_schema"]({}) == {CONF_RESEND: False, CONF_KEEP_CONNECTED: False}
    result = await hass.config_entries.options.async_configure(result["flow_id"], {CONF_RESEND: True})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert setup_entry.options == {CONF_RESEND: True, CONF_KEEP_CONNECTED: False}
    assert setup_entry.runtime_data.resend is True
