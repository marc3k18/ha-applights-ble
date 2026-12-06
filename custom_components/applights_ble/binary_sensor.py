"""Reachable sensor: the controller advertises and the last connection worked."""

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
    async_add_entities([AppLightsReachable(entry.runtime_data)])


class AppLightsReachable(AppLightsEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "reachable"

    def __init__(self, device: AppLightsDevice) -> None:
        super().__init__(device, "reachable")

    @property
    def is_on(self) -> bool:
        return self._device.reachable
