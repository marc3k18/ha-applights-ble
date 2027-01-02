"""Light and sensors, through Home Assistant."""

import asyncio
from datetime import timedelta
from unittest.mock import MagicMock, PropertyMock, patch

from homeassistant.components.light import ATTR_EFFECT, ATTR_HS_COLOR, DOMAIN as LIGHT_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    EVENT_HOMEASSISTANT_STOP,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache,
)

from custom_components.applights_ble.device import AppLightsDevice, AppLightsError, rssi_to_percent
from custom_components.applights_ble.diagnostics import async_get_config_entry_diagnostics
from custom_components.applights_ble.protocol import program_payload, transform

from .conftest import ADDRESS, MODE2_INFO, MODE3_ADDRESS, MODE3_INFO

LIGHT = "light.applights_205f"
LAST = "sensor.applights_205f_last_command"
SIGNAL = "sensor.applights_205f_signal_strength"
REACHABLE = "binary_sensor.applights_205f_reachable"


@pytest.fixture
def bluetooth_seen():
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
        patch(
            "custom_components.applights_ble.bluetooth.async_register_callback", return_value=lambda: None
        ) as register,
        patch(
            "custom_components.applights_ble.bluetooth.async_track_unavailable", return_value=lambda: None
        ) as unavailable,
    ):
        yield register, unavailable


@pytest.fixture
async def setup_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, bluetooth_seen
) -> MockConfigEntry:
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    return mock_config_entry


def _sent_programs(client: MagicMock) -> list[bytes]:
    return [call.args[1] for call in client.write_gatt_char.call_args_list if len(call.args[1]) == 4]


async def test_setup_and_unload(hass: HomeAssistant, setup_entry: MockConfigEntry) -> None:
    assert setup_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(REACHABLE).state == STATE_ON
    assert hass.states.get(SIGNAL).state == "90"
    assert await hass.config_entries.async_unload(setup_entry.entry_id)
    assert setup_entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_not_ready(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    mock_config_entry.add_to_hass(hass)
    with patch("custom_components.applights_ble.bluetooth.async_ble_device_from_address", return_value=None):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_effect_and_off(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await hass.services.async_call(
        LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT, ATTR_EFFECT: "Red : Steady"}, blocking=True
    )
    state = hass.states.get(LIGHT)
    assert state.state == STATE_ON
    assert state.attributes[ATTR_EFFECT] == "Red : Steady"
    assert _sent_programs(mock_client)[-1] == transform(program_payload(0x86), ADDRESS, None)
    assert hass.states.get(LAST).state == "received"

    await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    assert hass.states.get(LIGHT).state == STATE_OFF
    assert _sent_programs(mock_client)[-1] == transform(program_payload(0xFF), ADDRESS, None)
    assert mock_client.disconnect.call_count == 0


async def test_color_keeps_effect(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await hass.services.async_call(
        LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT, ATTR_EFFECT: "Red : Sparkle"}, blocking=True
    )
    await hass.services.async_call(
        LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT, ATTR_HS_COLOR: (240, 100)}, blocking=True
    )
    assert hass.states.get(LIGHT).attributes[ATTR_EFFECT] == "Blue : Sparkle"


async def test_color_from_theme_uses_steady(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await hass.services.async_call(
        LIGHT_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: LIGHT, ATTR_EFFECT: "Halloween : LightShow"},
        blocking=True,
    )
    await hass.services.async_call(
        LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT, ATTR_HS_COLOR: (0, 100)}, blocking=True
    )
    assert hass.states.get(LIGHT).attributes[ATTR_EFFECT] == "Red : Steady"


