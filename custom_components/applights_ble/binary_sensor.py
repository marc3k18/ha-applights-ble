"""Reachable sensor: the controller advertises, or is connected, and the last connection worked."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AppLightsConfigEntry
from .device import AppLightsDevice
from .entity import AppLightsEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AppLightsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the reachable sensor of one controller."""
    async_add_entities([AppLightsReachable(entry.runtime_data)])


class AppLightsReachable(AppLightsEntity, BinarySensorEntity):
    """On while the controller advertises, or is connected, and its last connection worked."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "reachable"

    def __init__(self, device: AppLightsDevice) -> None:
        """Initialize the sensor."""
        super().__init__(device, "reachable")

    @property
    def is_on(self) -> bool:
        """Return True if the controller can be reached."""
        return self._device.reachable
