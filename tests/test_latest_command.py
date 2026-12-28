"""The last command asked for wins, whatever happens to the connection or to the caller."""

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from bleak.exc import BleakError
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.applights_ble.device import AppLightsDevice, AppLightsError
from custom_components.applights_ble.protocol import program_payload, transform

from .conftest import ADDRESS
from .test_recovery import CONNECT, LAST, LIGHT, PRESENT, _advance, _fail_off, _programs, setup_entry

__all__ = ["setup_entry"]

OFF = program_payload(0xFF)
OLD = "Red : Glimmer"
NEW = "Blue : Steady"


def _sent(client: MagicMock) -> list[bytes]:
    return [transform(c.args[1], ADDRESS, None) for c in _programs(client)]


async def _call(hass: HomeAssistant, service: str, **data: object) -> None:
    await hass.services.async_call("light", service, {"entity_id": LIGHT, **data}, blocking=True)


async def _silent_then_back(
    hass: HomeAssistant, device: AppLightsDevice, *commands: tuple[str, dict[str, str]]
) -> None:
    """Send commands while the controller is silent, then let it advertise again."""
    await device._drop_connection()
    with patch(PRESENT, return_value=False):
        device.async_handle_unavailable()
        await hass.async_block_till_done()
        for service, data in commands:
            await _call(hass, service, **data)
        assert hass.states.get(LAST).state == "waiting"
    device.async_handle_advertisement()
    await _advance(hass, 6)


@pytest.mark.resend
async def test_off_while_silent_is_sent_on_return(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await _call(hass, "turn_on", effect=OLD)
    before = len(_sent(mock_client))
    device: AppLightsDevice = setup_entry.runtime_data
    await _silent_then_back(hass, device, ("turn_off", {}))
    assert _sent(mock_client)[before:] == [OFF]
    assert hass.states.get(LIGHT).state == "off"
    assert hass.states.get(LAST).state == "received"
    assert device.pending is None
    assert device.stats.failures == 0


@pytest.mark.resend
async def test_effect_while_silent_is_sent_on_return(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await _call(hass, "turn_on", effect=OLD)
    before = len(_sent(mock_client))
    await _silent_then_back(hass, setup_entry.runtime_data, ("turn_on", {"effect": NEW}))
    assert len(_sent(mock_client)) == before + 1
    assert hass.states.get(LIGHT).attributes["effect"] == NEW


@pytest.mark.resend
async def test_plain_on_keeps_the_waiting_effect(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await _call(hass, "turn_on", effect=OLD)
    await _silent_then_back(hass, setup_entry.runtime_data, ("turn_on", {"effect": NEW}), ("turn_on", {}))
    assert hass.states.get(LIGHT).attributes["effect"] == NEW


@pytest.mark.resend
async def test_command_waits_longer_than_an_hour_for_a_silent_controller(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock, freezer
) -> None:
    await _call(hass, "turn_on", effect=OLD)
    device: AppLightsDevice = setup_entry.runtime_data
    await device._drop_connection()
    with patch(PRESENT, return_value=False):
        device.async_handle_unavailable()
        await _call(hass, "turn_off")
        freezer.tick(timedelta(hours=3))
    device.async_handle_advertisement()
    await _advance(hass, 6)
    assert _sent(mock_client)[-1] == OFF
    assert hass.states.get(LIGHT).state == "off"


async def test_old_command_is_not_sent_after_a_newer_one(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await _fail_off(hass)
    release = asyncio.Event()
    calls = 0

    async def connect(*_args: object, **_kwargs: object) -> MagicMock:
        nonlocal calls
        calls += 1
        if calls == 1:
            await release.wait()
            raise BleakError("timed out")
        return mock_client

    with patch(CONNECT, AsyncMock(side_effect=connect)):
        # The background attempt with the old OFF is under way when the new command comes.
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert calls == 1
        task = hass.async_create_task(_call(hass, "turn_on", effect=OLD))
        await asyncio.sleep(0.01)
        release.set()
        await task
        await _advance(hass, 1300)
    assert len(_sent(mock_client)) == 1
    assert OFF not in _sent(mock_client)
    assert hass.states.get(LIGHT).state == "on"


async def _cancelled_turn_on(hass: HomeAssistant, outcome: MagicMock | Exception) -> None:
    """Send NEW, stop its caller during the connection, then let the connection end with outcome."""
    release = asyncio.Event()

    async def connect(*_args: object, **_kwargs: object) -> MagicMock:
        await release.wait()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    light = hass.data["entity_components"]["light"].get_entity(LIGHT)
    with patch(CONNECT, AsyncMock(side_effect=connect)):
        task = asyncio.ensure_future(light.async_turn_on(effect=NEW))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        await asyncio.sleep(0.05)
        await hass.async_block_till_done()


async def test_state_follows_the_command_of_a_stopped_script(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await _call(hass, "turn_on", effect=OLD)
    await setup_entry.runtime_data._drop_connection()
    await _cancelled_turn_on(hass, mock_client)
    assert hass.states.get(LIGHT).attributes["effect"] == NEW


async def test_failed_command_of_a_stopped_script_is_caught_up(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await _cancelled_turn_on(hass, BleakError("timed out"))
    device: AppLightsDevice = setup_entry.runtime_data
    assert device.stats.failures == 1
    assert device.pending is not None
    await _advance(hass, 31)
    assert hass.states.get(LIGHT).attributes["effect"] == NEW


@pytest.mark.parametrize("first_attempt_fails", [True, False])
async def test_no_connection_left_after_shutdown(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock, first_attempt_fails: bool
) -> None:
    device: AppLightsDevice = setup_entry.runtime_data
    release = asyncio.Event()
    calls = 0

    async def connect(*_args: object, **_kwargs: object) -> MagicMock:
        nonlocal calls
        calls += 1
        await release.wait()
        if first_attempt_fails:
            raise BleakError("timed out")
        return mock_client

    with (
        patch(CONNECT, AsyncMock(side_effect=connect)),
        patch("custom_components.applights_ble.device.SHUTDOWN_LOCK_TIMEOUT", 0.05),
    ):
        task = asyncio.ensure_future(device.turn_off())
        await asyncio.sleep(0.01)
        await device.async_shutdown()
        release.set()
        with pytest.raises(AppLightsError):
            await task
    assert calls == 1
    assert device._client is None
    assert _programs(mock_client) == []
    if not first_attempt_fails:
        mock_client.disconnect.assert_awaited()


async def test_password_rejected_in_background_asks_for_the_new_one(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await _fail_off(hass)
    mock_client.login_answer = bytes.fromhex("375a")
    await _advance(hass, 31)
    flows = hass.config_entries.flow.async_progress()
    assert SOURCE_REAUTH in [flow["context"]["source"] for flow in flows]