async def test_plain_on_without_effect(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    assert _sent_programs(mock_client)[-1] == transform(program_payload(0x60), ADDRESS, None)


async def test_wrong_password(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    mock_client.login_answer = bytes.fromhex("375a")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    assert hass.states.get(LAST).state == "rejected"
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert any(flow["context"]["source"] == "reauth" for flow in flows)


async def test_connection_error(hass: HomeAssistant, setup_entry: MockConfigEntry) -> None:
    with (
        patch("custom_components.applights_ble.device.establish_connection", side_effect=TimeoutError),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    assert hass.states.get(LAST).state == "error"
    assert hass.states.get(REACHABLE).state == STATE_OFF


async def test_diagnostics_redacts_password(hass: HomeAssistant, setup_entry: MockConfigEntry) -> None:
    data = await async_get_config_entry_diagnostics(hass, setup_entry)
    assert data["entry"]["password"] == "**REDACTED**"
    assert data["reachable"] is True


async def test_diagnostics_while_the_controller_is_silent(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    mock_config_entry.add_to_hass(hass)
    with patch("custom_components.applights_ble.bluetooth.async_ble_device_from_address", return_value=None):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
    with patch(
        "custom_components.applights_ble.diagnostics.bluetooth.async_address_reachability_diagnostics",
        return_value="never seen by any scanner",
    ):
        data = await async_get_config_entry_diagnostics(hass, mock_config_entry)
    assert data["state"] == "setup_retry"
    assert data["reachability"] == "never seen by any scanner"
    assert data["entry"]["password"] == "**REDACTED**"
    assert "last_command" not in data


async def test_connection_held_then_released(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    logins = [c for c in mock_client.write_gatt_char.call_args_list if len(c.args[1]) == 8]
    assert len(logins) == 1
    # Still open 31 s later: the Holiday script sends its second round about 30 s after the first.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done()
    assert mock_client.disconnect.call_count == 0
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=46))
    await hass.async_block_till_done()
    assert mock_client.disconnect.call_count == 1


async def test_restore_state(hass: HomeAssistant, mock_config_entry: MockConfigEntry, bluetooth_seen) -> None:
    mock_restore_cache(hass, [State(LIGHT, STATE_ON, {ATTR_EFFECT: "Halloween : Sparkle"})])
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    state = hass.states.get(LIGHT)
    assert state.state == STATE_ON
    assert state.attributes[ATTR_EFFECT] == "Halloween : Sparkle"


async def test_light_stays_available_when_not_advertising(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    with patch("custom_components.applights_ble.device.bluetooth.async_address_present", return_value=False):
        setup_entry.runtime_data.async_handle_unavailable()
        await hass.async_block_till_done()
        # Home Assistant would drop the commands sent to an unavailable light.
        assert hass.states.get(LIGHT).state == "unknown"
        assert hass.states.get(REACHABLE).state == STATE_OFF
        assert hass.states.get(SIGNAL).state == "unknown"


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        pytest.param(None, "No answer", id="timeout"),
        pytest.param(bytes.fromhex("3700"), "Unexpected", id="unexpected"),
    ],
)
async def test_login_failures(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    mock_client: MagicMock,
    answer: bytes | None,
    message: str,
) -> None:
    mock_client.login_answer = answer
    with (
        patch("custom_components.applights_ble.device.LOGIN_TIMEOUT", 0.01),
        patch("custom_components.applights_ble.device.RETRY_DELAY", 0),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    assert message in setup_entry.runtime_data.status.error


async def test_mode3_uses_advertised_challenge(hass: HomeAssistant, mock_client: MagicMock) -> None:
    mock_client.address = MODE3_ADDRESS
    mock_client.challenge = 174
    device = AppLightsDevice(hass, MODE3_ADDRESS, "000000")
    with (
        patch(
            "custom_components.applights_ble.device.bluetooth.async_last_service_info",
            return_value=MODE3_INFO,
        ),
        patch(
            "custom_components.applights_ble.device.bluetooth.async_ble_device_from_address",
            return_value=MODE3_INFO.device,
        ),
    ):
        await device.send_program(0x86)
    assert mock_client.write_gatt_char.call_args.args[1] == transform(
        program_payload(0x86), MODE3_ADDRESS, 174
    )
    await device.async_shutdown()


async def test_device_not_found(hass: HomeAssistant) -> None:
    device = AppLightsDevice(hass, ADDRESS, "000000")
    with (
        patch("custom_components.applights_ble.device.bluetooth.async_last_service_info", return_value=None),
        patch(
            "custom_components.applights_ble.device.bluetooth.async_ble_device_from_address",
            return_value=None,
        ),
        pytest.raises(AppLightsError),
    ):
        await device.verify_login()
    assert device.rssi is None


async def test_bluetooth_callbacks_refresh(
    hass: HomeAssistant, setup_entry: MockConfigEntry, bluetooth_seen, caplog: pytest.LogCaptureFixture
) -> None:
    register, unavailable = bluetooth_seen
    calls: list[None] = []
    setup_entry.runtime_data.async_add_listener(lambda: calls.append(None))
    device = setup_entry.runtime_data
    with patch("custom_components.applights_ble.device.bluetooth.async_address_present", return_value=False):
        unavailable.call_args.args[1](MODE2_INFO)
        unavailable.call_args.args[1](MODE2_INFO)
    assert len(calls) == 1
    register.call_args.args[1](MODE2_INFO, None)
    register.call_args.args[1](MODE2_INFO, None)
    assert len(calls) == 2
    assert "advertising again" in caplog.text
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    assert len(calls) == 2
    assert device.reachable is True


async def test_disconnect_callback(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    device = setup_entry.runtime_data
    device._on_disconnect(mock_client)
    assert device._client is None


async def test_signal_unknown_without_rssi(hass: HomeAssistant) -> None:
    assert rssi_to_percent(None) is None
    assert rssi_to_percent(-30) == 100
    assert rssi_to_percent(-120) == 0
    # Steps of 5 %: -73 dBm is 54 %, shown as 55 %; -74 dBm is 52 %, shown as 50 %.
    assert rssi_to_percent(-73) == 55
    assert rssi_to_percent(-74) == 50


async def test_small_signal_changes_write_no_state(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    device = setup_entry.runtime_data
    calls: list[None] = []
    device.async_add_listener(lambda: calls.append(None))
    with patch.object(type(device), "rssi", new_callable=PropertyMock) as rssi:
        rssi.return_value = -60
        device.async_refresh()
        assert len(calls) == 1
        rssi.return_value = -61  # 78 % still shows 80 %
        device.async_refresh()
        assert len(calls) == 1
        rssi.return_value = -64  # 72 % rounds to 70 %
        device.async_refresh()
        assert len(calls) == 2


async def test_invalid_effect(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT, ATTR_EFFECT: "off"}, blocking=True
        )
    mock_client.write_gatt_char.assert_not_called()


async def test_cancelled_caller_does_not_cut_the_connection(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    """A script stopped during the login must not leave a half-open link: the command finishes."""
    mock_client.login_answer = None
    device = AppLightsDevice(hass, ADDRESS, "000000")
    with (
        patch(
            "custom_components.applights_ble.device.bluetooth.async_last_service_info",
            return_value=MODE2_INFO,
        ),
        patch(
            "custom_components.applights_ble.device.bluetooth.async_ble_device_from_address",
            return_value=MODE2_INFO.device,
        ),
        patch("custom_components.applights_ble.device.LOGIN_TIMEOUT", 0.05),
        patch("custom_components.applights_ble.device.RETRY_DELAY", 0),
    ):
        task = hass.async_create_task(device.send_program(0x86))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # The work goes on: the first login times out, the second link answers.
        mock_client.login_answer = bytes.fromhex("37a5")
        async with device._lock:
            pass
        await device.async_shutdown()
    logins = [c for c in mock_client.write_gatt_char.call_args_list if len(c.args[1]) == 8]
    programs = [c for c in mock_client.write_gatt_char.call_args_list if len(c.args[1]) == 4]
    assert len(logins) == 2
    assert len(programs) == 1
    assert device.status.result == "received"


async def test_restore_unavailable_is_unknown(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, bluetooth_seen
) -> None:
    mock_restore_cache(hass, [State(LIGHT, "unavailable")])
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(LIGHT).state == "unknown"


async def test_closes_on_stop(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    await hass.services.async_call(LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert mock_client.disconnect.call_count == 1
