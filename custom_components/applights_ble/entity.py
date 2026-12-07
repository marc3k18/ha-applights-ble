"""Base entity for AppLights."""

from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, MANUFACTURER, MODEL
from .device import AppLightsDevice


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
        )

    async def async_added_to_hass(self) -> None:
        """Follow updates from the controller."""
        await super().async_added_to_hass()
        self.async_on_remove(self._device.async_add_listener(self.async_write_ha_state))
