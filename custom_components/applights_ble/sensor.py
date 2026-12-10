"""Sensors: last command, failures of the last 24 hours, signal strength (%) and RSSI (dBm)."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, SIGNAL_STRENGTH_DECIBELS_MILLIWATT, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AppLightsConfigEntry
from .device import RESULT_ERROR, RESULT_RECEIVED, RESULT_REJECTED, AppLightsDevice
from .entity import AppLightsEntity

PARALLEL_UPDATES = 0

type SensorValue = str | int | datetime | None

COMMAND_RESULTS = [RESULT_RECEIVED, RESULT_REJECTED, RESULT_ERROR]


def rssi_to_percent(rssi: int | None) -> int | None:
    """Map -100 dBm or less to 0 % and -50 dBm or more to 100 %."""
    if rssi is None:
        return None
    return max(0, min(100, 2 * (rssi + 100)))


@dataclass(frozen=True, kw_only=True)
class AppLightsSensorDescription(SensorEntityDescription):
    """Describes one AppLights sensor."""

    value_fn: Callable[[AppLightsDevice], SensorValue]
    attrs_fn: Callable[[AppLightsDevice], dict[str, Any]] | None = None


def _last_command_attrs(device: AppLightsDevice) -> dict[str, Any]:
    """Return the command and the error of the last command."""
    status = device.status
    return {"command": status.command, "error": status.error}


def _failure_attrs(device: AppLightsDevice) -> dict[str, Any]:
    """Return how the failures of the last 24 hours ended."""
    stats = device.stats
    return {
        "retried": stats.retried,
        "recovered": stats.recovered,
        "last_failure": stats.last_failure,
        "last_recovery": stats.last_recovery,
    }


SENSORS: tuple[AppLightsSensorDescription, ...] = (
    AppLightsSensorDescription(
        key="last_command",
        translation_key="last_command",
        device_class=SensorDeviceClass.ENUM,
        options=COMMAND_RESULTS,
        value_fn=lambda device: device.status.result,
        attrs_fn=_last_command_attrs,
    ),
    AppLightsSensorDescription(
        key="last_command_time",
        translation_key="last_command_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: device.status.when,
    ),
    AppLightsSensorDescription(
        key="failures",
        translation_key="failures",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: device.stats.failures,
        attrs_fn=_failure_attrs,
    ),
    AppLightsSensorDescription(
        key="signal",
        translation_key="signal",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: rssi_to_percent(device.rssi) if device.advertising else None,
    ),
    AppLightsSensorDescription(
        key="rssi",
        translation_key="rssi",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda device: device.rssi if device.advertising else None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AppLightsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors of one controller."""
    async_add_entities(AppLightsSensor(entry.runtime_data, description) for description in SENSORS)


class AppLightsSensor(AppLightsEntity, SensorEntity):
    """One AppLights sensor."""

    entity_description: AppLightsSensorDescription

    def __init__(self, device: AppLightsDevice, description: AppLightsSensorDescription) -> None:
        """Initialize the sensor."""
        super().__init__(device, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> SensorValue:
        """Return the sensor value."""
        return self.entity_description.value_fn(self._device)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the command and error attributes, if this sensor has them."""
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self._device)
