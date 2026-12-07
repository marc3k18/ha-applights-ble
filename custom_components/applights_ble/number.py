"""Effect speed, for the products whose app menu has a speed slider."""

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import AppLightsConfigEntry
from .const import DOMAIN
from .device import AppLightsDevice, AppLightsError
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

    async def async_added_to_hass(self) -> None:
        """Restore the last speed sent (the controller cannot report it)."""
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None:
            try:
                self._attr_native_value = float(last.state)
            except ValueError:
                self._attr_native_value = None

    async def async_set_native_value(self, value: float) -> None:
        """Send the speed."""
        try:
            await self._device.set_speed(int(value))
        except AppLightsError as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="command_failed") from err
        self._attr_native_value = value
        self.async_write_ha_state()
