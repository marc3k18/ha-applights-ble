"""Config flow: Bluetooth discovery, password check, reauthentication and options."""

from collections.abc import Mapping
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_ADDRESS, CONF_NAME, CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import probatio

from .const import CONF_KEEP_CONNECTED, CONF_RESEND, DEFAULT_PASSWORD, DOMAIN
from .device import AppLightsAuthError, AppLightsDevice, AppLightsError
from .protocol import SERVICE_UUID, is_applights_advertisement

_LOGGER = logging.getLogger(__name__)


PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


def _is_applights(info: BluetoothServiceInfoBleak) -> bool:
    """Return True if the advertisement comes from an AppLights controller."""
    if not info.connectable or SERVICE_UUID not in info.service_uuids:
        return False
    try:
        return is_applights_advertisement(info.manufacturer_data, info.address)
    except ValueError:
        return False


def _title(address: str) -> str:
    """Return the default title, built from the end of the address."""
    return f"AppLights {address[-5:].replace(':', '')}"


class AppLightsOptionsFlow(OptionsFlowWithReload):
    """Options of a controller; a change reloads it."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the options: old commands sent without a new request, connection kept open."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_RESEND, default=self.config_entry.options.get(CONF_RESEND, False)
                    ): BooleanSelector(),
                    probatio.Required(
                        CONF_KEEP_CONNECTED, default=self.config_entry.options.get(CONF_KEEP_CONNECTED, False)
                    ): BooleanSelector(),
                }
            ),
        )


class AppLightsConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add an AppLights controller."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> AppLightsOptionsFlow:
        """Return the options flow."""
        return AppLightsOptionsFlow()

    def __init__(self) -> None:
        """Initialize the flow."""
        self._discovery: BluetoothServiceInfoBleak | None = None
        self._discovered: dict[str, BluetoothServiceInfoBleak] = {}

    async def _async_check(self, address: str, password: str, name: str | None) -> dict[str, str]:
        """Log in once with the password and return the form errors, if any."""
        if not 1 <= len(password.encode()) <= 8:
            return {CONF_PASSWORD: "invalid_password"}
        device = AppLightsDevice(self.hass, address, password, name)
        try:
            await device.verify_login()
        except AppLightsAuthError:
            return {"base": "invalid_auth"}
        except AppLightsError:
            return {"base": "cannot_connect"}
        except Exception:
            _LOGGER.exception("Unexpected error")
            return {"base": "unknown"}
        return {}

    async def async_step_bluetooth(self, discovery_info: BluetoothServiceInfoBleak) -> ConfigFlowResult:
        """Handle a controller found by Bluetooth discovery."""
        if not _is_applights(discovery_info):
            return self.async_abort(reason="not_supported")
        await self.async_set_unique_id(discovery_info.address.upper())
        self._abort_if_unique_id_configured()
        self._discovery = discovery_info
        self.context["title_placeholders"] = {"name": _title(discovery_info.address)}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the password of a discovered controller."""
        if TYPE_CHECKING:
            assert self._discovery is not None
        address = self._discovery.address.upper()
        errors: dict[str, str] = {}
        if user_input is not None:
            name = self._discovery.name
            errors = await self._async_check(address, user_input[CONF_PASSWORD], name)
            if not errors:
                return self.async_create_entry(
                    title=_title(address),
                    data={CONF_ADDRESS: address, CONF_PASSWORD: user_input[CONF_PASSWORD], CONF_NAME: name},
                )
        return self.async_show_form(
            step_id="bluetooth_confirm",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_PASSWORD, default=DEFAULT_PASSWORD): PASSWORD_SELECTOR}
            ),
            description_placeholders={"name": _title(address)},
            errors=errors,
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick a nearby controller and enter its password."""
        errors: dict[str, str] = {}
        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            info = self._discovered.get(address)
            name = info.name if info else None
            errors = await self._async_check(address, user_input[CONF_PASSWORD], name)
            if not errors:
                return self.async_create_entry(
                    title=_title(address),
                    data={CONF_ADDRESS: address, CONF_PASSWORD: user_input[CONF_PASSWORD], CONF_NAME: name},
                )

        current = self._async_current_ids(include_ignore=False)
        for info in async_discovered_service_info(self.hass):
            address = info.address.upper()
            if address not in current and _is_applights(info):
                self._discovered[address] = info
        if not self._discovered:
            return self.async_abort(reason="no_devices_found")

        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_ADDRESS): probatio.In(
                        {
                            address: f"{_title(address)} ({address}, {info.rssi} dBm)"
                            for address, info in self._discovered.items()
                        }
                    ),
                    probatio.Required(CONF_PASSWORD, default=DEFAULT_PASSWORD): PASSWORD_SELECTOR,
                }
            ),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start reauthentication after the controller rejected the password."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the new password."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self._async_check(
                entry.data[CONF_ADDRESS], user_input[CONF_PASSWORD], entry.data.get(CONF_NAME)
            )
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=probatio.Schema({probatio.Required(CONF_PASSWORD): PASSWORD_SELECTOR}),
            description_placeholders={"name": entry.title},
            errors=errors,
        )
