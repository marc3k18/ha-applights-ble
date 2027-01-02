"""Effect speed, for the products whose app menu has a speed slider."""

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import AppLightsConfigEntry
from .device import AppLightsDevice
from .entity import AppLightsEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AppLightsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the speed of controllers that have one."""
    if entry.runtime_data.product.speed:
        async_add_entities([AppLightsSpeed(entry.runtime_data)])


class AppLightsSpeed(AppLightsEntity, NumberEntity, RestoreEntity):
    """Effect speed, 1 (slow) to 10 (fast)."""

    _attr_translation_key = "speed"
    _attr_native_min_value = 1
    _attr_native_max_value = 10
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER
    _attr_assumed_state = True

    def __init__(self, device: AppLightsDevice) -> None:
        """Initialize the speed."""
        super().__init__(device, "speed")
        self._attr_native_value = None

    @property
    def available(self) -> bool:
        """Return True while a speed can be sent: the controller advertises or is connected."""
        return super().available and not self._device.silent

    async def async_added_to_hass(self) -> None:
        """Restore the last speed sent (the controller cannot report it)."""
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None:
            try:
                self._attr_native_value = float(last.state)
            except ValueError:
                self._attr_native_value = None

    async def async_set_native_value(self, value: float) -> None:
        """Send the speed; a failed speed is sent again once the controller answers."""
        await self._async_run(lambda: self._async_set_speed(value), label=f"SPEED {int(value)}")

    async def _async_set_speed(self, value: float) -> None:
        await self._device.set_speed(int(value))
        self._attr_native_value = value
        self.async_write_ha_state()
