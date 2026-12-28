"""AppLights light: on/off, the effect menu of each product, preset colors and brightness."""

from collections.abc import Awaitable, Callable
import logging
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_EFFECT,
    ATTR_HS_COLOR,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.util import color as color_util, dt as dt_util

from . import AppLightsConfigEntry
from .const import COLOR_EFFECTS, COLORS, DOMAIN, EFFECTS as STRINGS_EFFECTS
from .device import PENDING_MAX_AGE, AppLightsDevice
from .entity import AppLightsEntity

_LOGGER = logging.getLogger(__name__)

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


class PendingStoredData(ExtraStoredData):
    """The failed light command kept across a restart of Home Assistant."""

    def __init__(self, pending: dict[str, Any] | None) -> None:
        """Keep the pending state, or None."""
        self.pending = pending

    def as_dict(self) -> dict[str, Any]:
        """Return the data saved with the light state."""
        return {"pending": self.pending}


class AppLightsLight(AppLightsEntity, LightEntity, RestoreEntity):
    """One AppLights light string."""

    # Always available: Home Assistant silently drops the commands sent to an unavailable light. Here
    # they fail with an error, or wait with the resend option. The Reachable sensor tells it is gone.
    _attr_name = None
    _attr_assumed_state = True
    _attr_supported_features = LightEntityFeature.EFFECT

    def __init__(self, device: AppLightsDevice) -> None:
        """Initialize the light."""
        super().__init__(device, "light")
        self._attr_is_on = None
        self._attr_effect = None
        self._effects = device.product.effects
        self._attr_effect_list = list(self._effects)
        # The color wheel maps to the preset colors of the Strings menu only.
        self._color_wheel = set(self._effects) == set(STRINGS_EFFECTS)
        if self._color_wheel:
            mode = ColorMode.HS
        elif device.product.brightness:
            mode = ColorMode.BRIGHTNESS
        else:
            mode = ColorMode.ONOFF
        self._attr_color_mode = mode
        self._attr_supported_color_modes = {mode}
        self._attr_brightness = None

    @property
    def hs_color(self) -> tuple[float, float] | None:
        """Return the approximate color of the current effect."""
        if not self._color_wheel or self._attr_effect is None:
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
            if last.attributes.get(ATTR_EFFECT) in self._effects:
                self._attr_effect = last.attributes[ATTR_EFFECT]
            if self._attr_color_mode == ColorMode.BRIGHTNESS:
                self._attr_brightness = last.attributes.get(ATTR_BRIGHTNESS)
        if self._device.resend and (extra := await self.async_get_last_extra_data()) is not None:
            self._restore_pending(extra.as_dict().get("pending"))
        self.async_on_remove(self._device.async_set_resync(self._resync_action))

    @property
    def extra_restore_state_data(self) -> PendingStoredData:
        """Save the failed command with the state, so a restart does not lose it."""
        return PendingStoredData(self._device.pending_restore)

    def _restore_pending(self, data: Any) -> None:
        """Send again, after a restart, the command that failed before it (less than an hour old)."""
        if not isinstance(data, dict) or not isinstance(data.get("on"), bool):
            return
        when = dt_util.parse_datetime(str(data.get("when")))
        if when is None or dt_util.utcnow() - when > PENDING_MAX_AGE:
            return
        restore: dict[str, Any] = {"on": data["on"]}
        action: Callable[[], Awaitable[None]]
        if data["on"]:
            effect = data.get("effect") if data.get("effect") in self._effects else None
            brightness = data.get("brightness") if isinstance(data.get("brightness"), int) else None
            restore |= {"effect": effect, "brightness": brightness}
            action = lambda: self._async_turn_on(effect, brightness)  # noqa: E731
        else:
            action = self._async_turn_off
        label = str(data.get("label") or ("ON" if data["on"] else "OFF"))
        _LOGGER.info(
            "AppLights %s: %s failed before the restart, sending it again", self._device.address, label
        )
        self._device.async_set_pending(action, label=label, restore=restore, when=when)

    def _resync_action(self) -> Callable[[], Awaitable[None]] | None:
        """Return the turn on to send again when the controller comes back, if the light is on.

        A light shown off is left alone: the string may have been powered on its own on purpose.
        """
        if self._attr_is_on is not True:
            return None
        effect = self._attr_effect
        brightness = self._attr_brightness if self._attr_color_mode == ColorMode.BRIGHTNESS else None
        return lambda: self._async_turn_on(effect, brightness)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on, or switch to the requested effect or color."""
        effect = kwargs.get(ATTR_EFFECT)
        if effect is not None and effect not in self._effects:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_effect",
                translation_placeholders={"effect": str(effect)},
            )
        if ATTR_HS_COLOR in kwargs and self._color_wheel:
            effect = self._effect_for_color(_nearest_color(kwargs[ATTR_HS_COLOR]), effect)
        pending = self._device.pending
        if effect is None and pending is not None and pending.restore is not None:
            # A plain "on" must not lose the effect of the command still waiting to be sent.
            effect = pending.restore.get("effect")
        brightness = kwargs.get(ATTR_BRIGHTNESS)
        await self._async_run(
            lambda: self._async_turn_on(effect, brightness),
            {"on": True, "effect": effect, "brightness": brightness},
            effect or "ON",
        )

    async def _async_turn_on(self, effect: str | None, brightness: int | None) -> None:
        """Send the commands of a turn on, then write the new state."""
        if brightness is not None and self._attr_color_mode == ColorMode.BRIGHTNESS:
            if effect is None and self._attr_is_on is False:
                await self._device.turn_on()
            await self._device.set_brightness(round(brightness * 100 / 255))
            self._attr_brightness = brightness
        elif effect is None:
            effect = self._attr_effect
        if effect is not None:
            await self._device.send_effect(effect)
            self._attr_effect = effect
        elif brightness is None or self._attr_color_mode != ColorMode.BRIGHTNESS:
            await self._device.turn_on()
        self._attr_is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the string off."""
        await self._async_run(self._async_turn_off, {"on": False}, "OFF")

    async def _async_turn_off(self) -> None:
        """Send the off command, then write the new state."""
        await self._device.turn_off()
        self._attr_is_on = False
        self.async_write_ha_state()

    def _effect_for_color(self, color: str, requested: str | None) -> str:
        """Keep the current mode when only the color changes."""
        current = requested or self._attr_effect
        mode = _split(current)[1] if current else None
        if mode not in COLOR_EFFECTS:
            mode = "Steady"
        return f"{color} : {mode}"
