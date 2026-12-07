"""Config flow tests."""

from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_USER
from homeassistant.const import CONF_ADDRESS, CONF_NAME, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.applights_ble.config_flow import _is_applights
from custom_components.applights_ble.const import DOMAIN
from custom_components.applights_ble.device import AppLightsAuthError, AppLightsError

from .conftest import ADDRESS, MODE2_INFO, NOT_APPLIGHTS_INFO, make_info

VERIFY = "custom_components.applights_ble.config_flow.AppLightsDevice.verify_login"
SETUP = "custom_components.applights_ble.async_setup_entry"


async def test_bluetooth_discovery(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=MODE2_INFO
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"
    with patch(VERIFY, AsyncMock()), patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_PASSWORD: "000000"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "AppLights 205F"
    assert result["data"] == {CONF_ADDRESS: ADDRESS, CONF_PASSWORD: "000000", CONF_NAME: "Applights Strings"}
    assert result["result"].unique_id == ADDRESS


async def test_bluetooth_not_supported(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=NOT_APPLIGHTS_INFO
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_supported"


@pytest.mark.parametrize(
    ("error", "key"),
    [
        pytest.param(AppLightsAuthError("rejected"), "invalid_auth", id="auth"),
        pytest.param(AppLightsError("connection"), "cannot_connect", id="connect"),
        pytest.param(RuntimeError("boom"), "unknown", id="unknown"),
    ],
)
async def test_bluetooth_errors_recover(hass: HomeAssistant, error: Exception, key: str) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=MODE2_INFO
    )
    with patch(VERIFY, AsyncMock(side_effect=error)):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_PASSWORD: "1"})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": key}
    with patch(VERIFY, AsyncMock()), patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_PASSWORD: "000000"})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow(hass: HomeAssistant) -> None:
    with patch(
        "custom_components.applights_ble.config_flow.async_discovered_service_info",
        return_value=[MODE2_INFO, NOT_APPLIGHTS_INFO],
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    with patch(VERIFY, AsyncMock()), patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_ADDRESS: ADDRESS, CONF_PASSWORD: "000000"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_no_devices(hass: HomeAssistant) -> None:
    with patch(
        "custom_components.applights_ble.config_flow.async_discovered_service_info",
        return_value=[NOT_APPLIGHTS_INFO],
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


async def test_already_configured(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=MODE2_INFO
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    with patch(VERIFY, AsyncMock(side_effect=AppLightsAuthError("rejected"))):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_PASSWORD: "bad"})
    assert result["errors"] == {"base": "invalid_auth"}
    with patch(VERIFY, AsyncMock()), patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_PASSWORD: "1234"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_PASSWORD] == "1234"


@pytest.mark.parametrize("password", [pytest.param("", id="empty"), pytest.param("123456789", id="too_long")])
async def test_invalid_password(hass: HomeAssistant, password: str) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=MODE2_INFO
    )
    with patch(VERIFY, AsyncMock()) as verify:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_PASSWORD: password})
    assert result["errors"] == {CONF_PASSWORD: "invalid_password"}
    verify.assert_not_called()


async def test_non_mac_address_not_supported(hass: HomeAssistant) -> None:
    info = make_info("AB12CD34-0000-1111-2222-333344445555", {1: bytes.fromhex("0102030405")})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=info
    )
    assert result["reason"] == "not_supported"


def test_not_connectable_is_ignored() -> None:
    assert not _is_applights(MagicMock(connectable=False))
