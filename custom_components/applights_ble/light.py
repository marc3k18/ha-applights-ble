"""AppLights light: on/off, nearest preset color and the 140 effects of the app."""

from collections.abc import Awaitable
from typing import Any

from homeassistant.components.light import (
    ATTR_EFFECT,
    ATTR_HS_COLOR,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.util import color as color_util

from . import AppLightsConfigEntry
from .const import COLOR_EFFECTS, COLORS, DOMAIN, EFFECTS
from .device import AppLightsAuthError, AppLightsDevice, AppLightsError
from .entity import AppLightsEntity

PARALLEL_UPDATES = 1

_RGB_COLORS = [(name, rgb) for name, rgb in COLORS if rgb is not None]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AppLightsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the light of one controller."""
    async_add_entities([AppLightsLight(entry.runtime_data)])


def _split(effect: str) -> tuple[str, str | None]:
    """Split "Theme : Mode" into its two parts."""
    theme, _, mode = effect.partition(" : ")
    return theme, mode or None


def _nearest_color(hs_color: tuple[float, float]) -> str:
    """Return the preset color closest to a color picked in Home Assistant."""
    target = color_util.color_hs_to_RGB(*hs_color)
    return min(
        _RGB_COLORS,
        key=lambda item: sum((a - b) ** 2 for a, b in zip(item[1], target, strict=True)),
    )[0]


class AppLightsLight(AppLightsEntity, LightEntity, RestoreEntity):
    """One AppLights light string."""

    _attr_name = None
    _attr_assumed_state = True
    _attr_color_mode = ColorMode.HS
    _attr_supported_color_modes = {ColorMode.HS}
    _attr_supported_features = LightEntityFeature.EFFECT
    _attr_effect_list = list(EFFECTS)

    def __init__(self, device: AppLightsDevice) -> None:
        """Initialize the light."""
        super().__init__(device, "light")
        self._attr_is_on = None
        self._attr_effect = None

    @property
    def available(self) -> bool:
        """Return True while the controller is advertising."""
        return super().available and self._device.advertising

    @property
    def hs_color(self) -> tuple[float, float] | None:
        """Return the approximate color of the current effect."""
        if self._attr_effect is None:
            return None
        theme, _ = _split(self._attr_effect)
        rgb = dict(COLORS).get(theme)
        return None if rgb is None else color_util.color_RGB_to_hs(*rgb)

    async def async_added_to_hass(self) -> None:
        """Restore the last known state (the controller cannot report it)."""
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None:
            if last.state in (STATE_ON, STATE_OFF):
                self._attr_is_on = last.state == STATE_ON
            if last.attributes.get(ATTR_EFFECT) in EFFECTS:
                self._attr_effect = last.attributes[ATTR_EFFECT]

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on, or switch to the requested effect or color."""
        effect = kwargs.get(ATTR_EFFECT)
        if effect is not None and effect not in EFFECTS:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_effect",
                translation_placeholders={"effect": str(effect)},
            )
        if ATTR_HS_COLOR in kwargs:
            effect = self._effect_for_color(_nearest_color(kwargs[ATTR_HS_COLOR]), effect)
        if effect is None:
            effect = self._attr_effect
        if effect is None:
            await self._run(self._device.turn_on())
        else:
            await self._run(self._device.send_program(EFFECTS[effect], effect))
            self._attr_effect = effect
        self._attr_is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the string off."""
        await self._run(self._device.turn_off())
        self._attr_is_on = False
        self.async_write_ha_state()

    def _effect_for_color(self, color: str, requested: str | None) -> str:
        """Keep the current mode when only the color changes."""
        current = requested or self._attr_effect
        mode = _split(current)[1] if current else None
        if mode not in COLOR_EFFECTS:
            mode = "Steady"
        return f"{color} : {mode}"

    async def _run(self, coro: Awaitable[None]) -> None:
        """Run a command and turn its errors into translated Home Assistant errors."""
        try:
            await coro
        except AppLightsAuthError as err:
            if self.platform.config_entry is not None:
                self.platform.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="invalid_auth") from err
        except AppLightsError as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="command_failed") from err
