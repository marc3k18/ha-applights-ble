"""Base entity for AppLights."""

from collections.abc import Awaitable, Callable
from typing import Any

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, MANUFACTURER, MODEL
from .device import AppLightsAuthError, AppLightsDevice, AppLightsError


class AppLightsEntity(Entity):
    """Entity bound to one controller and refreshed by its listeners."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, device: AppLightsDevice, key: str) -> None:
        """Initialize the entity and its device."""
        self._device = device
        self._attr_unique_id = f"{device.address}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.address)},
            connections={(CONNECTION_BLUETOOTH, device.address)},
            manufacturer=MANUFACTURER,
            model=MODEL if device.product.tested else f"AppLights {device.product.model} (untested)",
            name=f"AppLights {device.address[-5:].replace(':', '')}",
            sw_version=device.firmware,
        )

    async def async_added_to_hass(self) -> None:
        """Follow updates from the controller."""
        await super().async_added_to_hass()
        self.async_on_remove(self._device.async_add_listener(self.async_write_ha_state))

    async def _async_run(
        self,
        action: Callable[[], Awaitable[None]],
        restore: dict[str, Any] | None = None,
        label: str = "command",
    ) -> None:
        """Run a command and turn its errors into translated Home Assistant errors.

        A command that fails for lack of connection is kept and sent again, state included,
        once the controller answers, for a few minutes; a newer command replaces it. A command for a
        silent controller fails right away and is not kept. With the resend option, a failed command
        is kept longer, a command for a silent controller waits for its return without an error, and
        restore, the wanted state, keeps either across a restart of Home Assistant.
        """
        command_id = self._device.async_new_command()
        if self._device.silent:
            if not self._device.resend:
                self._device.async_refuse_command(label)
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="not_reachable")
            self._device.async_hold_command(action, label, restore)
            return
        # Shielded as a whole: when the script that sent the command is stopped, the command still
        # runs to its end, so its outcome (state, or failure to catch up) must be recorded too.
        await self._device.async_shielded(self._async_run_command(action, restore, command_id))

    async def _async_run_command(
        self, action: Callable[[], Awaitable[None]], restore: dict[str, Any] | None, command_id: int
    ) -> None:
        try:
            await action()
        except AppLightsAuthError as err:
            if self.platform.config_entry is not None:
                self.platform.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="invalid_auth") from err
        except AppLightsError as err:
            if self._device.async_is_latest(command_id):
                self._device.async_set_pending(action, restore=restore)
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="command_failed") from err
