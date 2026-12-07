"""Diagnostics, with the password redacted."""

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant

from . import AppLightsConfigEntry

TO_REDACT = {CONF_PASSWORD}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: AppLightsConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for one controller."""
    device = entry.runtime_data
    status = device.status
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "bluetooth_name": device.name,
        "product": device.product.model,
        "product_tested": device.product.tested,
        "plain_mode": device.plain,
        "advertising": device.advertising,
        "reachable": device.reachable,
        "rssi": device.rssi,
        "connection_ok": device.connection_ok,
        "last_command": {
            "result": status.result,
            "command": status.command,
            "error": status.error,
            "when": status.when.isoformat() if status.when else None,
        },
    }
