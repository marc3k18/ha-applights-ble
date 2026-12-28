"""Restarts of Home Assistant: links closed at stop, failed commands kept, open links reported."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
import logging
from unittest.mock import AsyncMock, MagicMock, patch

from bleak.backends.device import BLEDevice
from homeassistant.components.light import ATTR_EFFECT
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, mock_restore_cache_with_extra_data

from custom_components.applights_ble.device import AppLightsDevice, async_close_stale_links

from .conftest import ADDRESS, MODE2_INFO
from .test_recovery import LIGHT, PRESENT, _advance, _fail_off, _programs

BT = "custom_components.applights_ble.bluetooth"


@contextmanager
def _bluetooth() -> Iterator[None]:
    info = MODE2_INFO
    with (
        patch(f"{BT}.async_ble_device_from_address", return_value=info.device),
        patch(
            "custom_components.applights_ble.device.bluetooth.async_ble_device_from_address",
            return_value=info.device,
        ),
        patch("custom_components.applights_ble.device.bluetooth.async_last_service_info", return_value=info),
        patch(PRESENT, return_value=True),
        patch("custom_components.applights_ble.bluetooth.async_register_callback", return_value=lambda: None),
        patch("custom_components.applights_ble.bluetooth.async_track_unavailable", return_value=lambda: None),
    ):
        yield


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> AppLightsDevice:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry.runtime_data


@pytest.fixture
async def setup_entry(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> MockConfigEntry:
    with _bluetooth():
        await _setup(hass, mock_config_entry)
        yield mock_config_entry


@pytest.mark.resend
async def test_failed_command_is_saved_with_the_light(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await _fail_off(hass)
    device: AppLightsDevice = setup_entry.runtime_data
    saved = device.pending_restore
    assert saved is not None
    assert saved["on"] is False
    assert saved["label"] == "OFF"


@pytest.mark.resend
async def test_failed_command_is_sent_again_after_restart(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    when = dt_util.utcnow() - timedelta(minutes=10)
    pending = {"on": False, "label": "OFF", "when": when.isoformat()}
    mock_restore_cache_with_extra_data(
        hass, [(State(LIGHT, STATE_ON, {ATTR_EFFECT: "Red : Steady"}), {"pending": pending})]
    )
    with _bluetooth():
        device = await _setup(hass, mock_config_entry)
        assert device.pending is not None
        assert device.pending.label == "OFF"
        assert device.pending.when == when
        await _advance(hass, 31)
    assert len(_programs(mock_client)) == 1
    assert device.pending is None
    assert hass.states.get(LIGHT).state == STATE_OFF


@pytest.mark.resend
async def test_turn_on_is_restored_with_its_effect(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    pending = {
        "on": True,
        "effect": "Red : Steady",
        "brightness": None,
        "label": "Red : Steady",
        "when": dt_util.utcnow().isoformat(),
    }
    mock_restore_cache_with_extra_data(hass, [(State(LIGHT, STATE_OFF), {"pending": pending})])
    with _bluetooth():
        device = await _setup(hass, mock_config_entry)
        assert device.pending_restore is not None
        await _advance(hass, 31)
    state = hass.states.get(LIGHT)
    assert state.state == STATE_ON
    assert state.attributes[ATTR_EFFECT] == "Red : Steady"


@pytest.mark.parametrize(
    "pending",
    [
        {"on": False, "label": "OFF", "when": (dt_util.utcnow() - timedelta(hours=2)).isoformat()},
        {"on": "yes", "when": dt_util.utcnow().isoformat()},
        None,
    ],
)
@pytest.mark.resend
async def test_old_or_invalid_pending_is_ignored(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: MagicMock, pending: dict | None
) -> None:
    mock_restore_cache_with_extra_data(hass, [(State(LIGHT, STATE_ON), {"pending": pending})])
    with _bluetooth():
        device = await _setup(hass, mock_config_entry)
    assert device.pending is None


async def test_open_link_is_reported(caplog: pytest.LogCaptureFixture, mock_client: MagicMock) -> None:
    ble = BLEDevice(ADDRESS, "Applights", {"path": "/org/bluez/hci0/dev_X"})
    with (
        patch("custom_components.applights_ble.device.get_device", AsyncMock(return_value=ble)),
        patch("custom_components.applights_ble.device.get_connected_devices", AsyncMock(return_value=[ble])),
        caplog.at_level(logging.WARNING),
    ):
        assert await async_close_stale_links(ADDRESS) is True
        assert "left open" in caplog.text
        caplog.clear()
        assert await async_close_stale_links(ADDRESS, report=False) is True
        assert "left open" not in caplog.text
    assert mock_client.close_stale.await_count == 2


async def test_no_open_link_is_quiet(caplog: pytest.LogCaptureFixture, mock_client: MagicMock) -> None:
    assert await async_close_stale_links(ADDRESS) is False
    assert "left open" not in caplog.text
    mock_client.close_stale.assert_awaited_once()


async def test_shutdown_closes_the_link_even_when_busy(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    device: AppLightsDevice = setup_entry.runtime_data
    mock_client.close_stale.reset_mock()
    await device._lock.acquire()
    with patch("custom_components.applights_ble.device.SHUTDOWN_LOCK_TIMEOUT", 0.01):
        await device.async_shutdown()
    device._lock.release()
    mock_client.close_stale.assert_awaited_once()
